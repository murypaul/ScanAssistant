"""Recentering of every square frame of a `master` campaign, then export regeneration.

Applies the capture rule to the whole campaign: for each inventory number (an image
alone when the names do not come from an idno), the coin is detected on each face's
embedded preview, the side is the largest face's coin plus the margin, and every
face's square is centered on its coin with that side (manual frames included). The
new frame is journaled (`FRAMING/recentered`, the same fields as any frame, so the
usual rebuild from the journal picks it up), TIFF and JPEG master are rewritten, then
the obverse + reverse view. Exports are written atomically by the export runner;
`RAW/` is only read. Runs outside the Qt thread: progress and cancellation go through
callbacks. Nothing here imports PySide6.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from scanassistant.core.assembly import (
    AssemblyResult,
    AssemblyTask,
    assembly_active,
    assembly_name,
    assembly_path,
    face_names,
)
from scanassistant.core.coin_centering import (
    CenteringProposal,
    coin_margin_px,
    measured_side,
    propose_square,
)
from scanassistant.core.completeness import raw_exists
from scanassistant.core.queue import EXPORT_TASK_KINDS, ExportContext, ExportFailure, ExportTask
from scanassistant.core.recovery import read_journal_entries, rebuild_export_context
from scanassistant.core.session import CaptureSession
from scanassistant.imaging.coin_detect import CoinDetection, detect_coin_in_preview
from scanassistant.imaging.preview import extract_preview
from scanassistant.imaging.raw import RawDecoder
from scanassistant.journal.techlog import get_logger
from scanassistant.project.campaign import (
    IDNO_COLUMN,
    KIND_COLUMN,
    MODE_MASTER,
    save_campaign,
)
from scanassistant.project.inventory import SOURCE_FILE_COLUMN, STATUS_COLUMN

ProgressCallback = Callable[[int, int, str], None]  # done, total, image name


class RecenterRefused(Exception):
    """The campaign is not in a state where frames can be recentered; `reason` is the code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class ImageOutcome:
    name: str
    # recentered | resized (coin not found: side only) | unchanged | kept | no_raw |
    # no_frame | chart | failed
    status: str
    reason: str = ""
    side_px: int | None = None
    coin_diameter_px: int | None = None
    coin_offset_px: float | None = None  # coin centre to frame centre, after
    margin_px: float | None = None  # coin edge to frame edge, after (negative: sticks out)
    bounded: bool = False  # the frame could not be centered: image edge
    seconds: float = 0.0
    square: tuple[int, int, int] | None = None  # x, y, side
    image_size: tuple[int, int] | None = None


@dataclass
class NumberOutcome:
    """The side given to the faces of one inventory number."""

    key: str
    side_px: int | None
    limited_to_image: bool = False
    faces: list[str] = field(default_factory=list)


@dataclass
class RecenterReport:
    total: int = 0
    outcomes: list[ImageOutcome] = field(default_factory=list)
    numbers: list[NumberOutcome] = field(default_factory=list)
    assemblies: int = 0
    assembly_failures: list[str] = field(default_factory=list)  # inventory numbers
    cancelled: bool = False
    seconds: float = 0.0

    def count(self, status: str) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == status)


@dataclass
class _Face:
    name: str
    context: ExportContext
    detection: CoinDetection | None
    size: tuple[int, int]
    failure: str = ""


def check_can_recenter(session: CaptureSession) -> None:
    """Raises `RecenterRefused` outside `master` mode, during a capture, or with exports running."""
    if session.campaign.mode != MODE_MASTER:
        raise RecenterRefused("not_master")
    if session.state.mode == "capture" or session.state.current_image is not None:
        raise RecenterRefused("capture_active")
    if session.export_queue.pending_tasks():
        raise RecenterRefused("exports_pending")


def store_coin_margin(session: CaptureSession, margin_pct: float) -> None:
    """Makes `margin_pct` the campaign's margin (`campaign.json`), so later captures follow."""
    if not 0 <= margin_pct <= 50:
        raise ValueError(f"coin margin out of range: {margin_pct!r}")
    if session.campaign.master.coin_margin_pct != margin_pct:
        session.campaign.master.coin_margin_pct = margin_pct
        save_campaign(session.campaign, session.paths.campaign_json)


def recenter_campaign(
    session: CaptureSession,
    decoder: RawDecoder,
    *,
    margin_pct: float | None = None,
    force: bool = False,
    progress: ProgressCallback | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> RecenterReport:
    """Recenters and regenerates every `done` image that still has its RAW.

    `margin_pct` (default: `master.coin_margin_pct`) is the margin on each side of the
    coin, % of its diameter. An image whose coin is not found with confidence takes the
    side of its number around its current centre; a number with no coin found is left
    alone. An image whose frame does not change is not regenerated unless `force`.
    Raises `RecenterRefused` (see `check_can_recenter`).
    """
    check_can_recenter(session)
    started = time.monotonic()
    margin = session.campaign.master.coin_margin_pct if margin_pct is None else margin_pct
    groups, skipped = _groups(session)
    total = sum(len(names) for names in groups.values()) + len(skipped)
    report = RecenterReport(total=total)
    entries = read_journal_entries(session.paths, session.fs)
    report.outcomes.extend(skipped)
    last: ImageOutcome | None = None
    done = len(skipped)

    session.journal.log(
        "FRAMING", "recenter_started", details={"images": total, "coin_margin_pct": margin}
    )
    for key, names in groups.items():
        if cancelled is not None and cancelled():
            report.cancelled = True
            break
        faces: list[_Face] = []
        for name in names:
            if cancelled is not None and cancelled():
                report.cancelled = True
                break
            if progress is not None:
                progress(done, total, name)
            done += 1
            try:
                face = _detect_face(session, decoder, name, entries, report)
            except Exception as exc:
                report.outcomes.append(_failed(session, name, "detection", exc))
                continue
            if face is not None:
                faces.append(face)
        if report.cancelled:
            break
        number = _number_side(key, faces, margin)
        report.numbers.append(number)
        regenerated: list[str] = []
        for face in faces:
            try:
                outcome = _recenter_face(session, face, number, margin, force)
            except Exception as exc:
                outcome = _failed(session, face.name, "recentering", exc)
            report.outcomes.append(outcome)
            number.faces.append(face.name)
            if outcome.status in ("recentered", "resized"):
                regenerated.append(face.name)
            if outcome.square is not None and outcome.status != "failed":
                last = outcome
        if faces:
            try:
                report.assemblies += _rebuild_assembly(session, faces[0].name, bool(regenerated))
            except Exception as exc:
                _failed(session, faces[0].name, "assembly", exc)
                report.assembly_failures.append(key)
    if last is not None and last.square is not None and last.image_size is not None:
        session.set_last_frame(*last.square, last.image_size)
    session.reset_number_sides()
    report.seconds = time.monotonic() - started
    if progress is not None:
        progress(done, total, "")
    session.journal.log(
        "FRAMING",
        "recenter_finished",
        details={
            "images": total,
            "recentered": report.count("recentered"),
            "resized": report.count("resized"),
            "unchanged": report.count("unchanged"),
            "kept": report.count("kept"),
            "failed": report.count("failed"),
            "assemblies": report.assemblies,
            "cancelled": report.cancelled,
            "seconds": round(report.seconds, 1),
        },
    )
    return report


def _groups(session: CaptureSession) -> tuple[dict[str, list[str]], list[ImageOutcome]]:
    """Finished images by inventory number (an image alone otherwise), and those left out."""
    by_idno = session.campaign.naming.source == "idno"
    groups: dict[str, list[str]] = {}
    skipped: list[ImageOutcome] = []
    for row in session.inventory.rows:
        if row.get(STATUS_COLUMN) != "done":
            continue
        name = row[session.inventory.name_column]
        if by_idno and row.get(KIND_COLUMN, "") == "chart":
            skipped.append(ImageOutcome(name, "chart"))
            continue
        idno = row.get(IDNO_COLUMN, "") if by_idno else ""
        groups.setdefault(idno or name, []).append(name)
    return groups, skipped


def _detect_face(
    session: CaptureSession,
    decoder: RawDecoder,
    name: str,
    entries: list[dict],
    report: RecenterReport,
) -> _Face | None:
    """The coin of one image, or `None` after recording why the image is left out."""
    if not raw_exists(session, name):
        report.outcomes.append(ImageOutcome(name, "no_raw"))
        return None
    context = rebuild_export_context(
        name, session.paths, session.fs, session.campaign.capture.extensions, entries=entries
    )
    if context is None:
        report.outcomes.append(ImageOutcome(name, "no_frame"))
        return None
    preview = extract_preview(
        context.raw_path, decoder, user_wb=session.campaign.imaging.white_balance
    )
    detection, size = detect_coin_in_preview(preview)
    return _Face(name, context, detection, size)


def _number_side(key: str, faces: list[_Face], margin_pct: float) -> NumberOutcome:
    """Side of the number: the largest of its faces' coins, or none when no coin was found."""
    sides = [
        measured_side(face.detection, margin_pct, face.size)
        for face in faces
        if face.detection is not None and face.detection.confident
    ]
    if not sides:
        return NumberOutcome(key, None)
    return NumberOutcome(key, max(side for side, _ in sides), any(limited for _, limited in sides))


def _recenter_face(
    session: CaptureSession, face: _Face, number: NumberOutcome, margin_pct: float, force: bool
) -> ImageOutcome:
    started = time.monotonic()
    context = face.context
    if number.side_px is None:
        reason = face.detection.reason if face.detection is not None else "no detection"
        session.journal.log(
            "FRAMING",
            "recenter_kept",
            image=face.name,
            details={"reason": reason, "x": context.x, "y": context.y},
        )
        return ImageOutcome(face.name, "kept", reason=reason, seconds=time.monotonic() - started)

    proposal = propose_square(
        face.detection,
        (context.x, context.y, context.width),
        face.size,
        margin_pct=margin_pct,
        group_side=number.side_px,
    )
    outcome = _outcome_of(face, proposal)
    same = (
        (proposal.x, proposal.y) == (context.x, context.y)
        and proposal.side == context.width == context.height
        and context.angle_deg == 0.0
    )
    if same and not force:
        outcome.status = "unchanged"
        outcome.seconds = time.monotonic() - started
        return outcome

    new_context = replace(
        context,
        x=proposal.x,
        y=proposal.y,
        width=proposal.side,
        height=proposal.side,
        angle_deg=0.0,
    )
    # The frame is journaled once the exports are written: an interruption or a failure
    # leaves the old frame on record, and the next run redoes this image.
    failure = _regenerate(session, face.name, new_context)
    outcome.seconds = time.monotonic() - started
    if failure:
        outcome.status = "failed"
        outcome.reason = failure
        return outcome
    details: dict[str, object] = {
        "x": proposal.x,
        "y": proposal.y,
        "width": proposal.side,
        "height": proposal.side,
        "angle_deg": 0.0,
        "confidence": proposal.confidence,
        "side_px": proposal.side,
        "before": {"x": context.x, "y": context.y, "side": context.width},
    }
    details.update(proposal.details)
    if proposal.reason:
        details["reason"] = proposal.reason
    session.journal.log(
        "FRAMING",
        "recentered" if proposal.centered else "resized",
        image=face.name,
        details=details,
    )
    return outcome


def _failed(session: CaptureSession, name: str, stage: str, exc: Exception) -> ImageOutcome:
    """An image the batch could not process: journaled, logged, listed in the report."""
    get_logger().exception("recentering: %s failed on %s", stage, name)
    message = f"{type(exc).__name__}: {exc}"
    try:
        session.journal.log(
            "FRAMING",
            "recenter_failed",
            image=name,
            level="error",
            details={"stage": stage, "message": message},
            result="error",
        )
    except Exception:
        get_logger().exception("recentering: journaling the failure of %s failed", name)
    return ImageOutcome(name, "failed", reason=f"{stage}: {message}")


def _outcome_of(face: _Face, proposal: CenteringProposal) -> ImageOutcome:
    outcome = ImageOutcome(
        face.name,
        "recentered" if proposal.centered else "resized",
        reason=proposal.reason,
        side_px=proposal.side,
        square=(proposal.x, proposal.y, proposal.side),
        image_size=face.size,
        bounded=bool(proposal.details.get("bounded_to_image")),
    )
    detection = face.detection
    if proposal.centered and detection is not None:
        outcome.coin_diameter_px = round(detection.diameter)
        outcome.coin_offset_px = float(
            (
                (detection.cx - (proposal.x + proposal.side / 2)) ** 2
                + (detection.cy - (proposal.y + proposal.side / 2)) ** 2
            )
            ** 0.5
        )
        outcome.margin_px = coin_margin_px(detection, proposal.x, proposal.y, proposal.side)
    return outcome


def _regenerate(session: CaptureSession, name: str, context: ExportContext) -> str:
    """Rewrites the enabled exports; returns the failure message, or ``""``."""
    exports = session.campaign.exports
    enabled = {
        "tiff": exports.tiff.enabled,
        "jpeg_master": exports.jpeg_master.enabled,
        "jpeg_positive": exports.jpeg_positive.enabled,
    }
    for kind in EXPORT_TASK_KINDS:
        if not enabled.get(kind):
            continue
        try:
            result = session.export_runner.run(ExportTask(name, kind, context))
        except Exception as exc:
            get_logger().exception("recentering: %s export failed on %s", kind, name)
            message = f"{type(exc).__name__}: {exc}"
        else:
            if not isinstance(result, ExportFailure):
                session.journal.log(
                    "EXPORT",
                    kind,
                    image=name,
                    details={
                        "x": context.x,
                        "y": context.y,
                        "width": context.width,
                        "height": context.height,
                        "angle_deg": context.angle_deg,
                        "rotation_deg": context.rotation_deg,
                        "via": "recenter",
                    },
                )
                continue
            message = f"{result.code}: {result.message}"
        session.journal.log(
            "FRAMING",
            "recenter_failed",
            image=name,
            level="error",
            details={"stage": kind, "message": message},
            result="error",
        )
        return message
    return ""


def _rebuild_assembly(session: CaptureSession, face: str, regenerated: bool) -> int:
    """Rebuilds the obverse + reverse view of `face`'s idno; 1 if written.

    Done when a face was regenerated, or when the view is missing or older than a face
    (a previous run was interrupted between the two).
    """
    campaign = session.campaign
    if not assembly_active(campaign):
        return 0
    row = session.inventory.row(face) or {}
    idno = row.get(IDNO_COLUMN, "")
    if not idno or row.get(KIND_COLUMN, "") == "chart":
        return 0
    faces = face_names(campaign, idno)
    tiffs = [session.paths.tiff_dir / f"{name}.tif" for name in faces]
    if not all(tiff.exists() for tiff in tiffs):
        return 0
    view = assembly_path(session.paths, assembly_name(campaign, idno))
    if (
        not regenerated
        and view.exists()
        and view.stat().st_mtime >= max(tiff.stat().st_mtime for tiff in tiffs)
    ):
        return 0
    raw = next(
        (
            p
            for p in session.fs.list_dir(session.paths.raw_dir)
            if p.stem == faces[0] and p.suffix.lower() != ".xmp"
        ),
        None,
    )
    task = AssemblyTask(
        name=assembly_name(campaign, idno),
        idno=idno,
        faces=faces,
        raw_path=raw,
        source_file=(session.inventory.row(faces[0]) or {}).get(SOURCE_FILE_COLUMN, ""),
    )
    result = session.export_runner.run(task)
    if isinstance(result, AssemblyResult) and result.written:
        session.journal.log(
            "ASSEMBLY",
            "written",
            details={
                "idno": idno,
                "faces": list(faces),
                "size_px": list(result.size_px),
                "path": str(result.path),
                "via": "recenter",
            },
        )
        return 1
    if isinstance(result, AssemblyResult):
        # Faces of different sizes, or one missing: a refusal, not a failure.
        session.journal.log(
            "ASSEMBLY",
            "skipped",
            details={"idno": idno, "reason": result.reason, "via": "recenter"},
        )
        return 0
    message = f"{result.code}: {result.message}" if isinstance(result, ExportFailure) else "?"
    session.journal.log(
        "ASSEMBLY",
        "failed",
        level="error",
        details={"idno": idno, "error": message},
        result="error",
    )
    return 0
