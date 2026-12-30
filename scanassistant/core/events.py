"""Events emitted by `core.session`.

`CaptureSession.pump()` returns a list of these dataclasses on every
call: the GUI consumes them to update the screen via
`scanassistant.i18n.t()`. Deliberately a plain returned list rather than
a subscriber registry: there's only ever one possible consumer (the Qt
loop), a full pub-sub bus would be unwarranted complexity.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scanassistant.project.book_store import BookReport


@dataclass(frozen=True)
class ImageDetected:
    path: Path
    size: int


@dataclass(frozen=True)
class ImageStabilized:
    path: Path
    duration_s: float


@dataclass(frozen=True)
class StabilizationTimedOut:
    """E-03: file never stabilized."""

    path: Path


@dataclass(frozen=True)
class ImageIngested:
    name: str
    source_file: str
    via: str


@dataclass(frozen=True)
class ImageStateChanged:
    name: str
    previous: str
    new: str


@dataclass(frozen=True)
class NameConflictDetected:
    name: str
    existing_path: str


@dataclass(frozen=True)
class NameConflictResolved:
    option: int
    old: str
    new: str


@dataclass(frozen=True)
class RotationChanged:
    """90° rotation cycle applied to the current image (V key)."""

    name: str
    rotation_deg: int  # 0 | 90 | 180 | 270


@dataclass(frozen=True)
class FramingApplied:
    """Detected/recomputed/edited frame applied to the current image."""

    name: str
    source: str  # auto | manual | raw
    level: str | None  # reliable | review | impossible | None (manual edit)
    confidence: float


@dataclass(frozen=True)
class ImageRejected:
    name: str


@dataclass(frozen=True)
class ImageRenamed:
    """The current image's assigned name changed (`CaptureSession.rename_current`)."""

    old: str
    new: str


@dataclass(frozen=True)
class Warning:
    code: str
    details: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class CriticalError:
    code: str
    details: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class CriticalResolved:
    """The cause of a critical suspension has been resolved ("Resume processing")."""

    code: str


@dataclass(frozen=True)
class WarningCleared:
    """What the warning `code` reported for one of `actions` has since succeeded: its
    banner can go. Other troubles share the code, and keep theirs."""

    code: str
    actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImageErrored:
    """Error tied to a single image (E-04 after retry, E-05, E-06)."""

    name: str
    code: str
    message: str


@dataclass(frozen=True)
class IdnoChanged:
    """A new idno was accepted (`CaptureSession.set_idno`): it names the files detected next."""

    idno: str
    previous: str


@dataclass(frozen=True)
class IdnoConfirmed:
    """The idno read again is the current one: nothing changed (double reading)."""

    idno: str


@dataclass(frozen=True)
class ChartArmedChanged:
    """The next detected file is (or is no longer) a colour-chart photo."""

    armed: bool


@dataclass(frozen=True)
class SeriesResetRequested:
    """Restart at 001 asked for `idno`; waits for confirm or cancel (`CaptureSession`)."""

    idno: str
    count: int  # images of the series (chart included) that would go to BACKUP
    expires_in_s: float


@dataclass(frozen=True)
class SeriesResetExpired:
    """The restart request was not confirmed in time, or no longer matches the current idno."""

    idno: str


@dataclass(frozen=True)
class SeriesResetDone:
    """The series of `idno` is in BACKUP: numbering restarts at the counter start."""

    idno: str
    names: tuple[str, ...]
    files: int


@dataclass(frozen=True)
class BookShotSaved:
    """`book` mode: the photo asked as `name` is now in RAW/."""

    idno: str
    name: str


@dataclass(frozen=True)
class BookShotDropped:
    """`book` mode: a photo asked from the camera is given up, its place is free again."""

    idno: str
    name: str
    reason: str  # camera | timeout | operator | stopped | restarted | not_ingested


@dataclass(frozen=True)
class BookRenameFailed:
    """`book` mode: the first view keeps its name `old`."""

    old: str
    new: str


@dataclass(frozen=True)
class BookNameTaken:
    """`book` mode: `name` already existed, the photo is stored as `used`."""

    name: str
    used: str


@dataclass(frozen=True)
class BookCheckNames:
    """`book` mode: the camera sent `files` files for the single photo `name`."""

    name: str
    files: int


@dataclass(frozen=True)
class BookExtraFiles:
    """`book` mode: one shot brought several files. `kept` took the photo `name`,
    `left` stay in the watched folder; which one is right cannot be told."""

    name: str
    kept: str
    left: tuple[str, ...]


@dataclass(frozen=True)
class BookFilesLeft:
    """`book` mode: photos announced by the camera and left on its card."""

    names: tuple[str, ...]


@dataclass(frozen=True)
class BookRenumbered:
    """`book` mode: photos renamed together. `status`: "done", "undone" (nothing
    changed, `error` says why) or "stuck" (unfinished, retried; no photo meanwhile)."""

    status: str
    kind: str  # "insert" | "close" | "cote"
    page: int
    idno: str
    error: str = ""
    photos: int = 0


@dataclass(frozen=True)
class BookLoaded:
    """`book` mode: `book.json` was rebuilt or repaired from RAW/."""

    report: BookReport


SessionEvent = (
    ImageDetected
    | ImageStabilized
    | StabilizationTimedOut
    | ImageIngested
    | ImageStateChanged
    | NameConflictDetected
    | NameConflictResolved
    | RotationChanged
    | FramingApplied
    | ImageRejected
    | ImageRenamed
    | Warning
    | CriticalError
    | CriticalResolved
    | WarningCleared
    | ImageErrored
    | IdnoChanged
    | IdnoConfirmed
    | ChartArmedChanged
    | SeriesResetRequested
    | SeriesResetExpired
    | BookShotSaved
    | BookShotDropped
    | BookRenameFailed
    | BookNameTaken
    | BookCheckNames
    | BookExtraFiles
    | BookFilesLeft
    | BookLoaded
    | BookRenumbered
    | SeriesResetDone
)
