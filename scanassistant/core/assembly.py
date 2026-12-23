"""Obverse + reverse view of an idno (`master` mode): names, task and runner.

The view is built from the two exported TIFF of the idno, never from a RAW, and
has no inventory row. The session decides when to build it and when to drop it
(`core.session`); `run_assembly` only builds it, on the export executor's thread.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from scanassistant.core.events import SessionEvent
from scanassistant.core.events import Warning as WarningEvent
from scanassistant.core.frame_marks import coin_of
from scanassistant.core.fs import FileSystem, RealFileSystem
from scanassistant.core.metadata_step import write_derivative_metadata
from scanassistant.core.naming import (
    CounterState,
    NamingContext,
    NamingTemplate,
    fold_name,
    render,
)
from scanassistant.core.queue import (
    ExportContext,
    ExportExecutor,
    ExportFailure,
    ExportQueue,
    ExportResult,
    ExportRunner,
    ExportTask,
)
from scanassistant.core.recovery import (
    entries_of_image,
    read_journal_entries,
    rebuild_export_context,
)
from scanassistant.imaging.assembly import assemble_faces, face_size
from scanassistant.imaging.coin_detect import CoinDetection
from scanassistant.imaging.face_seam import SeamOutcome
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.metadata.writer import ASSEMBLY_TYPE, MetadataWriter
from scanassistant.project.campaign import IDNO_COLUMN, KIND_COLUMN, MODE_MASTER, Campaign
from scanassistant.project.inventory import SOURCE_FILE_COLUMN, Inventory
from scanassistant.project.layout import CampaignPaths

ASSEMBLY_KIND = "assembly"
_IDNO_FIELD = "idno"
SKIP_SIZES = "different_sizes"
SKIP_FACE_MISSING = "face_missing"


@dataclass(frozen=True)
class AssemblyTask(ExportTask):
    """Build the view of `idno` (`name` is the view's own name, not an image's)."""

    kind: str = ASSEMBLY_KIND
    idno: str = ""
    faces: tuple[str, str] = ("", "")
    # Session counter at queuing time: a task older than the idno's current
    # generation was overtaken by an operation that touched a face.
    generation: int = 0
    raw_path: Path | None = None  # RAW of the obverse (EXIF source)
    source_file: str = ""
    resumed: bool = False  # queued when the campaign was opened, not by an export


@dataclass(frozen=True)
class AssemblyResult(ExportResult):
    """Outcome of an `AssemblyTask`: written, or skipped with the reason."""

    written: bool = False
    reason: str = ""
    path: Path | None = None
    size_px: tuple[int, int] = (0, 0)
    face_sizes: tuple[tuple[int, int], tuple[int, int]] | None = None


def assembly_active(campaign: Campaign) -> bool:
    """True when the campaign builds obverse + reverse views."""
    return (
        campaign.mode == MODE_MASTER
        and campaign.naming.source == "idno"
        and campaign.master.assembly.enabled
    )


def face_names(campaign: Campaign, idno: str) -> tuple[str, str]:
    """Names of the obverse (first number of the counter) and the reverse (second)."""
    naming = campaign.naming
    template = naming.build_template()
    transforms = naming.build_transforms()
    context = NamingContext(values={_IDNO_FIELD: idno})
    config = template.counter_config(0)
    obverse, reverse = (
        render(template, context, CounterState().with_next(0, number), transforms).name
        for number in (config.start, config.start + config.step)
    )
    return obverse, reverse


def assembly_name(campaign: Campaign, idno: str) -> str:
    """Name of the view of `idno` (`{idno}-000` by default)."""
    template = NamingTemplate(campaign.master.assembly.template)
    context = NamingContext(values={_IDNO_FIELD: idno})
    return render(template, context, transforms=campaign.naming.build_transforms()).name


def assembly_path(paths: CampaignPaths, name: str) -> Path:
    return paths.assembly_dir / f"{name}.jpg"


def run_assembly(
    task: AssemblyTask,
    *,
    campaign: Campaign,
    paths: CampaignPaths,
    metadata_writer: MetadataWriter,
    journal: Journal,
) -> AssemblyResult | ExportFailure:
    """Builds the view; never raises (a failure is `E-31`, the faces are untouched)."""
    try:
        return _build(task, campaign, paths, metadata_writer, journal)
    except Exception as exc:
        get_logger().exception("assembly of %s failed", task.idno)
        return ExportFailure(code="E-31", message=f"{type(exc).__name__}: {exc}")


def _build(
    task: AssemblyTask,
    campaign: Campaign,
    paths: CampaignPaths,
    metadata_writer: MetadataWriter,
    journal: Journal,
) -> AssemblyResult:
    sources = [paths.tiff_dir / f"{face}.tif" for face in task.faces]
    if not all(source.exists() for source in sources):
        return AssemblyResult(reason=SKIP_FACE_MISSING)
    obverse_size, reverse_size = (face_size(source) for source in sources)
    if obverse_size != reverse_size:
        return AssemblyResult(reason=SKIP_SIZES, face_sizes=(obverse_size, reverse_size))

    destination = assembly_path(paths, task.name)
    size = assemble_faces(
        sources[0],
        sources[1],
        destination,
        quality=campaign.master.assembly.quality,
        subsampling=campaign.master.jpeg_subsampling,
        blend=campaign.master.assembly.blend_seam,
        coins=(
            _coins_of_faces(task.faces, obverse_size, campaign, paths)
            if campaign.master.assembly.blend_seam
            else (None, None)
        ),
        on_seam=lambda seam: _journal_seam(journal, task.idno, seam),
    )
    context = ExportContext(
        raw_path=task.raw_path or paths.raw_dir / task.faces[0],
        extension="",
        source_file=task.source_file,
        rotation_deg=0,
        x=0,
        y=0,
        width=size[0],
        height=size[1],
        angle_deg=0.0,
        idno=task.idno,
    )
    outcome = write_derivative_metadata(
        metadata_writer,
        journal,
        iptc=campaign.iptc,
        name=task.name,
        context=context,
        derivative_path=destination,
        relation=task.faces,
        object_type=ASSEMBLY_TYPE,
    )
    return AssemblyResult(
        written=True,
        path=destination,
        size_px=size,
        metadata_missing=outcome == "missing",
    )


def _coins_of_faces(
    faces: tuple[str, str],
    face_px: tuple[int, int],
    campaign: Campaign,
    paths: CampaignPaths,
) -> tuple[CoinDetection | None, CoinDetection | None]:
    """The coin of each face in its exported pixels, from the journaled frame and
    detection; `None` where the journal does not tell (the face is then searched)."""
    fs = RealFileSystem()
    try:
        entries = read_journal_entries(paths, fs)
    except Exception:
        get_logger().exception("reading the journal for the coins failed")
        return (None, None)

    def coin_in_face(name: str) -> CoinDetection | None:
        try:
            context = rebuild_export_context(
                name, paths, fs, campaign.capture.extensions, entries=entries
            )
            coin = coin_of(entries_of_image(entries, name))
            if context is None or coin is None or context.width <= 0:
                return None
            scale = face_px[0] / context.width
            cx, cy = (coin.cx - context.x) * scale, (coin.cy - context.y) * scale
            for _ in range((context.rotation_deg // 90) % 4):  # square faces, clockwise
                cx, cy = face_px[0] - cy, cx
            return CoinDetection(cx, cy, coin.diameter * scale, coin.confidence)
        except Exception:
            get_logger().exception("reading the coin of %s failed", name)
            return None

    obverse, reverse = (coin_in_face(name) for name in faces)
    return obverse, reverse


def _journal_seam(journal: Journal, idno: str, seam: SeamOutcome) -> None:
    details: dict[str, object] = {
        "idno": idno,
        "blended": seam.blended,
        "step_before": round(seam.step_before, 2),
        "step_after": round(seam.step_after, 2),
    }
    if seam.reason:
        details["reason"] = seam.reason
    journal.log("ASSEMBLY", "seam", details=details)


_CHART_KIND = "chart"
_FailureHandler = Callable[[str, Exception, str], list[SessionEvent]]


class AssemblyCoordinator:
    """When the view of an idno is built, and when it is dropped.

    Built once exports of both faces are written; dropped by anything that removes,
    renames or redoes a face, before that operation runs. A task overtaken by such
    an operation while it runs (`generation`) is discarded when it completes.
    Nothing here raises: a failure is journaled, logged and handed back as an event.
    """

    def __init__(
        self,
        *,
        campaign: Campaign,
        paths: CampaignPaths,
        fs: FileSystem,
        journal: Journal,
        inventory: Inventory,
        executor: ExportExecutor,
        runner: ExportRunner,
        export_queue: ExportQueue,
        exports_pending: Callable[[str], bool],
        on_failure: _FailureHandler,
    ) -> None:
        self._campaign = campaign
        self._paths = paths
        self._fs = fs
        self._journal = journal
        self._inventory = inventory
        self._executor = executor
        self._runner = runner
        self._queue = export_queue
        self._exports_pending = exports_pending
        self._on_failure = on_failure
        self.active = assembly_active(campaign)
        self._generation: dict[str, int] = {}
        self._in_flight: dict[str, list[int]] = {}
        self._events: list[SessionEvent] = []
        self._resume_pending = self.active

    @property
    def busy(self) -> bool:
        """True while a task has been submitted and its completion not yet collected."""
        return any(self._in_flight.values())

    def take_events(self) -> list[SessionEvent]:
        """Events produced outside a call that returns them (an operation that dropped a view)."""
        events, self._events = self._events, []
        return events

    # --- naming ----------------------------------------------------------------

    def _idno_of_face(self, name: str) -> str:
        """Idno of `name` when it is the obverse or the reverse of its idno, else ``""``."""
        row = self._inventory.row(name)
        if row is None or row.get(KIND_COLUMN, "") == _CHART_KIND:
            return ""
        idno = row.get(IDNO_COLUMN, "")
        if not idno:
            return ""
        folded = fold_name(name)
        return (
            idno if folded in {fold_name(face) for face in face_names(self._campaign, idno)} else ""
        )

    def _view_path(self, idno: str) -> Path:
        return assembly_path(self._paths, assembly_name(self._campaign, idno))

    # --- dropping ---------------------------------------------------------------

    def drop_of(self, name: str, reason: str) -> None:
        """Drops the view of `name`'s idno when `name` is one of its two faces."""
        if not self.active:
            return
        try:
            idno = self._idno_of_face(name)
            if idno:
                self.drop(idno, reason)
        except Exception as exc:
            self._events.extend(self._on_failure("assembly_drop", exc, name))

    def drop(self, idno: str, reason: str) -> None:
        """Removes the view of `idno` (journal `ASSEMBLY/removed`); a task running is overtaken."""
        if not self.active:
            return
        try:
            self._generation[idno] = self._generation.get(idno, 0) + 1
            self._remove_view(idno, reason)
        except Exception as exc:
            self._events.extend(self._on_failure("assembly_drop", exc, idno))

    def _remove_view(self, idno: str, reason: str) -> None:
        path = self._view_path(idno)
        if not self._fs.exists(path):
            return
        self._fs.remove(path)
        self._journal.log(
            "ASSEMBLY",
            "removed",
            details={"idno": idno, "reason": reason, "path": str(path)},
        )

    # --- building -----------------------------------------------------------------

    def on_exports_complete(self, name: str) -> None:
        """Called when every export of `name` is written: builds the view if both faces are."""
        if not self.active:
            return
        try:
            idno = self._idno_of_face(name)
            if idno:
                self._submit(idno, resumed=False)
        except Exception as exc:
            self._events.extend(self._on_failure("assembly_queue", exc, name))

    def resume(self) -> list[SessionEvent]:
        """Once per opening: a view missing for an idno whose two TIFF are there is rebuilt."""
        if not self._resume_pending:
            return []
        self._resume_pending = False
        events: list[SessionEvent] = []
        try:
            tiffs = {p.stem for p in self._fs.list_dir(self._paths.tiff_dir) if p.suffix == ".tif"}
            views = {p.stem for p in self._fs.list_dir(self._paths.assembly_dir)}
            idnos = dict.fromkeys(
                row.get(IDNO_COLUMN, "")
                for row in self._inventory.rows
                if row.get(KIND_COLUMN, "") != _CHART_KIND
            )
        except Exception as exc:
            return self._on_failure("assembly_resume", exc, "")
        for idno in idnos:
            if not idno:
                continue
            try:
                faces = face_names(self._campaign, idno)
                if assembly_name(self._campaign, idno) in views:
                    continue
                if faces[0] in tiffs and faces[1] in tiffs:
                    self._submit(idno, resumed=True)
            except Exception as exc:
                events.extend(self._on_failure("assembly_resume", exc, idno))
        return events

    def _face_ready(self, face: str) -> bool:
        if self._exports_pending(face) or any(t.name == face for t in self._queue.pending_tasks()):
            return False
        return self._fs.exists(self._paths.tiff_dir / f"{face}.tif")

    def _raw_of(self, face: str) -> Path | None:
        for entry in self._fs.list_dir(self._paths.raw_dir):
            if entry.stem == face and entry.suffix.lower() != ".xmp":
                return entry
        return None

    def _submit(self, idno: str, *, resumed: bool) -> None:
        faces = face_names(self._campaign, idno)
        if not all(self._face_ready(face) for face in faces):
            return
        generation = self._generation.get(idno, 0)
        if generation in self._in_flight.get(idno, []):
            return
        row = self._inventory.row(faces[0]) or {}
        task = AssemblyTask(
            name=assembly_name(self._campaign, idno),
            idno=idno,
            faces=faces,
            generation=generation,
            raw_path=self._raw_of(faces[0]),
            source_file=row.get(SOURCE_FILE_COLUMN, ""),
            resumed=resumed,
        )
        self._in_flight.setdefault(idno, []).append(generation)
        self._executor.submit(task, self._runner)

    # --- completion -----------------------------------------------------------------

    def finish(
        self, task: AssemblyTask, result: ExportResult | ExportFailure | None
    ) -> list[SessionEvent]:
        """Journals the outcome of a task and returns the warning to show, if any."""
        try:
            return self._finish(task, result)
        except Exception as exc:
            return self._on_failure("assembly_finish", exc, task.idno)

    def _finish(
        self, task: AssemblyTask, result: ExportResult | ExportFailure | None
    ) -> list[SessionEvent]:
        idno = task.idno
        running = self._in_flight.get(idno, [])
        if task.generation in running:
            running.remove(task.generation)
        if task.generation != self._generation.get(idno, 0):
            # A face was removed, renamed or redone while this ran: its output is stale
            # unless a newer task is already on its way to replace it.
            if not running:
                self._remove_view(idno, "stale")
            return []
        if isinstance(result, ExportFailure):
            self._journal.log(
                "ASSEMBLY",
                "failed",
                level="error",
                details={"idno": idno, "error": result.message},
                result="error",
            )
            return [WarningEvent(code="E-31", details={"idno": idno, "reason": result.message})]
        if not isinstance(result, AssemblyResult):
            return []
        if result.written:
            self._journal.log(
                "ASSEMBLY",
                "written",
                details={
                    "idno": idno,
                    "faces": list(task.faces),
                    "size_px": list(result.size_px),
                    "path": str(result.path),
                },
            )
            if result.metadata_missing:
                return [WarningEvent(code="A-03", details={"name": task.name, "kind": "assembly"})]
            return []
        details: dict[str, object] = {"idno": idno, "reason": result.reason}
        if result.face_sizes is not None:
            details["face_sizes"] = [list(size) for size in result.face_sizes]
        if result.reason == SKIP_SIZES and task.resumed:
            # Already journaled when the second face arrived: an opening only retries it.
            get_logger().info("assembly of %s still refused on opening: %s", idno, details)
        else:
            self._journal.log("ASSEMBLY", "skipped", details=details)
        self._remove_view(idno, result.reason)
        if result.reason == SKIP_SIZES and not task.resumed:
            return [WarningEvent(code="A-15", details={"idno": idno})]
        return []
