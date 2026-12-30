"""Model and persistence for `state.json`."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scanassistant.i18n import msg
from scanassistant.project.errors import InvalidCampaignError
from scanassistant.utils.atomic import atomic_write_text
from scanassistant.utils.persistence import Persisted, Reader, SchemaMigrations, to_plain

SCHEMA_VERSION = 1

# Steps bringing an older `state.json` to `SCHEMA_VERSION`; none yet. (The
# `orientation` -> `rotation_deg` rename is a field-level fallback in
# `_from_dict`, not a versioned step.)
MIGRATIONS = SchemaMigrations(SCHEMA_VERSION)


@dataclass
class FramingState(Persisted):
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    angle_deg: float = 0.0
    confidence: float = 0.0
    source: str = "auto"  # auto | manual | raw


@dataclass
class LastFrameState(Persisted):
    """Last square frame of a `master` campaign, as fractions of the reference image.

    `x` and `y` over the width and the height; `side` over the short side.
    """

    x: float = 0.0
    y: float = 0.0
    side: float = 0.0


@dataclass
class ContentFramingState(Persisted):
    """Content frame within the support frame (`imaging.content_framing`),
    for the reading positive only — never applied to the master."""

    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    fill: float = 0.0
    area_ratio: float = 0.0
    outcome: str = "deferred"  # applied | deferred | manual
    # Same crop as x/y/width/height, as fractions of `master.pixels`' own
    # width/height — resolution-independent, so a reviewer can re-open this
    # exact crop later regardless of what resolution `master.pixels` was at
    # this particular export. `None` for entries recorded before this field
    # existed.
    content_frame_fraction: tuple[float, float, float, float] | None = None
    # Deskew, degrees — only ever set for `outcome == "manual"` (an
    # operator's own crop, calibration screen); `0.0` for every automatic
    # detection.
    angle_deg: float = 0.0


@dataclass
class CurrentImageState(Persisted):
    assigned_name: str
    source_file: str = ""
    extension: str = ""
    state: str = "IN_REVIEW"
    rotation_deg: int = 0  # 0 | 90 | 180 | 270, clockwise (V key)
    framing: FramingState = field(default_factory=FramingState)
    # None until the jpeg_positive export has run at least once for this
    # image — distinct from a present-but-"deferred" entry (tried, not
    # confident enough to apply): a reviewer tool needs to tell "never
    # processed" apart from "processed, nothing to flag".
    content_framing: ContentFramingState | None = None
    exports: dict[str, str] = field(default_factory=dict)


@dataclass
class ExportQueueEntry(Persisted):
    name: str
    tasks: list[str] = field(default_factory=list)


@dataclass
class IgnoredFile(Persisted):
    name: str
    size: int
    mtime: float
    reason: str


@dataclass
class ErrorImage(Persisted):
    """Error tied to a single image (E-04 after retry, E-05, E-06)."""

    name: str
    code: str  # E-04 | E-05 | E-06
    message: str
    kind: str | None = None  # export kind affected (E-06 only)


@dataclass
class ProjectState(Persisted):
    schema_version: int = SCHEMA_VERSION
    mode: str = "preparation"  # preparation | capture | pause
    csv_cursor: int = 0
    current_image: CurrentImageState | None = None
    export_queue: list[ExportQueueEntry] = field(default_factory=list)
    ignored_files: list[IgnoredFile] = field(default_factory=list)
    pause_queue: list[str] = field(default_factory=list)
    error_images: list[ErrorImage] = field(default_factory=list)
    # Naming by idno (`naming.source == "idno"`); omitted from the file while
    # at their default, so a CSV campaign's `state.json` never carries them.
    # `current_idno`: the idno that names the images detected from now on.
    # `chart_armed`: the next detected file is a colour-chart photo.
    # `file_marks`: watched-folder file name -> {"idno": str, "chart": bool},
    # set at detection and removed at ingestion.
    current_idno: str = ""
    chart_armed: bool = False
    file_marks: dict[str, dict[str, Any]] = field(default_factory=dict)
    # `master` mode: the frame proposed for the next image; omitted while unset.
    last_frame: LastFrameState | None = None
    # Changes that could not be written to `inventory.csv` (changed by another
    # program), as `Inventory.unwritten_rows` gives them; omitted while empty.
    unwritten_rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    # `Inventory.cursor_context` of `csv_cursor`, to find the row again in a file edited
    # since; omitted until a cursor has been saved.
    cursor_row: dict[str, Any] | None = None
    # `book` mode, both omitted while empty. `book_shots`: photos asked from the
    # camera whose file is not detected yet, oldest first. `book_rename`: the
    # renaming of a first view under way, to finish after a power cut.
    book_shots: list[dict[str, Any]] = field(default_factory=list)
    book_rename: dict[str, str] | None = None
    # `book_left_on_card`: photos left on the card when capture stopped, to be told at
    # the next start.
    book_left_on_card: list[str] = field(default_factory=list)
    # `book_reject`: the rejection of a stored photo under way, to finish after a
    # power cut. Omitted while none.
    book_reject: dict[str, str] | None = None
    # Images validated before their frame was found: their exports are not queued
    # yet. Omitted while empty.
    held_exports: list[CurrentImageState] = field(default_factory=list)
    # The file about to be moved into `RAW/`, to record it after a power cut between
    # the move and its record. Omitted while none.
    ingest_intent: dict[str, Any] | None = None


# Keys omitted from the file while at their default value, with that default.
_OMITTED_AT_DEFAULT: dict[str, Any] = {
    "current_idno": "",
    "chart_armed": False,
    "file_marks": {},
    "last_frame": None,
    "unwritten_rows": {},
    "cursor_row": None,
    "book_shots": [],
    "book_rename": None,
    "book_left_on_card": [],
    "book_reject": None,
    "held_exports": [],
    "ingest_intent": None,
}


def load_state(path: Path) -> ProjectState:
    """Loads `state.json`.

    A version newer than the one known raises `SchemaTooNewError`: the
    recovery data of a newer version is not interpreted by guesswork.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("state.json: top level must be a JSON object")
    return _from_dict(MIGRATIONS.upgrade(data), Reader(path))


def save_state(state: ProjectState, path: Path) -> None:
    """Writes `state.json` atomically, on every structuring event."""
    atomic_write_text(Path(path), json.dumps(_to_dict(state), indent=2, ensure_ascii=False) + "\n")


def _to_dict(state: ProjectState) -> dict[str, Any]:
    data: dict[str, Any] = to_plain(state)
    for key, default in _OMITTED_AT_DEFAULT.items():
        if data.get(key) == default:
            del data[key]
    return data


_CURRENT_IMAGE_KEYS = frozenset(
    {
        "assigned_name", "source_file", "extension", "state", "rotation_deg", "orientation",
        "framing", "content_framing", "exports",
    }
)  # fmt: skip
_STATE_KEYS = frozenset(
    {
        "schema_version", "mode", "csv_cursor", "current_image", "export_queue",
        "ignored_files", "pause_queue", "error_images", "current_idno", "chart_armed",
        "file_marks", "last_frame", "unwritten_rows",
        "cursor_row", "book_shots", "book_rename", "held_exports",
        "book_left_on_card", "book_reject", "ingest_intent",
    }
)  # fmt: skip


def _from_dict(data: dict[str, Any], reader: Reader | None = None) -> ProjectState:
    reader = reader or Reader("state.json")
    current_image_data = data.get("current_image")
    current_image = None
    if isinstance(current_image_data, dict):
        current_image = _current_image(current_image_data, reader, "current_image")
    state = ProjectState(
        schema_version=data.get("schema_version", SCHEMA_VERSION),
        mode=data.get("mode", "preparation"),
        csv_cursor=data.get("csv_cursor", 0),
        current_image=current_image,
        export_queue=[
            reader.build(ExportQueueEntry, e, "export_queue[]")
            for e in data.get("export_queue", [])
        ],
        ignored_files=[
            reader.build(IgnoredFile, f, "ignored_files[]") for f in data.get("ignored_files", [])
        ],
        pause_queue=list(data.get("pause_queue", [])),
        error_images=[
            reader.build(ErrorImage, e, "error_images[]") for e in data.get("error_images", [])
        ],
        current_idno=_typed(data, "current_idno", str, ""),
        chart_armed=_typed(data, "chart_armed", bool, False),
        file_marks=_file_marks(data.get("file_marks", {})),
        last_frame=_last_frame(data.get("last_frame"), reader),
        unwritten_rows=_unwritten_rows(data.get("unwritten_rows")),
        cursor_row=_cursor_row(data.get("cursor_row")),
        book_shots=_book_shots(data.get("book_shots")),
        book_rename=_book_rename(data.get("book_rename")),
        book_left_on_card=_names(data.get("book_left_on_card")),
        book_reject=_book_reject(data.get("book_reject")),
        held_exports=_held_exports(data.get("held_exports"), reader),
        ingest_intent=_ingest_intent(data.get("ingest_intent")),
    )
    for key, value in data.items():
        if key not in _STATE_KEYS:
            state.unknown_fields[key] = value
            reader.report(key)
    return state


def _current_image(data: dict[str, Any], reader: Reader, key_path: str) -> CurrentImageState:
    content_framing_data = data.get("content_framing")
    content_framing = (
        reader.build(ContentFramingState, content_framing_data, f"{key_path}.content_framing")
        if isinstance(content_framing_data, dict)
        else None
    )
    image = CurrentImageState(
        assigned_name=data["assigned_name"],
        source_file=data.get("source_file", ""),
        extension=data.get("extension", ""),
        state=data.get("state", "IN_REVIEW"),
        rotation_deg=data.get(
            "rotation_deg",
            # Reads a state.json written before the orientation -> rotation_deg
            # migration: "vertical" becomes a 90° rotation, "horizontal" 0°.
            90 if data.get("orientation") == "vertical" else 0,
        ),
        framing=reader.build(FramingState, data.get("framing", {}), f"{key_path}.framing"),
        content_framing=content_framing,
        exports=data.get("exports", {}),
    )
    for key, value in data.items():
        if key not in _CURRENT_IMAGE_KEYS:
            image.unknown_fields[key] = value
            reader.report(f"{key_path}.{key}")
    return image


def _held_exports(value: Any, reader: Reader) -> list[CurrentImageState]:
    """A damaged entry is left aside: it must not stop the campaign from opening."""
    if not isinstance(value, list):
        return []
    held: list[CurrentImageState] = []
    for entry in value:
        if isinstance(entry, dict) and isinstance(entry.get("assigned_name"), str):
            try:
                held.append(_current_image(entry, reader, "held_exports[]"))
            except (TypeError, ValueError, KeyError):
                continue
    return held


def _last_frame(value: Any, reader: Reader) -> LastFrameState | None:
    """Tolerant read: anything but a usable frame means "none yet" (initial frame)."""
    if not isinstance(value, dict):
        return None
    frame = reader.build(LastFrameState, value, "last_frame")
    numbers = (frame.x, frame.y, frame.side)
    if not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in numbers):
        return None
    if not (0 <= frame.x <= 1 and 0 <= frame.y <= 1 and 0 < frame.side <= 1):
        return None
    return frame


def _typed(data: dict[str, Any], key: str, kind: type, default: Any) -> Any:
    value = data.get(key, default)
    if not isinstance(value, kind):
        raise InvalidCampaignError(f"state.json {key}", msg("msg.value.type", kind=kind.__name__))
    return value


def _unwritten_rows(value: Any) -> dict[str, dict[str, Any]]:
    """A damaged entry is left aside: it must not stop the campaign from opening."""
    if not isinstance(value, dict):
        return {}
    changes: dict[str, dict[str, Any]] = {}
    for name, change in value.items():
        if not isinstance(change, dict):
            continue
        entry: dict[str, Any] = {
            key: change[key] for key in ("to", "was") if _progress_pair(change.get(key))
        }
        if not entry or ("to" in change and "to" not in entry):  # never read as a removal
            continue
        if isinstance(change.get("row"), dict):
            entry["row"] = {str(k): str(v) for k, v in change["row"].items()}
        changes[str(name)] = entry
    return changes


def _progress_pair(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 2
        and value[0] in ("todo", "done")
        and isinstance(value[1], str)
    )


def _cursor_row(value: Any) -> dict[str, Any] | None:
    kinds = {"index": int, "name": str, "status": str, "before": list, "after": list}
    if isinstance(value, dict) and all(isinstance(value.get(k), t) for k, t in kinds.items()):
        return value
    return None


def _book_shots(value: Any) -> list[dict[str, Any]]:
    return [e for e in value if isinstance(e, dict)] if isinstance(value, list) else []


def _names(value: Any) -> list[str]:
    return [e for e in value if isinstance(e, str)] if isinstance(value, list) else []


def _book_reject(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    entry = {k: v for k, v in value.items() if isinstance(v, str) and v}
    return entry if {"idno", "name"} <= entry.keys() else None


def _ingest_intent(value: Any) -> dict[str, Any] | None:
    kinds = {"name": str, "file": str, "size": int}
    if isinstance(value, dict) and all(isinstance(value.get(k), t) for k, t in kinds.items()):
        return value
    return None


def _book_rename(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    entry = {k: v for k, v in value.items() if isinstance(v, str) and v}
    return entry if {"idno", "old", "new"} <= entry.keys() else None


def _file_marks(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict) or not all(isinstance(m, dict) for m in value.values()):
        raise InvalidCampaignError("state.json file_marks", msg("msg.value.map_objects"))
    return {str(name): dict(mark) for name, mark in value.items()}
