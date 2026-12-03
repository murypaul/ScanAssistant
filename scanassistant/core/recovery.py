"""Rebuilding export context from the journal.

For an image that's no longer the current one (`state.current_image`
doesn't describe it anymore), the JSONL journal is the only durable
source of the applied frame/orientation: this module replays the events
for an image to rebuild a complete `ExportContext`, used to regenerate a
failed export (`CaptureSession.retry_error_image`) or recover after an
unclean shutdown (`core.crash_recovery`). Also re-applies a positive-review
manual override (`project.positive_overrides`) if one was ever confirmed
for this image, so a rebuild never silently reverts to the automatic
content frame.
"""

from __future__ import annotations

import json

from scanassistant.core.fs import FileSystem
from scanassistant.core.queue import ExportContext
from scanassistant.project.layout import CampaignPaths
from scanassistant.project.positive_overrides import load_positive_overrides

# A FRAMING journal entry carries all these fields in `details` when it
# describes an effective frame. Checked together with `type == "FRAMING"`
# below, not on the key names alone: any other event type that happened to
# use these same five names in its own `details` would otherwise be
# silently mistaken for the support frame here.
_FRAME_DETAIL_KEYS = ("x", "y", "width", "height", "angle_deg")


def read_journal_entries(paths: CampaignPaths, fs: FileSystem) -> list[dict]:
    """Replays every `LOGS/events_*.jsonl` file, in chronological order."""
    entries: list[dict] = []
    for log_path in sorted(fs.list_dir(paths.logs_dir)):
        if log_path.suffix != ".jsonl":
            continue
        for line in fs.read_text(log_path).splitlines():
            line = line.strip()
            if not line:
                continue
            entries.append(json.loads(line))
    return entries


def _entries_of_current_image(entries: list[dict], name: str) -> list[dict]:
    """Entries of the image now called `name`, since its last attribution.

    A name is reused (rejected then shot again, series restarted): frame and
    rotation of the previous image must not leak into the new one. The last
    `NAMING/assigned` or `NAMING/renamed` onto the name opens the current image.
    A rename moves the image, not its history: the entries logged under the old
    name before the rename belong to it too, and are followed back through
    successive renames.
    """
    own = [(i, e) for i, e in enumerate(entries) if e.get("image") == name]
    start = 0
    for position, (_, entry) in enumerate(own):
        if entry.get("type") == "NAMING" and entry.get("action") in ("assigned", "renamed"):
            start = position
    if not own:
        return []
    current = [e for _, e in own[start:]]
    opener_index, opener = own[start]
    old = (opener.get("details") or {}).get("old")
    if opener.get("action") == "renamed" and isinstance(old, str) and old != name:
        return _entries_of_current_image(entries[:opener_index], old) + current
    return current


def rebuild_export_context(
    name: str,
    paths: CampaignPaths,
    fs: FileSystem,
    extensions: list[str],
    *,
    entries: list[dict] | None = None,
) -> ExportContext | None:
    """Rebuilds `name`'s export context from the journal.

    Returns `None` if the RAW is no longer in `RAW/` or if no frame was
    ever logged for this image (nothing to rebuild).

    `extensions` (`campaign.capture.extensions`) restricts the `RAW/`
    lookup to actual RAW files: a sidecar (`.xmp`…) shares the same stem
    as its RAW and directory listing order isn't alphabetical, so matching
    on stem alone could silently pick the sidecar instead.
    """
    allowed = {e.lower() for e in extensions}
    raw_candidates = [
        p
        for p in fs.list_dir(paths.raw_dir)
        if p.is_file() and p.stem == name and p.suffix.lower() in allowed
    ]
    if not raw_candidates:
        return None
    raw_path = raw_candidates[0]

    own_entries = _entries_of_current_image(entries or read_journal_entries(paths, fs), name)

    source_file = ""
    idno = ""
    chart = False
    rotation_deg = 0
    frame: dict[str, object] | None = None
    for entry in own_entries:
        details = entry.get("details") or {}
        if entry.get("type") == "NAMING" and entry.get("action") in ("assigned", "renamed"):
            source_file = details.get("source_file", source_file)
            idno = str(details.get("idno", idno))
            if "idno" in details or "kind" in details:
                chart = details.get("kind") == "chart"
        if entry.get("type") == "FRAMING" and entry.get("action") == "rotation":
            rotation_deg = int(details.get("rotation_deg", {}).get("after", rotation_deg))
        elif entry.get("type") == "FRAMING" and entry.get("action") == "orientation":
            # Journal written before the orientation -> rotation_deg migration.
            legacy = details.get("orientation", {}).get("after")
            rotation_deg = 90 if legacy == "vertical" else 0
        if entry.get("type") == "FRAMING" and all(key in details for key in _FRAME_DETAIL_KEYS):
            frame = details  # most recent wins (entries are chronological)

    if frame is None:
        return None

    override = load_positive_overrides(paths, fs).get(name)

    return ExportContext(
        raw_path=raw_path,
        extension=raw_path.suffix,
        source_file=source_file,
        rotation_deg=rotation_deg,
        x=int(frame["x"]),  # type: ignore[call-overload]
        y=int(frame["y"]),  # type: ignore[call-overload]
        width=int(frame["width"]),  # type: ignore[call-overload]
        height=int(frame["height"]),  # type: ignore[call-overload]
        angle_deg=float(frame["angle_deg"]),  # type: ignore[arg-type]
        idno=idno,
        chart=chart,
        manual_print_dmin=override.print_dmin if override else None,
        manual_print_exposure_shift=override.print_exposure_shift if override else None,
        manual_print_contrast=override.print_contrast if override else None,
        manual_print_paper_black=override.print_paper_black if override else None,
        manual_print_paper_soft_clip=override.print_paper_soft_clip if override else None,
        manual_print_content_frame=override.print_content_frame if override else None,
        manual_print_content_frame_angle_deg=(
            override.print_content_frame_angle_deg if override else 0.0
        ),
    )
