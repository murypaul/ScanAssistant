"""Checking and correcting the square frames of a `master` campaign.

Reads the frame of every finished image, says which ones deserve a look, and
applies the operator's corrections: the faces of one inventory number share one
side and each keeps its centre. A corrected frame is journaled once its exports
are written, so a failure leaves the old frame on record. `RAW/` is only read.
No dependency on PySide6.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from scanassistant.core.coin_centering import (
    FLOOR_MARGIN_PCT,
    coin_margin_px,
    coin_square,
    holding_square,
    measured_side,
    side_holding,
    tightened_side,
    vertical_offsets,
)
from scanassistant.core.completeness import raw_exists
from scanassistant.core.frame_marks import CONFIRMED, CORRECTED, CORRECTION_STARTED, marks_of
from scanassistant.core.queue import ExportContext, ExportRunner
from scanassistant.core.recenter import image_groups, rebuild_assembly, regenerate_exports
from scanassistant.core.recovery import (
    entries_of_image,
    read_journal_entries,
    rebuild_export_context,
)
from scanassistant.core.session import CaptureSession
from scanassistant.core.square_frame import centered_square, clamp_square
from scanassistant.imaging.coin_detect import CoinDetection
from scanassistant.journal.techlog import get_logger

Square = tuple[int, int, int]  # x, y, side in reference pixels

# Below this the coin is found but not surely enough to leave unseen.
LOW_CONFIDENCE = 0.8
# Distance between the frame's centre and the coin's, in shares of the side.
OFF_CENTRE_SHARE = 0.03
_CUT_SHARE = 0.005  # the coin may graze the edge by this much (detection noise)
_MARGIN_SLACK = 0.001  # share of the diameter under the floor margin that is mere rounding
_STAMP_TOLERANCE_NS = 2_000_000_000

NOT_FOUND = "not_found"
LOW = "low_confidence"
OFF_CENTRE = "off_centre"
CUT = "coin_cut"
NARROW = "narrow_margin"
SIZES = "sizes_differ"
INTERRUPTED = "interrupted"
FAILED = "failed"
NO_FRAME = "no_frame"
NO_RAW = "no_raw"
ENLARGED = "enlarged"


@dataclass
class FrameRecord:
    name: str
    number: str  # inventory number whose faces share one side (the name alone otherwise)
    context: ExportContext | None  # frame on record, None when it cannot be corrected
    corrected: bool = False  # placed by hand in the frame check
    interrupted: bool = False
    chart: bool = False  # a colour chart: no coin to look for
    problem: str = ""  # NO_FRAME | NO_RAW
    confirmed: bool = False  # found right by the operator since its frame last changed
    enlarged: bool = False  # its size chosen by hand was raised to keep a coin whole

    @property
    def square(self) -> Square | None:
        context = self.context
        return None if context is None else (context.x, context.y, context.width)


@dataclass(frozen=True)
class Correction:
    name: str
    square: Square
    mark: bool  # journaled as placed by the operator (kept by a recentering)
    coin_fit: bool = False  # the size asked for was raised to keep a coin whole


@dataclass(frozen=True)
class CorrectionResult:
    name: str
    square: Square
    error: str = ""


def load_records(session: CaptureSession) -> list[FrameRecord]:
    """One record per finished image, in the order of the inventory."""
    groups, skipped = image_groups(session)
    numbers = {name: number for number, names in groups.items() for name in names}
    charts = {outcome.name for outcome in skipped}
    entries = read_journal_entries(session.paths, session.fs)
    records = []
    for row in session.inventory.rows:
        name = row[session.inventory.name_column]
        if name not in numbers and name not in charts:
            continue
        record = FrameRecord(name, numbers.get(name, name), None, chart=name in charts)
        try:
            if not raw_exists(session, name):
                record.problem = NO_RAW
            else:
                record.context = rebuild_export_context(
                    name,
                    session.paths,
                    session.fs,
                    session.campaign.capture.extensions,
                    entries=entries,
                )
                record.problem = "" if record.context is not None else NO_FRAME
            own = entries_of_image(entries, name)
            marks = marks_of(own)
            record.corrected, record.interrupted = marks.corrected, marks.interrupted
            record.confirmed, record.enlarged = marks.confirmed, marks.enlarged
            if record.confirmed and record.context is not None:
                record.confirmed = _same_photo(own, record.context.raw_path)
        except Exception:  # one unreadable image never hides the others
            get_logger().exception("frame check: reading the frame of %s failed", name)
            record.context, record.problem = None, NO_FRAME
        records.append(record)
    return records


def frame_doubts(
    square: Square | None,
    detection: CoinDetection | None,
    image_size: tuple[int, int] | None,
    *,
    corrected: bool = False,
    margin_pct: float = FLOOR_MARGIN_PCT,
) -> list[str]:
    """Why the frame deserves a look, from the coin alone. Nothing for a frame the
    operator placed, or while the coin has not been looked for (`detection` is None)."""
    if corrected or square is None or detection is None or image_size is None:
        return []
    if not detection.confident:
        return [NOT_FOUND]
    doubts = [LOW] if detection.confidence < LOW_CONFIDENCE else []
    x, y, side = square
    best_x, best_y, _ = centered_square(detection.cx, detection.cy, side, image_size)
    if ((best_x - x) ** 2 + (best_y - y) ** 2) ** 0.5 > OFF_CENTRE_SHARE * side:
        doubts.append(OFF_CENTRE)
    elif coin_margin_px(detection, x, y, side) < -_CUT_SHARE * side:
        doubts.append(CUT)
    else:  # e.g. a coin too close to the edge of its photo for the floor margin
        floor = min(margin_pct, FLOOR_MARGIN_PCT) / 100 - _MARGIN_SLACK
        if coin_margin_px(detection, x, y, side) < floor * detection.diameter:
            doubts.append(NARROW)
    return doubts


def automatic_square(
    detection: CoinDetection,
    other_faces: list[CoinDetection],
    image_size: tuple[int, int],
    margin_pct: float,
    *,
    chosen_side: int | None = None,
) -> Square:
    """The square the coin gets automatically: the side of its number (the largest of
    its faces' coins plus the margin, tightened so that each can be centered), or
    `chosen_side` when another face of the number was placed by hand, raised if a
    coin would not be whole in it."""
    coins = [(found, image_size) for found in (detection, *other_faces)]
    if chosen_side is not None:
        side = side_holding(chosen_side, coins)
    else:
        wanted = max(measured_side(found, margin_pct, image_size)[0] for found, _ in coins)
        side = tightened_side(wanted, coins, margin_pct)
    offset = vertical_offsets(coins, side, margin_pct)[0]
    return coin_square(detection, side, image_size, offset)


def plan_corrections(
    records: list[FrameRecord],
    squares: Mapping[str, Square],
    name: str,
    square: Square,
    image_sizes: Mapping[str, tuple[int, int]],
    *,
    mark: bool,
    coins: Mapping[str, CoinDetection] | None = None,
) -> list[Correction]:
    """What giving `name` the frame `square` rewrites: the image, and the other faces
    of its number whose side differs (same centre). `squares` holds the frames as they
    are meant to be, pending corrections included. A new side too small for the coin
    of another face (`coins`) is raised for all the faces; the edited image's own coin
    does not bind the operator, who may be correcting a wrong detection."""
    edited = next(record for record in records if record.name == name)
    size = image_sizes[name]
    found = {
        record.name: coin
        for record in records
        if record.number == edited.number
        and record.name != name
        and (coin := (coins or {}).get(record.name)) is not None
        and coin.confident
    }
    first = clamp_square(*square, size)
    side = first[2]
    before = squares.get(name)
    if before is None or before[2] != side:  # a move alone leaves the sizes as they are
        side = side_holding(
            side, [(coin, image_sizes.get(face, size)) for face, coin in found.items()]
        )
    raised = side > first[2]
    if raised:  # same centre, moved only to hold its own coin
        own = (coins or {}).get(name)
        first = holding_square(first, side, own, size)
    plan = [Correction(name, first, mark, raised and mark)]
    for record in records:
        current = squares.get(record.name)
        if record.name == name or record.number != edited.number or current is None:
            continue
        if current[2] != side:
            resized = holding_square(
                current, side, found.get(record.name), image_sizes.get(record.name, size)
            )
            plan.append(
                Correction(record.name, resized, record.corrected, raised and record.corrected)
            )
    return plan


def apply_corrections(
    session: CaptureSession,
    runner: ExportRunner,
    corrections: list[Correction],
    *,
    progress: Callable[[str], None] | None = None,
) -> list[CorrectionResult]:
    """Rewrites the exports of each image, then the obverse + reverse view.

    Never raises: an image that fails is journaled, keeps its frame on record and
    does not stop the others.
    """
    results = []
    for correction in corrections:
        if progress is not None:
            progress(correction.name)
        try:
            error = _apply_one(session, runner, correction)
        except Exception as exc:
            get_logger().exception("frame check: correcting %s failed", correction.name)
            error = f"{type(exc).__name__}: {exc}"
            _journal_failure(session, correction.name, error)
        results.append(CorrectionResult(correction.name, correction.square, error))
    written = [result.name for result in results if not result.error]
    if written:
        try:
            rebuild_assembly(session, written[0], True, runner=runner, via="check")
        except Exception:
            get_logger().exception("frame check: the view of %s failed", written[0])
    session.reset_number_sides()
    return results


def _apply_one(session: CaptureSession, runner: ExportRunner, correction: Correction) -> str:
    name = correction.name
    context = rebuild_export_context(
        name, session.paths, session.fs, session.campaign.capture.extensions
    )
    if context is None:
        message = "RAW missing or image never framed"
        _journal_failure(session, name, message)
        return message
    x, y, side = correction.square
    # Says, should the run be cut short, that the files may not match the frame on record.
    session.journal.log(
        "FRAMING",
        CORRECTION_STARTED,
        image=name,
        details={"target": {"x": x, "y": y, "side": side}},
    )
    new_context = replace(context, x=x, y=y, width=side, height=side, angle_deg=0.0)
    failure = regenerate_exports(
        session,
        name,
        new_context,
        runner=runner,
        via="check",
        failed_action="correction_failed",
    )
    if failure:
        return failure
    details: dict[str, object] = {
        "x": x,
        "y": y,
        "width": side,
        "height": side,
        "angle_deg": 0.0,
        "confidence": 1.0,
        "side_px": side,
        "before": {"x": context.x, "y": context.y, "side": context.width},
    }
    if not correction.mark:
        details["reason"] = "number_side_corrected"
    if correction.coin_fit:
        details["coin_fit"] = True
    session.journal.log(
        "FRAMING", CORRECTED if correction.mark else "resized", image=name, details=details
    )
    return ""


def file_stamp(path: Path) -> list[int] | None:
    """Size and modification time of a file: tells a photo taken again apart."""
    try:
        status = path.stat()
    except OSError:
        return None
    return [status.st_size, status.st_mtime_ns]


def _same_photo(entries: list[dict], raw_path: Path) -> bool:
    for entry in reversed(entries):
        if entry.get("type") == "FRAMING" and entry.get("action") == CONFIRMED:
            return _same_stamp((entry.get("details") or {}).get("raw"), file_stamp(raw_path))
    return False


def _same_stamp(recorded: object, current: list[int] | None) -> bool:
    """Same size, and a date a copy through a FAT or exFAT disk may have rounded."""
    try:
        size, mtime_ns = recorded
        return size == current[0] and abs(mtime_ns - current[1]) <= _STAMP_TOLERANCE_NS
    except (TypeError, ValueError):
        return False


def confirm_frame(session: CaptureSession, name: str, raw_path: Path) -> str:
    """Records that the operator found the frame of `name` right: nothing is rewritten.
    Returns why it could not be recorded, `""` when it was."""
    try:
        session.journal.log("FRAMING", CONFIRMED, image=name, details={"raw": file_stamp(raw_path)})
    except Exception as exc:
        get_logger().exception("frame check: confirming %s failed", name)
        return f"{type(exc).__name__}: {exc}"
    return ""


def _journal_failure(session: CaptureSession, name: str, message: str) -> None:
    try:
        session.journal.log(
            "FRAMING",
            "correction_failed",
            image=name,
            level="error",
            details={"message": message},
            result="error",
        )
    except Exception:
        get_logger().exception("frame check: journaling the failure of %s failed", name)
