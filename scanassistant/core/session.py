"""Capture orchestrator: per-image state machine.

`CaptureSession` is the only module that knows the full lifecycle of an
image, from detection in the watched folder to completed exports: it ties
together `watcher.monitor`, `core.ingest`, `core.queue`,
`project.inventory`/`state`, `journal.journal`. No dependency on PySide6:
`pump()` and operator actions (`reject_current`, `validate_current`,
`resolve_conflict`, `pause`/`resume`) return lists of `SessionEvent`; the
GUI subscribes to these and renders them via `scanassistant.i18n.t()`.

Clock is injectable: `pump(now)` receives `now` from the caller, same as
`watcher.monitor.FolderMonitor.tick()`.
"""

from __future__ import annotations

import functools
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Concatenate, ParamSpec, TypeVar

from scanassistant.core.assembly import AssemblyCoordinator, AssemblyTask
from scanassistant.core.book_capture import BookCapture
from scanassistant.core.coin_centering import (
    ACTION_CENTERED,
    GROWTH_TOLERANCE,
    SHRINK_TOLERANCE,
    CenteringProposal,
    coin_square,
    holding_square,
    measured_side,
    propose_square,
    resized_square,
    side_holding,
    tightened_side,
    vertical_offsets,
)
from scanassistant.core.errors import (
    IllegalTransitionError,
    IntegrityCheckFailedError,
    NameConflictError,
)
from scanassistant.core.events import (
    ChartArmedChanged,
    CriticalError,
    CriticalResolved,
    FramingApplied,
    IdnoChanged,
    IdnoConfirmed,
    ImageDetected,
    ImageErrored,
    ImageIngested,
    ImageRejected,
    ImageRenamed,
    ImageStabilized,
    ImageStateChanged,
    NameConflictDetected,
    NameConflictResolved,
    RotationChanged,
    SeriesResetDone,
    SeriesResetExpired,
    SeriesResetRequested,
    SessionEvent,
    StabilizationTimedOut,
    WarningCleared,
)
from scanassistant.core.events import (
    Warning as WarningEvent,
)
from scanassistant.core.export_tracker import ExportTracker, Stale
from scanassistant.core.frame_marks import CORRECTED, FrameMarks, coin_of, marks_of
from scanassistant.core.fs import FileSystem
from scanassistant.core.ingest import (
    INGEST_TEMP_PREFIX,
    ImageFile,
    clear_temp_copy,
    find_conflicting_path,
    image_files,
    ingest_file,
)
from scanassistant.core.naming import (
    NameRules,
    NameValidationError,
    NamingContext,
    NamingError,
    chart_name,
    first_free_name,
    fold_name,
    idno_text_problem,
    name_base,
    normalize_idno,
    render,
    series_names,
)
from scanassistant.core.positive_review import reconstruct_content_framing_state
from scanassistant.core.queue import (
    EXPORT_TASK_KINDS,
    ContentFrameOutcome,
    ExportContext,
    ExportExecutor,
    ExportFailure,
    ExportQueue,
    ExportResult,
    ExportRunner,
    ExportTask,
    InlineExportExecutor,
    PooledExportExecutor,
)
from scanassistant.core.recovery import (
    entries_of_image,
    read_journal_entries,
    rebuild_export_context,
)
from scanassistant.core.square_frame import (
    clamp_square,
    initial_square,
    to_fractions,
)
from scanassistant.core.square_frame import from_fractions as square_from_fractions
from scanassistant.i18n import msg
from scanassistant.imaging.coin_detect import CoinDetection
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.metadata.xmp_sidecar import rename_in_raw_sidecar, render_raw_sidecar
from scanassistant.project.campaign import (
    IDNO_COLUMN,
    KIND_COLUMN,
    MODE_BOOK,
    MODE_MASTER,
    Campaign,
    backup_inventory,
)
from scanassistant.project.inventory import (
    MAX_NAME_LENGTH,
    STATUS_COLUMN,
    Inventory,
    validate_name,
)
from scanassistant.project.layout import CampaignPaths
from scanassistant.project.positive_overrides import (
    PositiveOverride,
    load_positive_overrides,
    set_positive_print_overrides,
    write_positive_override,
)
from scanassistant.project.state import (
    ContentFramingState,
    CurrentImageState,
    ErrorImage,
    ExportQueueEntry,
    FramingState,
    IgnoredFile,
    ProjectState,
    save_state,
)
from scanassistant.utils.persistence import SchemaTooNewError
from scanassistant.watcher.monitor import Detected, FolderMonitor, Stabilized, is_candidate_file
from scanassistant.watcher.monitor import StabilizationTimedOut as MonitorStabilizationTimedOut

_AUTOSURVEILLANCE_INTERVAL_S = 10.0  # folder accessibility + free disk space check interval
_SUSPENDED_CHECK_INTERVAL_S = 2.0
# Waits before a photo that could not be stored is tried again, by failures in a row;
# the last one repeats. Each try may copy tens of megabytes on the interface thread.
_INGEST_RETRY_WAITS_S = (0.0, 0.0, 0.0, 1.0, 2.0, 5.0)
# Suspensions for a folder out of reach: nothing is read from or written to it.
_FOLDER_CODES = ("E-02", "E-07")
_EXPORT_QUEUE_WARN_THRESHOLD = 20  # queue size that triggers "the processing queue is growing"
_PUMP_TIME_BUDGET_S = 0.08  # never block the UI thread for more than ~100 ms
SERIES_RESET_CONFIRM_TIMEOUT_S = 30.0  # a restart request not confirmed by then expires
_CHART_KIND = "chart"
_CODE_INTERNAL = "E-09"  # unexpected exception, processing goes on
_CODE_DISK = "E-32"  # a file or folder could not be read or written
_CODE_NEWER_BOOK = "E-33"
# Actions tried again by themselves: the banner of their disk trouble goes when they succeed.
_RETRIED_ACTIONS = ("ingest", "book_tick", "book_rename", "book_renumber", "book_renumber_read")


_P = ParamSpec("_P")
_R = TypeVar("_R")


def _exports_held(
    method: Callable[Concatenate[CaptureSession, _P], _R],
) -> Callable[Concatenate[CaptureSession, _P], _R]:
    """No export completion is handled by another thread while the method runs."""

    @functools.wraps(method)
    def wrapper(self: CaptureSession, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        with self._exports_lock:
            return method(self, *args, **kwargs)

    return wrapper


def _idno_guarded(
    action: str,
) -> Callable[[Callable[..., list[SessionEvent]]], Callable[..., list[SessionEvent]]]:
    """Operator actions of the idno naming return a banner event instead of raising.

    They run in Qt slots, where PySide6 would swallow the exception silently.
    """

    def decorate(method: Callable[..., list[SessionEvent]]) -> Callable[..., list[SessionEvent]]:
        @functools.wraps(method)
        def wrapper(self: CaptureSession, *args: object, **kwargs: object) -> list[SessionEvent]:
            self._require_idno_source()
            try:
                return method(self, *args, **kwargs)
            except Exception as exc:
                return self._internal_failure(action, exc)

        return wrapper

    return decorate


@dataclass
class _PendingConflict:
    path: Path
    name: str
    existing_path: Path


@dataclass(frozen=True)
class IdnoAssignment:
    """Naming of one ingestion by idno: the frozen idno and whether it is a chart photo."""

    idno: str
    chart: bool = False


@dataclass(frozen=True)
class IdnoStatus:
    """What the capture screen shows about idno naming (`CaptureSession.idno_status`)."""

    idno: str
    next_name: str | None  # name the next file would get; None when it cannot be built
    problem: str | None  # why `next_name` is None
    existing: tuple[str, ...]  # names of the series already there (chart excluded)
    chart_armed: bool
    waiting_files: tuple[str, ...]  # watched-folder files not ingested yet, in FIFO order
    files_without_idno: int


@dataclass(frozen=True)
class _SeriesResetRequest:
    idno: str
    expires_at: float


@dataclass(frozen=True)
class SessionHistoryEntry:
    """Snapshot of a finalized image, for the correction side panel.

    In-memory only (not persisted to `state.json`): lost if the app itself
    closes, but — carried across capture-mode stop/start by
    `CaptureScreen._session_history_by_root` — not just because the
    operator went back to the project screen and re-entered capture. Scoped
    to "the operator has this campaign open right now", not the campaign's
    entire history (that's the journal's job) nor a single capture-mode run.
    """

    name: str
    source_file: str
    extension: str
    rotation_deg: int
    framing: FramingState


# Journal actions that set the side of a number's frames: not `reused`, which only
# carries the previous one over.
_SIDE_SETTING_ACTIONS = frozenset(
    {"centered", "recentered", "resized", "manual", "recomputed", CORRECTED}
)


@dataclass(frozen=True)
class _FaceFrame:
    """An earlier face of a number: its frame on record and the coin journaled for it."""

    name: str
    context: ExportContext
    marks: FrameMarks
    coin: CoinDetection | None
    square: tuple[int, int, int] | None = None  # the frame it is to get


class CaptureSession:
    """State machine driving capture for an open campaign."""

    def __init__(
        self,
        *,
        paths: CampaignPaths,
        campaign: Campaign,
        inventory: Inventory,
        state: ProjectState,
        journal: Journal,
        fs: FileSystem,
        monitor: FolderMonitor,
        export_runner: ExportRunner,
        export_executor: ExportExecutor | None = None,
        positive_finalize_runner: ExportRunner | None = None,
        positive_finalize_executor: ExportExecutor | None = None,
        now_wall: type[datetime] = datetime,
        disk_warn_gb: float = 10.0,
        disk_critical_gb: float = 2.0,
        max_name_length: int = MAX_NAME_LENGTH,
        export_queue_warn_threshold: int = _EXPORT_QUEUE_WARN_THRESHOLD,
        session_history: list[SessionHistoryEntry] | None = None,
    ) -> None:
        self.paths = paths
        self.campaign = campaign
        self.inventory = inventory
        self.state = state
        self.journal = journal
        self.fs = fs
        self.monitor = monitor
        self.export_runner = export_runner
        # Inline (synchronous) by default: the CLI and every test rely on
        # this determinism. Only the live GUI wires in a `ThreadedExportExecutor`
        # (`gui.main_window`), so a slow export never freezes the Qt thread.
        self.export_executor = export_executor or InlineExportExecutor()
        # Dedicated pool for jpeg_positive: measured at ~16.7s for a real
        # image (RAW decode + density-domain render) — routing it through
        # `self.export_executor` (the same single worker as tiff/jpeg_master)
        # would make the master export queue fall behind capture, the one
        # thing it must never do. `None` (the default: CLI, tests) keeps
        # jpeg_positive on the regular path, unchanged from before this
        # existed.
        self._positive_finalize_runner = positive_finalize_runner
        self._positive_finalize_executor = positive_finalize_executor
        self._now_wall = now_wall
        self._disk_warn_gb = disk_warn_gb
        self._disk_critical_gb = disk_critical_gb
        self._max_name_length = max_name_length
        self._export_queue_warn_threshold = export_queue_warn_threshold

        self.export_queue = ExportQueue.from_state_entries(state.export_queue)
        # Tasks of this session's own queue when it was last put into the state.
        self._recorded_tasks = {
            (entry.name, kind) for entry in state.export_queue for kind in entry.tasks
        }
        if isinstance(self._positive_finalize_executor, PooledExportExecutor):
            # Only once a real multi-worker pool is actually consuming
            # `jpeg_positive` tasks concurrently (`ExportQueue.
            # checkout_next`'s own docstring) — never unconditionally, or
            # every test/CLI configuration routing `jpeg_positive` through
            # a single executor would pay for a protection it has nothing
            # to protect against.
            self.export_queue.serialized_kinds = frozenset({"jpeg_positive"})
        # Carried over from a previous `CaptureSession` for this same
        # campaign (`gui.screens.capture.CaptureScreen` keeps it across a
        # stop/start capture-mode cycle, keyed by campaign root) — the
        # correction side panel is meant to span the whole time the
        # operator has this campaign open, not just one capture-mode run.
        self._session_history: list[SessionHistoryEntry] = list(session_history or [])
        self._pending_ingest: deque[Path] = deque()
        self._conflict: _PendingConflict | None = None
        self._export_tracker = ExportTracker()
        # Set by an interface that detects frames: an image validated before its frame
        # keeps its exports back (`state.held_exports`) until the frame is given.
        self.awaits_frames = False
        self._expected_frames: set[str] = set()  # a detection is running for them
        self._frameless: set[str] = set()  # none will come: exported as they are
        # The positives screen asks for exports and collects them from its own threads.
        self._exports_lock = threading.RLock()
        self._exhaustion_signaled = False
        self.paused = state.mode == "pause"
        # Set by `reopen_for_correction` when *it* is the one pausing capture
        # (i.e. the operator wasn't already paused) — lets `validate_current`/
        # `reject_current` lift that pause automatically once the reopened
        # slot is closed again, instead of leaving capture paused forever.
        # Not persisted: on a crash mid-correction, capture simply stays
        # paused after recovery (same as today), rather than resuming into a
        # state the operator never confirmed.
        self._correction_auto_paused = False
        self._suspended_code: str | None = None
        # A write that failed is tried again at each pump, from what is in memory.
        self._state_unsaved = False
        self._inventory_unsaved = False
        self._disk_warned = False
        self._queue_growth_warned = False
        self._last_autosurveillance_check: float | None = None
        self._csv_write_suspended = False
        self._suspended_mtime: float | None = None  # reference when E-13 was raised
        # The reference is the file as the list was read, kept by the list itself: what
        # changed since then must not be taken for the state to overwrite.
        if inventory.file_mtime is None:
            inventory.file_mtime = self._safe_mtime(paths.inventory_csv)
        # Naming by idno (`naming.source == "idno"`); every attribute below is
        # unused for a CSV campaign, whose naming path is left untouched.
        self._by_idno = campaign.naming.source == "idno"
        # `book` mode: names fixed at the trigger, one view at a time; None otherwise.
        self.book = BookCapture(self) if campaign.mode == MODE_BOOK else None
        # Set by the interface: whether new photos start turned (`master`).
        self.turn_new_photos_180: Callable[[], bool] = lambda: False
        # `master`: side in pixels of the square frame of each inventory number, shared by
        # its faces; read from the journal on first use (see `_idno_side`).
        self._idno_sides: dict[str, int] | None = None
        self._waiting_notified: set[str] = set()  # files already flagged E-27 or E-28
        self._reset_request: _SeriesResetRequest | None = None
        self._pump_failures_notified: set[str] = set()
        self._disk_failures: set[str] = set()  # actions a disk trouble holds up
        self._kept_copies: list[str] = []  # unfinished copies kept, still to be told
        self._ingesting = False
        self._ingest_failures = 0  # in a row
        self._ingest_retry_at = 0.0
        # Obverse + reverse view (`master` mode, enabled): no-op otherwise.
        self._assembly = AssemblyCoordinator(
            campaign=campaign,
            paths=paths,
            fs=fs,
            journal=journal,
            inventory=inventory,
            executor=self.export_executor,
            runner=export_runner,
            export_queue=self.export_queue,
            exports_pending=self._export_tracker.is_pending,
            on_failure=lambda action, exc, key: self._internal_failure(action, exc, key=key),
        )
        self._reconcile_export_queue_context()

    def _reconcile_export_queue_context(self) -> None:
        """`self.export_queue`, just loaded from `state.json`, holds tasks
        without an `ExportContext` — `ExportQueueEntry` only ever persists
        `(name, kinds)`, never the geometry. Left as-is, such a task can't
        regenerate anything when it runs (`ExportRunner.run` now returns an
        explicit failure for it rather than a silent no-op).

        Rebuilds each pending entry's context from the journal before
        anything is submitted to a worker — the same reconstruction
        `core.crash_recovery._rebuild_pending_export_queue` already does
        after an unclean shutdown, but run unconditionally on every
        construction: a queue can just as well be non-empty after an
        ordinary stop/reopen, since exports drain on a background thread
        and nothing currently guarantees the queue is flushed before the
        campaign closes.
        """
        entries = self.export_queue.to_state_entries()
        if not entries:
            return
        journal_entries = read_journal_entries(self.paths, self.fs)
        for entry in entries:
            self.export_queue.cancel(entry.name)
        for entry in entries:
            try:
                context = rebuild_export_context(
                    entry.name,
                    self.paths,
                    self.fs,
                    self.campaign.capture.extensions,
                    entries=journal_entries,
                    whole_if_unframed=True,
                )
            except Exception:  # one image never keeps the capture from starting
                get_logger().exception("rebuilding the queued export of %s failed", entry.name)
                context = None
            if context is None:
                # RAW gone or never framed: nothing to rebuild, the task is
                # dropped - journaled so the missing export is traceable.
                self.journal.log(
                    "METADATA",
                    "missing",
                    image=entry.name,
                    level="warn",
                    details={
                        "reason": "no_export_context",
                        "kinds": list(entry.tasks),
                        "stage": "queue_reload",
                    },
                    result="error",
                )
                continue
            self.enqueue_export_context(entry.name, entry.tasks, context)
        self._record_export_queue()

    # --- main loop -------------------------------------------------------

    def pump(
        self, now: float, *, before_finalize_current: Callable[[], None] | None = None
    ) -> list[SessionEvent]:
        """Advance monitoring and processing by one tick; returns the resulting events.

        `before_finalize_current`, if given, runs immediately before this
        tick implicitly finalizes whatever image is still `current` (a new
        stabilized file bumping it) — never on ticks where that doesn't
        happen. The GUI uses this to flush a debounced rotation/crop edit
        exactly when it's about to matter, not on every tick regardless
        (which would defeat the debounce it's there to provide): the edit
        lives only in the GUI's own state until committed, so skipping the
        flush here would export the stale, pre-edit value.
        """
        events: list[SessionEvent] = []
        deadline = self._new_deadline()
        events.extend(self._check_autosurveillance(now, before_finalize_current))
        monitor_events = self.monitor.tick(now)
        if self.book is not None:
            # With a folder out of reach no pending photo may be given up: its file
            # has had no way to arrive.
            unreachable = self._suspended_code in _FOLDER_CODES
            events.extend(self.book.events() if unreachable else self.book.tick(now))
            monitor_events = self.book.ordered(monitor_events)
        for monitor_event in monitor_events:
            events.extend(self._handle_monitor_event(monitor_event))
        events.extend(
            self._drain_pending_ingest(deadline, before_finalize_current=before_finalize_current)
        )
        if self._suspended_code is None:
            events.extend(self._assembly.resume())
        if self._suspended_code is None and (len(self.export_queue) or self._assembly.busy):
            events.extend(self._drain_exports(deadline))
        events.extend(self._check_queue_growth())
        events.extend(self._write_what_is_waiting())
        return events

    def _write_what_is_waiting(self) -> list[SessionEvent]:
        """Tries again the writes that failed, once the folders answer."""
        if self._suspended_code in _FOLDER_CODES:
            return []
        events: list[SessionEvent] = []
        if self._inventory_unsaved:
            events = self._save_inventory()
        if self._state_unsaved:
            self._persist_state()
        if self.journal.pending:
            self.journal.flush()
        if self.book is not None:
            self.book.write_waiting()
        return events

    @property
    def unwritable_folder(self) -> str | None:
        """Folder to tell the operator about, on top of the critical banner."""
        if self._suspended_code in _FOLDER_CODES:
            return None  # the critical banner already says it
        return self.unsaved_folder

    @property
    def unsaved_folder(self) -> str | None:
        """Folder whose files could not be written and are kept in memory, if any."""
        book_unsaved = self.book is not None and self.book.unsaved
        if self._inventory_unsaved or self._state_unsaved or book_unsaved:
            return str(self.paths.root)
        return str(self.paths.logs_dir) if self.journal.pending else None

    def _new_deadline(self) -> float:
        """Real-clock deadline bounding a `pump()` call.

        Distinct from the injectable `now` passed to `pump()`: this uses a
        real `time.monotonic()` timer, since it's the actual Qt thread that
        must never freeze, regardless of the clock used in tests.
        """
        return time.monotonic() + _PUMP_TIME_BUDGET_S

    def _check_queue_growth(self) -> list[SessionEvent]:
        """Warns once the export queue backs up beyond the threshold."""
        size = len(self.export_queue)
        if size > self._export_queue_warn_threshold:
            if self._queue_growth_warned:
                return []
            self._queue_growth_warned = True
            self.journal.log(
                "SYSTEM", "error", level="warn", details={"code": "E-15", "queue_size": size}
            )
            return [WarningEvent(code="E-15", details={"queue_size": size})]
        self._queue_growth_warned = False
        return []

    def _handle_monitor_event(
        self, event: Detected | Stabilized | MonitorStabilizationTimedOut
    ) -> list[SessionEvent]:
        # A folder that comes back is read again from scratch: the source of a copy
        # already stored must not be stored a second time.
        if self._is_stored_copy(event.path):
            return []
        if isinstance(event, Detected):
            self.journal.log("CAPTURE", "detected", details={"size": event.size})
            detected: list[SessionEvent] = [ImageDetected(path=event.path, size=event.size)]
            if self._by_idno:
                detected.extend(self._freeze_detected(event.path))
            return detected

        if isinstance(event, Stabilized):
            self.journal.log("CAPTURE", "stabilized", details={"duration_s": event.duration_s})
            events: list[SessionEvent] = [
                ImageStabilized(path=event.path, duration_s=event.duration_s)
            ]
            if (
                event.path in self._pending_ingest
                or str(event.path) in self.state.pause_queue
                or (self._conflict is not None and event.path == self._conflict.path)
            ):
                return events  # already waiting: seen again after its folder had gone missing
            if self.paused or self._suspended_code is not None:
                # Detections keep queuing up during a pause/suspension, using
                # the same pause_queue either way; ingestion resumes identically.
                self.state.pause_queue.append(str(event.path))
                self.journal.log("CAPTURE", "pause_queued", details={"path": str(event.path)})
            else:
                self._pending_ingest.append(event.path)
            return events

        # MonitorStabilizationTimedOut: stabilization timed out.
        self.journal.log(
            "CAPTURE",
            "timeout",
            level="warn",
            details={"path": str(event.path)},
            result="error",
        )
        return [
            StabilizationTimedOut(path=event.path),
            WarningEvent(code="E-03", details={"path": str(event.path)}),
        ]

    def _is_stored_copy(self, path: Path) -> bool:
        """A source left behind after its verified copy into `RAW/`."""
        leftovers = {
            (f.name, f.size, f.mtime) for f in self.state.ignored_files if f.reason == "leftover"
        }
        if not leftovers:
            return False
        try:
            stat = self.fs.stat(path)
        except OSError:
            return False
        return (path.name, stat.size, stat.mtime) in leftovers

    # --- ingestion ---------------------------------------------------------

    def _drain_pending_ingest(
        self,
        deadline: float | None = None,
        *,
        before_finalize_current: Callable[[], None] | None = None,
    ) -> list[SessionEvent]:
        events: list[SessionEvent] = self._finish_interrupted_ingest(before_finalize_current)
        processed = 0
        while (
            self._pending_ingest
            and self._conflict is None
            and not self.paused
            and self._suspended_code is None
            and time.monotonic() >= self._ingest_retry_at
        ):
            if deadline is not None and processed and time.monotonic() >= deadline:
                break  # remaining items wait for the next pump() call rather than blocking here.

            if self._by_idno:
                step_events, blocked = self._idno_ingest_step(deadline, before_finalize_current)
                events.extend(step_events)
                if blocked:
                    break
                self._ingest_failures = 0
                processed += 1
                continue

            if self.inventory.is_exhausted():
                if not self._exhaustion_signaled:
                    self.journal.log(
                        "SYSTEM", "error", level="error", details={"code": "E-12"}, result="error"
                    )
                    self._exhaustion_signaled = True
                events.append(CriticalError(code="E-12"))
                break

            source_path = self._pending_ingest[0]
            name = self.inventory.current_name()
            assert name is not None  # guaranteed by is_exhausted() above

            try:
                conflict_path = self._find_conflicting_path(name)
            except OSError as exc:
                events.extend(self._ingest_failed(source_path, exc))
                break
            if conflict_path is not None:
                self._pending_ingest.popleft()
                self._conflict = _PendingConflict(
                    path=source_path, name=name, existing_path=conflict_path
                )
                self.journal.log(
                    "NAMING",
                    "conflict_detected",
                    image=name,
                    level="warn",
                    details={"existing_path": str(conflict_path)},
                )
                events.append(NameConflictDetected(name=name, existing_path=str(conflict_path)))
                break

            try:
                events.extend(
                    self._ingest_one(
                        source_path,
                        name,
                        csv_row=name,
                        deadline=deadline,
                        before_finalize_current=before_finalize_current,
                    )
                )
            except OSError as exc:
                events.extend(self._ingest_failed(source_path, exc))
                break
            self._pending_ingest.popleft()
            events.extend(self._disk_failure_over("ingest"))
            self._ingest_failures = 0
            processed += 1

        events.extend(self._tell_kept_copies())
        return events

    def _ingest_failed(self, source_path: Path, exc: OSError) -> list[SessionEvent]:
        """A file that could not be stored stays at the head of the queue while it exists."""
        problem = self._storage_problem()
        if problem is not None:
            return self._enter_critical(problem[0], details=problem[1])
        file = source_path.name
        self._delay_next_try()
        failure = self._internal_failure("ingest", exc, key=file, file=file)
        if not self.fs.exists(source_path):  # moved before the failure: nothing left to retry
            self._pending_ingest.popleft()
            failure += self.sweep_unfinished_copies()
        return failure

    def _delay_next_try(self) -> None:
        """A passing trouble is tried again at once; a lasting one, less and less often."""
        waits = _INGEST_RETRY_WAITS_S
        self._ingest_failures += 1
        wait = waits[min(self._ingest_failures, len(waits)) - 1]
        self._ingest_retry_at = time.monotonic() + wait

    # --- what a failure or a power cut left half done --------------------------

    def sweep_unfinished_copies(self) -> list[SessionEvent]:
        """Clears the unfinished copies left in `RAW/`, and tells those kept aside."""
        self.clear_unfinished_copies()
        return self._tell_kept_copies()

    def clear_unfinished_copies(self) -> None:
        """A copy goes while its original is still there; else it is kept under another
        name, to be told by the next `sweep_unfinished_copies`."""
        try:
            if not (self.fs.exists(self.paths.raw_dir) and self.fs.exists(self.monitor.folder)):
                return  # out of reach: nothing can be concluded
            temps = [
                p
                for p in self.fs.list_dir(self.paths.raw_dir)
                if p.name.startswith(INGEST_TEMP_PREFIX)
            ]
            originals = self.fs.list_dir(self.monitor.folder) if temps else []
            for temp in temps:
                suffix = temp.suffix.lower()
                kept = clear_temp_copy(
                    temp, [p for p in originals if p.suffix.lower() == suffix], self.fs
                )
                if kept is not None:
                    self._keep_copy(kept)
        except OSError:
            get_logger().warning("unfinished copies not cleared", exc_info=True)

    def _keep_copy(self, kept: Path) -> None:
        self._kept_copies.append(kept.name)
        get_logger().warning("unfinished copy without its original kept as %s", kept)
        try:
            self.journal.log(
                "FILE",
                "unfinished_copy_kept",
                level="warn",
                details={"path": str(kept)},
            )
        except OSError:
            get_logger().warning("kept copy not journaled", exc_info=True)

    def _tell_kept_copies(self) -> list[SessionEvent]:
        names, self._kept_copies = self._kept_copies, []
        return [WarningEvent(code="E-34", details={"name": name}) for name in names]

    def finish_interrupted_ingest(self) -> None:
        """Public form used by `core.crash_recovery`, before the image in review is
        finalized."""
        self._finish_interrupted_ingest()

    def _finish_interrupted_ingest(
        self, before_finalize_current: Callable[[], None] | None = None
    ) -> list[SessionEvent]:
        """Records the file a power cut or a failure left in `RAW/` without its record.

        Only when certain: the intent written before the move names it and its size,
        and no different original still waits. Otherwise the usual name conflict asks.
        """
        intent = self.state.ingest_intent
        if intent is None or self._ingesting or self._suspended_code is not None:
            return []
        try:
            return self._record_intent(intent, before_finalize_current)
        except Exception as exc:  # the capture starts all the same
            if not isinstance(exc, OSError):  # it would fail the same way every time
                self.state.ingest_intent = None
            return self._internal_failure("ingest", exc, key=intent["file"], file=intent["file"])

    def _record_intent(
        self, intent: dict[str, Any], before_finalize_current: Callable[[], None] | None
    ) -> list[SessionEvent]:
        name, file = intent["name"], intent["file"]
        source = self.monitor.folder / file
        target = self.paths.raw_dir / f"{name}{Path(file).suffix}"
        if not self.fs.exists(self.paths.raw_dir):
            return []
        moved = self.fs.exists(target) and self.fs.stat(target).size == intent["size"]
        left = moved and self.fs.exists(source)
        if left and self.fs.sha256(source) != self.fs.sha256(target):
            moved = False
        row = self.inventory.row(name)
        csv_row = name if intent.get("csv") else None
        if not moved or (csv_row is not None and row is None):
            self.state.ingest_intent = None
            self._persist_state()
            return []
        if left:
            stat = self.fs.stat(source)
            self.state.ignored_files.append(IgnoredFile(file, stat.size, stat.mtime, "leftover"))
        if source in self._pending_ingest:
            self._pending_ingest.remove(source)
        idno = intent.get("idno")
        assignment = None
        if isinstance(idno, str) and idno:
            assignment = IdnoAssignment(idno, bool(intent.get("chart")))
        get_logger().warning("recording %s, moved to RAW/ before an interruption", name)
        return self._record_ingest(
            source,
            name,
            csv_row=csv_row,
            assignment=assignment,
            size=intent["size"],
            mtime=intent.get("mtime"),
            via="recovered",
            sha256=None,
            before_finalize_current=before_finalize_current,
        )

    def _ingest_one(
        self,
        source_path: Path,
        name: str,
        *,
        csv_row: str | None,
        deadline: float | None = None,
        before_finalize_current: Callable[[], None] | None = None,
        assignment: IdnoAssignment | None = None,
    ) -> list[SessionEvent]:
        """Moves `source_path` into `RAW/<name>` and installs it as the current image.

        `assignment`: naming by idno, which adds the image's own inventory row
        (`csv_row` stays `None`).

        `csv_row`: inventory row to advance (name + cursor + status). `None`
        for an off-list name ingested without touching any CSV row (name
        conflict resolution, option 1: the original row stays `todo`) — as
        opposed to a free-form name, which adds a new row.
        """
        events: list[SessionEvent] = []
        source_stat = self.fs.stat(source_path)
        if self.book is None:  # a book keeps what is asked of each file itself
            self.state.ingest_intent = {
                "name": name,
                "file": source_path.name,
                "size": source_stat.size,
                "mtime": source_stat.mtime,
                "csv": csv_row is not None,
                "idno": assignment.idno if assignment else "",
                "chart": bool(assignment and assignment.chart),
            }
            self._persist_state()

        self._ingesting = True
        try:
            result = ingest_file(
                source_path,
                name=name,
                paths=self.paths,
                fs=self.fs,
                verify_checksum=self.campaign.capture.verify_checksum,
                on_kept=self._keep_copy,
            )
        except IntegrityCheckFailedError:
            self.state.ingest_intent = None
            self._persist_state()
            self.journal.log(
                "FILE",
                "checksum_mismatch",
                image=name,
                level="error",
                details={"source_file": source_path.name},
                result="error",
            )
            events.append(WarningEvent(code="E-04", details={"name": name}))
            self.state.file_marks.pop(source_path.name, None)
            return events
        finally:
            self._ingesting = False

        events.extend(
            self._record_ingest(
                source_path,
                name,
                csv_row=csv_row,
                assignment=assignment,
                size=source_stat.size,
                mtime=source_stat.mtime,
                via=result.via,
                sha256=result.sha256,
                before_finalize_current=before_finalize_current,
            )
        )
        if not result.source_removed:
            self.state.ignored_files.append(
                IgnoredFile(
                    name=source_path.name,
                    size=source_stat.size,
                    mtime=source_stat.mtime,
                    reason="leftover",
                )
            )
            self.journal.log(
                "CAPTURE",
                "ignored",
                level="warn",
                details={"reason": "leftover", "path": str(source_path)},
            )
            events.append(WarningEvent(code="E-08", details={"name": source_path.name}))
            self._persist_state()
        return events

    def _record_ingest(
        self,
        source_path: Path,
        name: str,
        *,
        csv_row: str | None,
        assignment: IdnoAssignment | None,
        size: int,
        mtime: float | None,
        via: str,
        sha256: str | None,
        before_finalize_current: Callable[[], None] | None,
    ) -> list[SessionEvent]:
        """Records a file now in `RAW/<name>` and installs it as the current image."""
        events: list[SessionEvent] = []
        extension = source_path.suffix
        self._ingesting = True
        try:
            events.extend(self._finalize_previous(before_finalize_current))
        finally:
            self._ingesting = False
        self._expected_frames.discard(name)
        self._frameless.discard(name)

        if assignment is not None:
            if self.inventory.row(name) is None:
                self.inventory.add_row(
                    name,
                    source_path.name,
                    {
                        IDNO_COLUMN: assignment.idno,
                        KIND_COLUMN: _CHART_KIND if assignment.chart else "",
                    },
                    max_name_length=self._max_name_length,
                )
            self.state.file_marks.pop(source_path.name, None)
        if csv_row is not None:
            self.inventory.set_source_file(csv_row, source_path.name)
        self.journal.log(
            "FILE",
            "ingested",
            image=name,
            details={
                "from": source_path.name,
                "size": size,
                "mtime": mtime,
                "via": via,
                **({"sha256": sha256} if sha256 else {}),
            },
        )
        assigned: dict[str, object] = {"source_file": source_path.name}
        if assignment is not None:
            assigned["idno"] = assignment.idno
            if assignment.chart:
                assigned["kind"] = _CHART_KIND
            assigned["via"] = "idno"
        self.journal.log("NAMING", "assigned", image=name, details=assigned)
        events.append(ImageIngested(name=name, source_file=source_path.name, via=via))

        if self.campaign.options.raw_xmp_sidecar:
            self._write_raw_sidecar(name, source_path, assignment)

        if csv_row is not None:
            before_cursor = self.inventory.cursor
            # A recovered file only moves the cursor that still waits on its name.
            waiting = not self.inventory.is_exhausted() and self.inventory.current_name() == name
            if via != "recovered" or waiting:
                self.inventory.advance_to_next_todo()
            self.state.csv_cursor = self.inventory.cursor
            self.journal.log(
                "CSV",
                "cursor",
                details={
                    "before": before_cursor,
                    "after": self.inventory.cursor,
                    "cause": "ingested",
                },
            )

        self.state.current_image = CurrentImageState(
            assigned_name=name,
            source_file=source_path.name,
            extension=extension,
            state="IN_REVIEW",
            # Campaign default is only a starting point; V then cycles the
            # image's own rotation freely (0/90/180/270), independently.
            rotation_deg=90 if self.campaign.framing.default_orientation == "vertical" else 0,
        )
        self._turn_new_photo(name)
        events.append(ImageStateChanged(name=name, previous="INGESTED", new="IN_REVIEW"))

        # Persisted *before* exports are queued/processed (which can take
        # several seconds): if the process is killed during export,
        # state.json/inventory.csv must already reflect that the RAW is
        # ingested and the image is IN_REVIEW — otherwise crash recovery
        # (`crash_recovery._finalize_in_review_image`) can't find the image,
        # and the next capture retries the same name (a blocking false conflict).
        if csv_row is not None or assignment is not None:
            events.extend(self._save_inventory())
        self.state.ingest_intent = None
        self._persist_state()

        # No export queued here: the archival tiff/jpeg_master/jpeg_positive
        # only need to reflect the *final* framing/rotation the operator
        # settles on, never an intermediate one — queuing now (the default,
        # un-detected frame) only to immediately re-queue again once auto-
        # detection or a manual edit lands would waste a full render that's
        # thrown away before it's ever looked at. `validate_current()` is
        # the single point that actually queues, once, right before the
        # image is left for good.
        return events

    def _finalize_previous(self, before: Callable[[], None] | None) -> list[SessionEvent]:
        """Validates the image the new RAW takes over from.

        Its failure must not stop the new RAW, already moved into `RAW/`, from
        being recorded: the previous image is flagged in error instead, so that
        its exports can be asked for again.
        """
        previous = self.state.current_image
        name = previous.assigned_name if previous is not None else ""
        events: list[SessionEvent] = []
        failure: Exception | None = None
        try:
            if before is not None:
                before()
        except Exception as exc:  # noqa: BLE001 - the image is validated all the same
            failure = exc
            events.extend(self._internal_failure("finalize_previous", exc, name=name))
        try:
            events.extend(self._finalize_current_as_validated())
        except Exception as exc:  # noqa: BLE001 - whatever it is, the new RAW comes first
            failure = exc
            events.extend(self._internal_failure("finalize_previous", exc, name=name))
        if failure is not None and name:
            message = f"{type(failure).__name__}: {failure}"
            self._forget_error(name)
            self.state.error_images.append(
                ErrorImage(name=name, code=_CODE_INTERNAL, message=message)
            )
            events.append(ImageErrored(name=name, code=_CODE_INTERNAL, message=message))
        return events

    def _forget_error(self, name: str) -> None:
        self.state.error_images = [e for e in self.state.error_images if e.name != name]

    def _write_raw_sidecar(
        self, name: str, source_path: Path, assignment: IdnoAssignment | None = None
    ) -> None:
        """Writes the `RAW/<name>.xmp` sidecar: always follows the RAW file, never modifies it."""
        sidecar_path = self.paths.raw_dir / f"{name}.xmp"
        content = render_raw_sidecar(
            identifier=name,
            source=source_path.name,
            creator=self.campaign.operator,
            idno=assignment.idno if assignment else "",
            chart=bool(assignment and assignment.chart),
        )
        try:
            self.fs.write_text(sidecar_path, content)
        except OSError as exc:
            self.journal.log(
                "METADATA",
                "missing",
                image=name,
                level="warn",
                details={"reason": str(exc), "file": str(sidecar_path)},
                result="error",
            )

    # --- exports -------------------------------------------------------------

    def _enqueue_exports(self, name: str) -> None:
        kinds = [kind for kind in EXPORT_TASK_KINDS if self._export_enabled(kind)]
        if not kinds:
            # Nothing to wait for: the image is immediately "export-ready"
            # (otherwise `validate_current` would wait forever for a drain
            # that will never happen).
            self._export_tracker.mark_ready(name)
            return
        self._queue_exports(name, kinds, self._build_export_context(name))

    def _queue_exports(self, name: str, kinds: list[str], context: ExportContext | None) -> None:
        """Queues export tasks for `name`, adding them to what is expected of it.

        Tasks of the same kinds still in flight (rotation/reframe/retry before
        the first export finished) are marked superseded first, so that their
        completions are not credited to this request.
        """
        if "tiff" in kinds:
            self._assembly.drop_of(name, "re-exported")
        with self._exports_lock:
            running = self.export_queue.in_flight_tasks(name)
            self._export_tracker.request(name, kinds, running=running)
            self.export_queue.enqueue(name, kinds, context)

    def _build_export_context(self, name: str) -> ExportContext:
        """Snapshot of the current image for export — see `ExportTask`."""
        current = self.state.current_image
        assert current is not None and current.assigned_name == name
        return self._export_context(current)

    def _export_context(self, current: CurrentImageState) -> ExportContext:
        name = current.assigned_name
        framing = current.framing
        idno, chart = self._idno_of(name)
        return ExportContext(
            raw_path=self.paths.raw_dir / f"{name}{current.extension}",
            extension=current.extension,
            source_file=current.source_file,
            rotation_deg=current.rotation_deg,
            x=framing.x,
            y=framing.y,
            width=framing.width,
            height=framing.height,
            angle_deg=framing.angle_deg,
            idno=idno,
            chart=chart,
        )

    def _idno_of(self, name: str) -> tuple[str, bool]:
        """Idno and chart flag of an image named by idno (`("", False)` otherwise)."""
        if not self._by_idno:
            return "", False
        row = self.inventory.row(name) or {}
        return row.get(IDNO_COLUMN, ""), row.get(KIND_COLUMN, "") == _CHART_KIND

    def _export_enabled(self, kind: str) -> bool:
        exports = self.campaign.exports
        return {
            "tiff": exports.tiff.enabled,
            "jpeg_master": exports.jpeg_master.enabled,
            "jpeg_positive": exports.jpeg_positive.enabled,
        }[kind]

    def _executor_and_runner_for(self, kind: str) -> tuple[ExportExecutor, ExportRunner]:
        """Routes `jpeg_positive` to the dedicated finalize pool when one was
        configured — every other kind stays on the regular single-worker
        path."""
        if (
            kind == "jpeg_positive"
            and self._positive_finalize_executor is not None
            and self._positive_finalize_runner is not None
        ):
            return self._positive_finalize_executor, self._positive_finalize_runner
        return self.export_executor, self.export_runner

    def _drain_exports(
        self, deadline: float | None = None, *, wait: bool = True
    ) -> list[SessionEvent]:
        """Hands pending export tasks to `self.export_executor` and processes
        whatever it has completed so far (real `ExportRunner` or
        `FakeExportRunner`, inline or on a background thread).

        Bounded by `deadline` (submission only — never the work itself):
        whatever's left in the backlog is submitted on the next call.
        `state.export_queue` keeps an exact record of both the backlog and
        anything still in flight, so a crash never drops a task that is
        merely still running (`ExportQueue.to_state_entries()`).

        Also called from the threads of the positives screen: the whole of a
        completion is handled under the lock, and the executors are waited
        for outside it.
        """
        with self._exports_lock:
            events: list[SessionEvent] = self._assembly.take_events()
            if self._suspended_code is not None:
                # Critical suspension: the queue stays as-is, resumed on the next
                # non-suspended `pump()` (or explicitly via `resume_from_critical`).
                self._record_export_queue()
                return events

            submitted_any = False
            while self.export_queue.has_backlog():
                if deadline is not None and submitted_any and time.monotonic() >= deadline:
                    break
                task = self.export_queue.checkout_next()
                if task is None:
                    # Everything left in the backlog is a `jpeg_positive` task
                    # blocked behind a same-name one still in flight
                    # (`ExportQueue.checkout_next`'s own docstring) — nothing
                    # more to submit until that one completes and this is
                    # called again.
                    break
                executor, runner = self._executor_and_runner_for(task.kind)
                executor.submit(task, runner)
                submitted_any = True

        if deadline is None and wait:
            # Campaign shutdown: must wait for the queue to finish rather
            # than abandon in-flight tasks (unchanged contract) —
            # unless the caller explicitly opted out (`wait=False`,
            # `processing.drain_on_exit`).
            self.export_executor.wait_idle()
            if self._positive_finalize_executor is not None:
                self._positive_finalize_executor.wait_idle()

        with self._exports_lock:
            completed = list(self.export_executor.collect_completed())
            if self._positive_finalize_executor is not None:
                completed += self._positive_finalize_executor.collect_completed()
            for task, result in completed:
                try:
                    events.extend(self._collect_export(task, result))
                except Exception as exc:  # noqa: BLE001 - the next results are still to come
                    events.extend(self._internal_failure("collect_export", exc, name=task.name))
                    if not isinstance(task, AssemblyTask):
                        failure = ExportFailure(code=_CODE_INTERNAL, message=str(exc))
                        events.extend(self._flag_export_failure(task, failure))
            if deadline is None and wait and self._assembly.busy:
                # Shutdown: the views queued by the exports just collected finish too.
                self.export_executor.wait_idle()
                for task, result in self.export_executor.collect_completed():
                    if isinstance(task, AssemblyTask):
                        events.extend(self._assembly.finish(task, result))
            events.extend(self._assembly.take_events())
            self._record_export_queue()
            return events

    def _collect_export(
        self, task: ExportTask, result: ExportResult | ExportFailure | None
    ) -> list[SessionEvent]:
        """Records what one finished task gave."""
        events: list[SessionEvent] = []
        if isinstance(task, AssemblyTask):
            return self._assembly.finish(task, result)
        self.export_queue.complete(task)
        stale = self._export_tracker.take_stale(task)
        if stale is not None:
            try:
                self._drop_stale_export(task, result, stale)
            except Exception as exc:  # noqa: BLE001 - told, but never held against the image
                # that has the name now.
                return self._internal_failure("drop_stale_export", exc, name=task.name)
            return events
        if isinstance(result, ExportFailure):
            if self._export_tracker.take_orphan_file(task.name, task.kind):
                self._delete_export(task.name, task.kind)
            return self._flag_export_failure(task, result)
        # A successful export makes a previously recorded error for
        # this exact (name, kind) stale — matched by kind too, unlike
        # `_flag_export_failure`'s name-only clear, so a tiff failure
        # from the same capture batch isn't wiped out by an unrelated
        # jpeg_positive success completing right after it.
        self.state.error_images = [
            e for e in self.state.error_images if not (e.name == task.name and e.kind == task.kind)
        ]
        self._export_tracker.written(task.name, task.kind)
        self._log_export(task, result)
        if result is not None and result.metadata_missing:
            events.append(WarningEvent(code="A-03", details={"name": task.name, "kind": task.kind}))
        if not self._export_tracker.completed(task.name, task.kind):
            return events
        self._assembly.on_exports_complete(task.name)
        if self._export_tracker.settle(task.name):
            events.append(ImageStateChanged(name=task.name, previous="VALIDATED", new="COMPLETED"))
        return events

    def _drop_stale_export(
        self, task: ExportTask, result: ExportResult | ExportFailure | None, stale: Stale
    ) -> None:
        """Handles what a task no longer wanted has written, if anything."""
        if isinstance(result, ExportFailure):
            return  # a failed task wrote nothing
        if stale is Stale.SUPERSEDED:
            self._export_tracker.written(task.name, task.kind)
        elif self._export_tracker.orphan_landed(
            task, running=self.export_queue.in_flight_tasks(task.name)
        ):
            # Rejected or renamed while this task was in flight: what it wrote belongs
            # to no image.
            self._delete_export(task.name, task.kind)

    def _flag_export_failure(self, task: ExportTask, failure: ExportFailure) -> list[SessionEvent]:
        """Flags the image as ERROR; any other pending tasks for it are cancelled."""
        self.export_queue.cancel(task.name)
        self._export_tracker.failed(task.name)
        self._forget_error(task.name)
        self.state.error_images.append(
            ErrorImage(name=task.name, code=failure.code, message=failure.message, kind=task.kind)
        )
        return [ImageErrored(name=task.name, code=failure.code, message=failure.message)]

    def retry_error_image(self, name: str) -> list[SessionEvent]:
        """Retries an image in ERROR state: re-runs all of its exports.

        Rebuilds the frame/orientation from the journal (`core.recovery`)
        since the image is usually no longer the current one. Does nothing
        (empty list) if the RAW is gone or was never ingested here — the
        `error_images` entry is kept as-is.
        """
        context = rebuild_export_context(
            name,
            self.paths,
            self.fs,
            self.campaign.capture.extensions,
            whole_if_unframed=True,
        )
        if context is None:
            return []
        self._forget_error(name)
        self.enqueue_export_context(name, list(EXPORT_TASK_KINDS), context)
        events = self._drain_exports(self._new_deadline())
        if self._export_tracker.take_ready(name):
            events.append(ImageStateChanged(name=name, previous="ERROR", new="COMPLETED"))
        self._persist_state()
        return events

    def enqueue_export_context(self, name: str, kinds: list[str], context: ExportContext) -> None:
        """Queues export tasks with an already-known context (regeneration, crash recovery)."""
        self._queue_exports(name, kinds, context)

    def regenerate_positive(self, name: str) -> list[SessionEvent]:
        """Re-runs only the `jpeg_positive` export for `name` — never `tiff`/
        `jpeg_master`, whose geometry (the support frame) this never
        changes. For the "Recadrage des positifs" screen: adjusting the
        content frame or exposure for one image must not re-touch its
        master derivatives.

        Rebuilds the frame from the journal (`core.recovery`), same as
        `retry_error_image` — works whether or not `name` is still the
        current image. Does nothing (empty list) if the RAW or its frame
        can't be reconstructed.
        """
        context = rebuild_export_context(
            name, self.paths, self.fs, self.campaign.capture.extensions
        )
        if context is None:
            return []
        self.enqueue_export_context(name, ["jpeg_positive"], context)
        events = self._drain_exports(self._new_deadline())
        self._persist_state()
        return events

    def apply_manual_print_overrides(
        self,
        name: str,
        *,
        dmin: tuple[float, float, float] | None = None,
        exposure_shift: float | None = None,
        contrast: float | None = None,
        paper_black: float | None = None,
        paper_soft_clip: float | None = None,
    ) -> list[SessionEvent]:
        """Regenerates `jpeg_positive` for `name` using an operator's manual
        print_engine overrides from the calibration screen — each `None`
        means that group stays automatic. Persisted (`project.
        positive_overrides.set_positive_print_overrides`) — never touches
        TIFF/JPEG master.

        Same journal-rebuild + jpeg_positive-only scope as
        `regenerate_positive`; does nothing (empty list) if the RAW or its
        support frame can't be reconstructed. Touches only the tonal half
        of the entry — the crop (`print_content_frame`) is preserved as-is,
        whatever it currently is, never reset to auto by a tonal-only call;
        setting the crop itself is the calibration screen's own direct
        `project.positive_overrides.set_positive_print_overrides` call."""
        context = rebuild_export_context(
            name, self.paths, self.fs, self.campaign.capture.extensions
        )
        if context is None:
            return []
        existing = load_positive_overrides(self.paths, self.fs).get(name)
        content_frame = existing.print_content_frame if existing else None
        content_frame_angle_deg = existing.print_content_frame_angle_deg if existing else 0.0
        set_positive_print_overrides(
            self.paths,
            self.fs,
            name,
            dmin=dmin,
            exposure_shift=exposure_shift,
            contrast=contrast,
            paper_black=paper_black,
            paper_soft_clip=paper_soft_clip,
            content_frame=content_frame,
            content_frame_angle_deg=content_frame_angle_deg,
        )
        context = replace(
            context,
            manual_print_dmin=dmin,
            manual_print_exposure_shift=exposure_shift,
            manual_print_contrast=contrast,
            manual_print_paper_black=paper_black,
            manual_print_paper_soft_clip=paper_soft_clip,
            manual_print_content_frame=content_frame,
            manual_print_content_frame_angle_deg=content_frame_angle_deg,
        )
        self.enqueue_export_context(name, ["jpeg_positive"], context)
        events = self._drain_exports(self._new_deadline())
        self._persist_state()
        return events

    def rotate_reviewed_image(self, name: str, *, direction: int = 1) -> list[SessionEvent]:
        """Corrects a finalized image's 90° orientation from the positive
        calibration screen (`direction=1` clockwise, `-1` counter-
        clockwise, cycling through 0/90/180/270 — same convention as
        `rotate_current`'s V/Shift+V) — for a rotation missed during
        capture, caught only once the operator judges tone/framing later.
        Unlike `apply_manual_print_overrides`/`regenerate_positive`,
        re-runs all three derivatives (tiff/jpeg_master/jpeg_positive): the
        support frame's own orientation, unlike a content-frame or tonal
        change, touches every one of them.

        Any content-frame crop already confirmed for this image is cleared
        (tonal settings are kept): its fractions are relative to the
        support frame's own output dimensions, which swap on a 90°/270°
        change — keeping it would silently misalign the print instead of
        falling back to a fresh automatic detection.

        Rebuilds the frame from the journal (`core.recovery`), same as
        `regenerate_positive`; does nothing (empty list) if the RAW or its
        support frame can't be reconstructed.
        """
        context = rebuild_export_context(
            name, self.paths, self.fs, self.campaign.capture.extensions
        )
        if context is None:
            return []
        before = context.rotation_deg
        after = (before + 90 * direction) % 360
        self.journal.log(
            "FRAMING",
            "rotation",
            image=name,
            details={"rotation_deg": {"before": before, "after": after}},
        )
        existing = load_positive_overrides(self.paths, self.fs).get(name)
        set_positive_print_overrides(
            self.paths,
            self.fs,
            name,
            dmin=existing.print_dmin if existing else None,
            exposure_shift=existing.print_exposure_shift if existing else None,
            contrast=existing.print_contrast if existing else None,
            paper_black=existing.print_paper_black if existing else None,
            paper_soft_clip=existing.print_paper_soft_clip if existing else None,
            content_frame=None,
            content_frame_angle_deg=0.0,
        )
        context = replace(context, rotation_deg=after)
        self.enqueue_export_context(name, list(EXPORT_TASK_KINDS), context)
        events = self._drain_exports(self._new_deadline())
        events.append(RotationChanged(name=name, rotation_deg=after))
        self._persist_state()
        return events

    def propagate_print_overrides(
        self, source_name: str, target_names: list[str], *, include_dmin: bool = False
    ) -> list[SessionEvent]:
        """Copies `source_name`'s persisted print_engine overrides to every
        name in `target_names` ("Apply to selection") — `source_name` must
        already have a confirmed override (usually via
        `apply_manual_print_overrides` on it first); nothing to propagate
        otherwise (empty list).

        Dmin excluded by default (`include_dmin`): a physical measurement
        local to *that* negative's own border — propagating it without
        discernment would reintroduce a color cast rather than correct one.
        Paper-model settings (contrast, exposure, black, soft-clip) are an
        aesthetic choice, consistent to propagate across one film/box.

        Regenerates `jpeg_positive` for exactly the targets that could be
        rebuilt, journals a dedicated event listing them (whether or not
        every target succeeded), and silently skips any name whose RAW or
        support frame can't be reconstructed rather than aborting the
        whole batch."""
        source = load_positive_overrides(self.paths, self.fs).get(source_name)
        if source is None:
            return []
        events: list[SessionEvent] = []
        applied: list[str] = []
        for target in target_names:
            # Not `if apply_manual_print_overrides(...):` — a successful
            # regeneration of an image that's no longer current produces no
            # SessionEvent at all (no VALIDATED->COMPLETED transition to
            # report), so an empty return doesn't mean "skipped". Checking
            # the context directly is the only reliable signal here.
            context = rebuild_export_context(
                target, self.paths, self.fs, self.campaign.capture.extensions
            )
            if context is None:
                continue
            applied.append(target)
            events.extend(
                self.apply_manual_print_overrides(
                    target,
                    dmin=source.print_dmin if include_dmin else None,
                    exposure_shift=source.print_exposure_shift,
                    contrast=source.print_contrast,
                    paper_black=source.print_paper_black,
                    paper_soft_clip=source.print_paper_soft_clip,
                )
            )
        self.journal.log(
            "POSITIVE_CALIBRATION",
            "propagated",
            details={"source": source_name, "targets": applied, "include_dmin": include_dmin},
        )
        return events

    def restore_positive_override(
        self, name: str, override: PositiveOverride | None
    ) -> list[SessionEvent]:
        """Replaces `name`'s override wholesale with an exact prior snapshot
        and regenerates `jpeg_positive` — the calibration screen's Ctrl+Z/
        Ctrl+Y primitive: unlike `apply_manual_print_overrides`, which only
        ever touches its own half of the entry, this overwrites the whole
        entry at once from a snapshot the caller captured before the change
        being undone. `override=None` removes the entry entirely (undoing
        the very first override ever set for `name`).

        Does nothing (empty list) if the RAW or its support frame can't be
        reconstructed, same as every other regeneration entry point."""
        context = rebuild_export_context(
            name, self.paths, self.fs, self.campaign.capture.extensions
        )
        if context is None:
            return []
        write_positive_override(self.paths, self.fs, name, override)
        context = replace(
            context,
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
        self.enqueue_export_context(name, ["jpeg_positive"], context)
        events = self._drain_exports(self._new_deadline())
        self._persist_state()
        return events

    def _log_export(self, task: ExportTask, result: ExportResult | None) -> None:
        """Logs an `EXPORT` journal entry: effective frame + scale factor."""
        details: dict[str, object] = {}
        if task.context is not None:
            details.update(
                x=task.context.x,
                y=task.context.y,
                width=task.context.width,
                height=task.context.height,
                angle_deg=task.context.angle_deg,
                rotation_deg=task.context.rotation_deg,
            )
        warn = False
        if result is not None:
            details["scale_factor"] = result.scale_factor
            if result.bounds_adjusted:
                details["bounds_adjusted"] = True
            warn = result.scale_factor > 1.0 or result.bounds_adjusted
        self.journal.log(
            "EXPORT", task.kind, image=task.name, level="warn" if warn else "info", details=details
        )
        if task.kind == "jpeg_positive":
            self._log_positive_framing(task.name, result.content_frame if result else None)

    def _log_positive_framing(self, name: str, content_frame: ContentFrameOutcome | None) -> None:
        """Logs `POSITIVE_FRAMING` on **every** `jpeg_positive` export, applied
        or not: a reviewer tool needs to tell "processed, nothing to
        flag" apart from "never processed", which it can't do from an absent
        entry alone. Also updates `state.json` for the image still current —
        once it's moved to history, the journal is the only durable copy."""
        if content_frame is not None:
            # "manual" (operator-confirmed, either an explicit override or
            # simply having viewed the image on the calibration screen and
            # moved on) always wins: once an operator has looked at an
            # image, it must not keep reappearing in the "needs review"
            # list just because the automatic tonal estimate is out of its
            # confidence range — that estimate was already on screen for
            # the operator to judge. `tonal_flagged` only demotes an
            # otherwise-automatic ("applied") outcome to "deferred".
            if content_frame.source == "manual":
                outcome = "manual"
            elif content_frame.tonal_flagged:
                outcome = "deferred"
            else:
                outcome = "applied"
            state = ContentFramingState(
                x=content_frame.x,
                y=content_frame.y,
                width=content_frame.width,
                height=content_frame.height,
                fill=content_frame.fill,
                area_ratio=content_frame.area_ratio,
                outcome=outcome,
                content_frame_fraction=content_frame.fraction,
                angle_deg=content_frame.angle_deg,
            )
        else:
            state = ContentFramingState(outcome="deferred")
        if self.state.current_image is not None and self.state.current_image.assigned_name == name:
            self.state.current_image.content_framing = state
        self.journal.log(
            "POSITIVE_FRAMING",
            state.outcome,
            image=name,
            details={
                "x": state.x,
                "y": state.y,
                "width": state.width,
                "height": state.height,
                "fill": state.fill,
                "area_ratio": state.area_ratio,
                "content_frame_fraction": state.content_frame_fraction,
                "angle_deg": state.angle_deg,
            },
        )

    def mark_positive_reviewed(
        self,
        name: str,
        *,
        x: int,
        y: int,
        width: int,
        height: int,
        content_frame_fraction: tuple[float, float, float, float] | None,
        angle_deg: float,
    ) -> None:
        """Marks `name` as operator-reviewed on the calibration screen
        without a `jpeg_positive` re-render: the operator looked at whatever
        was already on screen and moved on without changing anything, so
        the pixels already on disk are still exactly right — only the
        `POSITIVE_FRAMING` outcome needs to flip to `manual` so the image
        stops reappearing in the "needs review" list. `x`/`y`/`width`/
        `height`/`content_frame_fraction`/`angle_deg` are the geometry
        already shown (the calibration screen's own `_current_print_frame`),
        not recomputed here — paying for a full RAW decode + density render
        just to reproduce an unchanged result is exactly what
        `regenerate_positive` exists to avoid for a real edit."""
        state = ContentFramingState(
            x=x,
            y=y,
            width=width,
            height=height,
            outcome="manual",
            content_frame_fraction=content_frame_fraction,
            angle_deg=angle_deg,
        )
        if self.state.current_image is not None and self.state.current_image.assigned_name == name:
            self.state.current_image.content_framing = state
        self.journal.log(
            "POSITIVE_FRAMING",
            "manual",
            image=name,
            details={
                "x": state.x,
                "y": state.y,
                "width": state.width,
                "height": state.height,
                "fill": state.fill,
                "area_ratio": state.area_ratio,
                "content_frame_fraction": state.content_frame_fraction,
                "angle_deg": state.angle_deg,
            },
        )
        self._persist_state()

    def _mark_completed_if_ready(self, name: str, events: list[SessionEvent]) -> None:
        if self._export_tracker.validated(name):
            events.append(ImageStateChanged(name=name, previous="VALIDATED", new="COMPLETED"))

    # --- validation ----------------------------------------------------------

    def _finalize_current_as_validated(self) -> list[SessionEvent]:
        """Validates the current image if there is one (triggered by the next arrival)."""
        current = self.state.current_image
        if current is None:
            return []
        return self.validate_current()

    def validate_current(self) -> list[SessionEvent]:
        """Validates the current image — used on next-image arrival, capture exit, and shutdown.

        The single point that actually queues the archival exports (tiff/
        jpeg_master/jpeg_positive): `apply_frame()`/`set_rotation()` only
        ever update `current.framing`/`.rotation_deg` and the journal, so by
        the time this runs the operator has already settled on a final
        value — queuing here, once, avoids a full re-render for every
        intermediate detection/edit made while still reviewing the image.
        """
        current = self.state.current_image
        if current is None:
            return []
        if current.state != "IN_REVIEW":
            raise IllegalTransitionError(current.state, "VALIDATED")

        name = current.assigned_name
        row = self.inventory.row(name)
        has_row = row is not None
        if row is not None:
            before_status = row[STATUS_COLUMN]
            self.inventory.set_status(name, "done")
            self.journal.log(
                "CSV",
                "status",
                image=name,
                details={"row": name, "before": before_status, "after": "done"},
            )
        events: list[SessionEvent] = [
            ImageStateChanged(name=name, previous="IN_REVIEW", new="VALIDATED")
        ]
        if self._must_hold_exports(current):
            self.state.held_exports.append(current)
            self._export_tracker.release(name)
            self._export_tracker.validated(name)  # waited for, until released
            self.journal.log("CAPTURE", "exports_held", image=name)
        else:
            self._enqueue_exports(name)
            events.extend(self._drain_exports(self._new_deadline()))
            self._mark_completed_if_ready(name, events)
        self._expected_frames.discard(name)
        self._frameless.discard(name)

        self._record_session_history(current)
        self.state.current_image = None
        events.extend(self._resume_if_correction_auto_paused())
        if has_row:
            events.extend(self._save_inventory())
        self._persist_state()
        return events

    # --- exports held until the frame is found ---------------------------------

    def expect_frame(self, name: str) -> None:
        """A frame is being detected for `name`: validated meanwhile, it waits for it."""
        self._frameless.discard(name)
        self._expected_frames.add(name)

    def give_up_frame(self, name: str) -> None:
        """No frame will come for `name`: it is exported as it is."""
        self._expected_frames.discard(name)
        self._frameless.add(name)

    def _must_hold_exports(self, current: CurrentImageState) -> bool:
        name = current.assigned_name
        if not self.awaits_frames or name in self._frameless:
            return False
        return current.framing.width <= 0 or name in self._expected_frames

    def held_export(self, name: str) -> CurrentImageState | None:
        return next((e for e in self.state.held_exports if e.assigned_name == name), None)

    def _is_held(self, image: CurrentImageState) -> bool:
        """This very image, not a later one that took its name."""
        return any(e is image for e in self.state.held_exports)

    def _unhold(self, image: CurrentImageState) -> None:
        self.state.held_exports = [e for e in self.state.held_exports if e is not image]

    def _drop_held_exports(self, name: str, reason: str) -> None:
        """The files of `name` move away: nothing of its own is left to export."""
        for image in list(self.state.held_exports):
            if fold_name(image.assigned_name) != fold_name(name):
                continue
            self._unhold(image)
            self._export_tracker.release(image.assigned_name)
            self.journal.log(
                "CAPTURE",
                "held_exports_dropped",
                image=image.assigned_name,
                level="warn",
                details={"reason": reason},
            )

    @_exports_held
    def apply_held_frame(
        self,
        held: CurrentImageState,
        *,
        x: int,
        y: int,
        width: int,
        height: int,
        angle_deg: float,
        confidence: float,
        source: str,
        journal_action: str,
        components: dict[str, float] | None = None,
        level: str | None = None,
    ) -> list[SessionEvent] | None:
        """Records the frame of an already validated image, then queues its exports.

        `None` if `held` is no longer waiting (reopened, moved to backup): the frame
        is dropped.
        """
        if not self._is_held(held):
            return None
        framing = FramingState(
            x=x,
            y=y,
            width=width,
            height=height,
            angle_deg=angle_deg,
            confidence=confidence,
            source=source,
        )
        held.framing = framing
        held.content_framing = None
        self._journal_frame(held.assigned_name, journal_action, framing, components)
        events: list[SessionEvent] = [
            FramingApplied(
                name=held.assigned_name, source=source, level=level, confidence=confidence
            )
        ]
        events.extend(self._queue_held_exports(held))
        return events

    @_exports_held
    def release_held_exports(self, held: CurrentImageState) -> list[SessionEvent] | None:
        """Queues the exports of `held` with the frame it has, possibly none (the
        whole picture). `None` if it is no longer waiting."""
        if not self._is_held(held):
            return None
        return self._queue_held_exports(held)

    def _queue_held_exports(self, held: CurrentImageState) -> list[SessionEvent]:
        name = held.assigned_name
        if not self.fs.exists(self.paths.raw_dir / f"{name}{held.extension}"):
            self._drop_held_exports(name, "raw_missing")
            self._persist_state()
            return []
        events: list[SessionEvent] = []
        self._record_session_history(held)
        kinds = [kind for kind in EXPORT_TASK_KINDS if self._export_enabled(kind)]
        if kinds:
            self._queue_exports(name, kinds, self._export_context(held))
            self._export_tracker.validated(name)
        else:
            self._export_tracker.release(name)
            events.append(ImageStateChanged(name=name, previous="VALIDATED", new="COMPLETED"))
        # Taken off the list only once its tasks are queued: a crash never loses both.
        self._unhold(held)
        self._persist_state()
        events.extend(self._drain_exports(self._new_deadline()))
        self._persist_state()
        return events

    # --- rejection -------------------------------------------------------------

    @_exports_held
    def reject_current(self) -> list[SessionEvent]:
        """Rejects the current image (R key). Effects run in a specific, exact order."""
        current = self.state.current_image
        if current is None or current.state != "IN_REVIEW":
            raise IllegalTransitionError(current.state if current else "NONE", "REJECTED")

        name = current.assigned_name
        events: list[SessionEvent] = []

        self._assembly.drop_of(name, "rejected")
        cancelled = self.export_queue.cancel(name)
        # Tasks already running on the executor (possibly mid-write) can't be
        # cancelled from here: cleaned up in `_drain_exports` instead, once
        # their (now orphan) completion comes in.
        self._export_tracker.forget(name, running=self.export_queue.in_flight_tasks(name))
        self._record_export_queue()

        deleted = self._delete_derivatives(name)

        camera_stem = Path(current.source_file).stem if current.source_file else name
        raw_path = self.paths.raw_dir / f"{name}{current.extension}"
        rejected_name = f"{camera_stem}__{name}{current.extension}"
        destination = self.paths.rejected_dir / rejected_name
        self.fs.rename(raw_path, destination)

        sidecar_path = self.paths.raw_dir / f"{name}.xmp"
        if self.fs.exists(sidecar_path):
            self.fs.rename(sidecar_path, self.paths.rejected_dir / f"{camera_stem}__{name}.xmp")

        row = self.inventory.row(name)
        has_row = row is not None
        if row is not None and self._by_idno:
            self._remove_inventory_row(name, cause="reject")
        elif row is not None:
            before_status = row[STATUS_COLUMN]
            if before_status != "todo":
                # Rejecting an image reopened via `reopen_for_correction`:
                # its row is still `done`, untouched by the reopen itself.
                # `go_to_name` below requires `todo`, and a rejected name
                # always returns to the reserve regardless of how it got here.
                self.inventory.set_status(name, "todo")
                self.journal.log(
                    "CSV",
                    "status",
                    image=name,
                    details={"row": name, "before": before_status, "after": "todo"},
                )
            self.inventory.set_source_file(name, "")
            before_cursor = self.inventory.cursor
            self.inventory.go_to_name(name)
            self.state.csv_cursor = self.inventory.cursor
            self.journal.log(
                "CSV",
                "cursor",
                details={
                    "before": before_cursor,
                    "after": self.inventory.cursor,
                    "cause": "rejected",
                },
            )

        self._forget_positive_override(name)
        if self.book is not None:
            self.book.removed(name)
        self.journal.log(
            "REJECT",
            "rejected",
            image=name,
            details={
                "to": str(destination),
                "deleted_exports": deleted,
                "cancelled_tasks": [c.kind for c in cancelled],
            },
        )
        events.append(ImageRejected(name=name))
        events.append(ImageStateChanged(name=name, previous="IN_REVIEW", new="REJECTED"))

        self.state.current_image = None
        events.extend(self._resume_if_correction_auto_paused())
        if has_row:
            events.extend(self._save_inventory())
        self._persist_state()
        return events

    def redo_image(self, name: str) -> list[SessionEvent]:
        """Requeues an already-finalized (`done`) row for a fresh capture
        (CSV viewer, "Redo this image" — preparation or pause only, guarded
        by the caller; `state.mode` re-checked here as a call-site
        invariant, same reasoning as `reopen_for_correction`'s
        `current_image is not None` check).

        Doesn't touch the RAW/derivatives already on disk: unlike a reject,
        nothing is moved to `REJECTED/`/`BACKUP/` here. The next capture
        ingested under `name` hits the existing name-conflict panel
        normally, letting the operator choose Replace/Rename against the
        old files instead of this action silently discarding them itself.
        """
        if self.state.mode == "capture":
            raise IllegalTransitionError("ACTIVE", "redo_image")
        row = self.inventory.row(name)
        if row is None:
            raise ValueError(msg("msg.session.not_a_row", name=name))
        if row[STATUS_COLUMN] != "done":
            raise ValueError(msg("msg.session.not_done", name=name))

        self._assembly.drop_of(name, "redo")
        self.inventory.set_status(name, "todo")
        self.inventory.set_source_file(name, "")
        before_cursor = self.inventory.cursor
        self.inventory.go_to_name(name)
        self.state.csv_cursor = self.inventory.cursor
        self.journal.log(
            "CSV",
            "status",
            image=name,
            details={"row": name, "before": "done", "after": "todo"},
        )
        self.journal.log(
            "CSV",
            "cursor",
            details={"before": before_cursor, "after": self.inventory.cursor, "cause": "redo"},
        )
        self.journal.log("CAPTURE", "requeued_for_redo", image=name)

        events = self._save_inventory()
        self._persist_state()
        return events

    def _image_files(self, name: str, *, include_raw: bool) -> list[ImageFile]:
        return image_files(
            name,
            self.paths,
            self.fs,
            positive_suffix=self.campaign.exports.jpeg_positive.suffix,
            include_raw=include_raw,
        )

    def _find_conflicting_path(self, name: str) -> Path | None:
        return find_conflicting_path(
            name,
            self.paths,
            self.fs,
            positive_suffix=self.campaign.exports.jpeg_positive.suffix,
        )

    def _delete_derivatives(self, name: str) -> list[str]:
        """Deletes already-produced (regenerable) derivatives for `name`.

        Never looks in `RAW/`: a RAW is only ever moved, not deleted.
        """
        deleted: list[str] = []
        self._assembly.drop_of(name, "derivatives_deleted")
        for image_file in self._image_files(name, include_raw=False):
            self.fs.remove(image_file.path)
            deleted.append(str(image_file.path))
        return deleted

    def _delete_export(self, name: str, kind: str) -> None:
        """Deletes the one derivative an export task of `kind` writes for `name`."""
        path = {
            "tiff": self.paths.tiff_dir / f"{name}.tif",
            "jpeg_master": self.paths.jpeg_master_dir / f"{name}.jpg",
            "jpeg_positive": self.paths.jpeg_positive_dir
            / f"{name}{self.campaign.exports.jpeg_positive.suffix}.jpg",
        }[kind]
        if self.fs.exists(path):
            self.fs.remove(path)

    # --- rename (menu-only in full mode; primary interaction in simple mode) ---

    def _vacate_row(self, name: str) -> None:
        """Resets `name`'s inventory row (if any) to `todo` — status and
        source file both — for a name whose files no longer sit under it
        (renamed away, or just backed up out of the way): the document
        hasn't actually been captured under this name after all, so the
        row must be free to be consumed normally the next time something
        does land under it, not raise `add_free_name`'s "already exists"
        guard."""
        row = self.inventory.row(name)
        if row is None:
            return
        before_status = row[STATUS_COLUMN]
        if before_status != "todo":
            self.inventory.set_status(name, "todo")
            self.journal.log(
                "CSV",
                "status",
                image=name,
                details={"row": name, "before": before_status, "after": "todo"},
            )
        self.inventory.set_source_file(name, "")

    def _backup_matching_files(
        self, name: str, *, destination_name: str | None = None
    ) -> list[str]:
        """Moves every file named `name` across RAW/TIFF/JPEG_* to
        `BACKUP/` — same non-negotiable as a rejection: a file already in
        `RAW/` is never modified or deleted, only moved. `destination_name`
        gives the backup an explicit name (`<name>_OLD`, operator-chosen);
        without it, a timestamp prefix keeps it unique instead. When the
        wanted names are already taken in `BACKUP/` (same second, or an
        `_OLD` already there), the whole set gets the first free `__<n>`
        suffix: nothing is overwritten and the move never fails on it.
        Returns the names the files carry in `BACKUP/`."""
        self._assembly.drop_of(name, "moved_to_backup")
        self._drop_held_exports(name, "moved_to_backup")
        stamp = self._now_wall.now().strftime("%Y%m%dT%H%M%S")
        wanted: list[tuple[Path, Path]] = []
        for image_file in self._image_files(name, include_raw=True):
            destination = (
                self.paths.backup_dir / image_file.renamed(destination_name)
                if destination_name is not None
                else self.paths.backup_dir / f"{stamp}__{image_file.path.name}"
            )
            wanted.append((image_file.path, destination))
        destinations = self._free_backup_destinations([dst for _, dst in wanted])
        moved: list[str] = []
        for (source, _), destination in zip(wanted, destinations, strict=True):
            self.fs.rename(source, destination)
            moved.append(destination.name)
        return moved

    def _free_backup_destinations(self, wanted: list[Path]) -> list[Path]:
        """`wanted` unchanged if all are free, else with the first `__<n>` (n >= 2) free for all."""
        number = 1
        while True:
            candidates = [
                path if number == 1 else path.with_name(f"{path.stem}__{number}{path.suffix}")
                for path in wanted
            ]
            if not any(self.fs.exists(path) for path in candidates):
                return candidates
            number += 1

    @_exports_held
    def rename_current(
        self,
        new_name: str,
        *,
        replace_existing: bool = False,
        backup_existing_as: str | None = None,
    ) -> list[SessionEvent]:
        """Renames the current in-review image (RAW + sidecar + any already-
        produced derivatives, all moved in place — never modified in
        content). Raises `IllegalTransitionError` if there is no current
        image or it isn't `IN_REVIEW`; `ValueError` for every operator-input
        problem (identical name, invalid name, name already in use).

        `replace_existing`/`backup_existing_as`: the operator's explicit
        resolution once a first call raises for an already-used `new_name`
        — the GUI's duplicate-name panel, reused here from the incoming-
        file conflict flow (`resolve_conflict`) for the same reason: an
        operator reusing a name on purpose (redoing a bad shot) needs an
        explicit way to say so, not a dead end. `replace_existing` moves
        whatever already carries `new_name` (RAW/TIFF/JPEG_*) to `BACKUP/`
        under a timestamped name; `backup_existing_as` moves it there
        instead under an explicit name the operator chose (typically
        `<new_name>_OLD`) — `replace_existing` wins if both are given.
        Either way the freed name's own inventory row (if any) reverts to
        `todo` first, so it's consumed normally below rather than hitting
        `add_free_name`'s own "already exists" guard.
        """
        current = self.state.current_image
        if current is None or current.state != "IN_REVIEW":
            raise IllegalTransitionError(current.state if current else "NONE", "renamed")

        old_name = current.assigned_name
        if new_name == old_name:
            raise ValueError(msg("msg.session.same_name"))
        validate_name(new_name, max_name_length=self._max_name_length)
        conflict_path = self._find_conflicting_path(new_name)
        if conflict_path is not None:
            if replace_existing:
                backup_files = self._backup_matching_files(new_name)
            elif backup_existing_as is not None:
                validate_name(backup_existing_as, max_name_length=self._max_name_length)
                if self._find_conflicting_path(backup_existing_as) is not None:
                    raise ValueError(msg("msg.session.name_in_use", name=backup_existing_as))
                backup_files = self._backup_matching_files(
                    new_name, destination_name=backup_existing_as
                )
            else:
                raise NameConflictError(new_name, str(conflict_path))
            override_dropped = self._forget_positive_override(new_name)
            if self._by_idno:
                if self.inventory.row(new_name) is not None:
                    self._remove_inventory_row(new_name, cause="rename_conflict")
            else:
                self._vacate_row(new_name)
            conflict_details: dict[str, object] = {
                "backed_up_as": backup_existing_as,
                "backup_files": backup_files,
            }
            if override_dropped:
                conflict_details["print_override_dropped"] = True
            self.journal.log(
                "NAMING", "rename_conflict_resolved", image=new_name, details=conflict_details
            )

        if self._by_idno and self.inventory.row(new_name) is not None:
            raise ValueError(msg("msg.session.name_in_use", name=new_name))

        events: list[SessionEvent] = []

        # Neutralize in-flight/queued exports for `old_name` — identical to
        # `reject_current`'s handling, and always a no-op in simple mode
        # (nothing is ever queued there).
        exports_were_ready = self._export_tracker.is_ready(old_name)
        cancelled = self.export_queue.cancel(old_name)
        running = self.export_queue.in_flight_tasks(old_name)
        # An older image's export still sitting under `old_name` must not be
        # carried over to the new name.
        for kind in self._export_tracker.forget(old_name, running=running):
            self._delete_export(old_name, kind)
        self._record_export_queue()

        # RAW + sidecar: always a move, never a modification of content.
        self.fs.rename(
            self.paths.raw_dir / f"{old_name}{current.extension}",
            self.paths.raw_dir / f"{new_name}{current.extension}",
        )
        old_sidecar = self.paths.raw_dir / f"{old_name}.xmp"
        if self.fs.exists(old_sidecar):
            new_sidecar = self.paths.raw_dir / f"{new_name}.xmp"
            self.fs.rename(old_sidecar, new_sidecar)
            self._rename_in_sidecar(new_sidecar, old_name, new_name)

        renamed_outputs = self._rename_derivatives(old_name, new_name)
        print_override_moved = self._move_positive_override(old_name, new_name)

        if self._by_idno:
            # The row follows the image under its new name; `idno` and `kind`
            # describe the photographed object and stay as they were.
            if self.inventory.row(old_name) is not None:
                self.inventory.rename_row(old_name, new_name, max_name_length=self._max_name_length)
            else:
                self.inventory.add_free_name(new_name, current.source_file)
                self.journal.log("CSV", "row_added_live", details={"name": new_name})
        else:
            # Old row: vacated, exactly like a rejection — the document
            # hasn't actually been captured under this name after all.
            old_row = self.inventory.row(old_name)
            if old_row is not None:
                self._vacate_row(old_name)
                before_cursor = self.inventory.cursor
                self.inventory.go_to_name(old_name)
                self.state.csv_cursor = self.inventory.cursor
                self.journal.log(
                    "CSV",
                    "cursor",
                    details={
                        "before": before_cursor,
                        "after": self.inventory.cursor,
                        "cause": "renamed",
                    },
                )

            # Target row: consumed like a normal ingestion if it's a pending
            # inventory row (same fork as `_resolve_conflict_rename_incoming`),
            # otherwise added as a free name — the CSV must end up reflecting
            # what was actually digitized, not left out of sync.
            target_row = self.inventory.row(new_name)
            if target_row is not None and target_row[STATUS_COLUMN] == "todo":
                self.inventory.set_source_file(new_name, current.source_file)
                before_cursor = self.inventory.cursor
                self.inventory.go_to_name(new_name)
                self.inventory.advance_to_next_todo()
                self.state.csv_cursor = self.inventory.cursor
                self.journal.log(
                    "CSV",
                    "cursor",
                    details={
                        "before": before_cursor,
                        "after": self.inventory.cursor,
                        "cause": "renamed",
                    },
                )
            else:
                self.inventory.add_free_name(new_name, current.source_file)
                self.journal.log("CSV", "row_added_live", details={"name": new_name})

        current.assigned_name = new_name
        if old_name in self._frameless:
            self._frameless.discard(old_name)
            self._frameless.add(new_name)
        self._expected_frames.discard(old_name)
        if exports_were_ready:
            self._export_tracker.mark_ready(new_name)
        # The new name may be a face of its idno (a reverse renamed into place).
        self._assembly.drop_of(new_name, "renamed")
        if exports_were_ready:
            self._assembly.on_exports_complete(new_name)

        renamed_details: dict[str, object] = {
            "old": old_name,
            "new": new_name,
            "outputs_renamed": renamed_outputs,
            "cancelled_tasks": [c.kind for c in cancelled],
        }
        if print_override_moved:
            renamed_details["print_override_moved"] = True
        if self._by_idno:
            renamed_details["source_file"] = current.source_file
            row = self.inventory.row(new_name)
            renamed_details["idno"] = (row or {}).get(IDNO_COLUMN, "")
            if (row or {}).get(KIND_COLUMN) == _CHART_KIND:
                renamed_details["kind"] = _CHART_KIND
        self.journal.log("NAMING", "renamed", image=new_name, details=renamed_details)
        if self.book is not None:
            self.book.renamed(old_name, new_name)
        events.append(ImageRenamed(old=old_name, new=new_name))

        events.extend(self._save_inventory())
        self._persist_state()
        return events

    def _rename_in_sidecar(self, sidecar: Path, old_name: str, new_name: str) -> None:
        """Puts the new name in the sidecar, leaving anything else in it as it is."""
        try:
            content = self.fs.read_text(sidecar)
            renamed = rename_in_raw_sidecar(content, old_name, new_name)
            if renamed != content:
                self.fs.write_text(sidecar, renamed)
        except (OSError, UnicodeError) as exc:
            self.journal.log(
                "METADATA",
                "missing",
                image=new_name,
                level="warn",
                details={"reason": str(exc), "file": str(sidecar)},
                result="error",
            )

    def _rename_derivatives(self, old_name: str, new_name: str) -> list[str]:
        """Moves already-produced (never regenerated) derivatives for
        `old_name` to `new_name`, positive JPEG suffix included."""
        renamed: list[str] = []
        self._assembly.drop_of(old_name, "renamed")
        for image_file in self._image_files(old_name, include_raw=False):
            destination = image_file.directory / image_file.renamed(new_name)
            self.fs.rename(image_file.path, destination)
            renamed.append(str(destination))
        return renamed

    def resolve_rename_conflict(
        self, new_name: str, option: int, *, alternate_name: str | None = None
    ) -> list[SessionEvent]:
        """Resolves a `rename_current(new_name)` call that raised
        `NameConflictError` — the same inline duplicate-name panel
        `resolve_conflict` shows for an incoming file's naming conflict,
        reused here for the currently-reviewed image. `new_name` is the
        name that conflicted; `alternate_name` is whatever the operator
        typed into the panel's option 1/3 field, same convention as
        `resolve_conflict`.

        Option 1: renames the current image to `alternate_name` instead
        (a different name, sidestepping the conflict entirely — the
        `rename_current`/`_BIS` counterpart to "rename incoming" in the
        ingest-conflict flow, applied to the image already being renamed
        rather than one arriving). Option 2: replaces whatever already
        carries `new_name` (backed up to `BACKUP/`). Option 3: backs up
        whatever already carries `new_name` under `alternate_name`
        instead (typically `<new_name>_OLD`), then uses `new_name`.
        """
        if option == 1:
            return self.rename_current(alternate_name or f"{new_name}_BIS")
        if option == 2:
            return self.rename_current(new_name, replace_existing=True)
        if option == 3:
            return self.rename_current(
                new_name, backup_existing_as=alternate_name or f"{new_name}_OLD"
            )
        raise ValueError(f"invalid rename conflict resolution option: {option!r}")

    # --- rotation (V key) --------------------------------------------------

    def rotate_current(self, *, direction: int = 1) -> list[SessionEvent]:
        """Rotates the current image 90° (`direction=1` clockwise, `-1`
        counter-clockwise), cycling through 0/90/180/270 (V key / Shift+V).
        """
        current = self.state.current_image
        if current is None or current.state != "IN_REVIEW":
            raise IllegalTransitionError(current.state if current else "NONE", "rotation")
        return self.set_rotation((current.rotation_deg + 90 * direction) % 360)

    def _turn_new_photo(self, name: str) -> None:
        """`master`, when asked: the new photo starts turned by 180 degrees. Journaled like a
        V press: that is where later exports read the rotation from."""
        current = self.state.current_image
        if current is None or self.campaign.mode != MODE_MASTER:
            return
        try:
            turn = self.turn_new_photos_180()
        except Exception:  # an unreadable setting never holds an ingestion
            get_logger().warning("rotation setting unreadable", exc_info=True)
            return
        if not turn:
            return
        before = current.rotation_deg
        current.rotation_deg = (before + 180) % 360
        self.journal.log(
            "FRAMING",
            "rotation",
            image=name,
            details={"rotation_deg": {"before": before, "after": current.rotation_deg}},
        )

    def first_face_coin(self) -> tuple[CoinDetection, tuple[int, int] | None] | None:
        """Coin and image size of the only face the number being shot already has."""
        idno = self.state.current_idno
        if not self._by_idno or not idno or self.state.chart_armed:
            return None
        current = self.state.current_image
        names = [
            row[self.inventory.name_column]
            for row in self.inventory.rows
            if row.get(STATUS_COLUMN) == "done"
        ]
        if current is not None and current.assigned_name not in names:
            names.append(current.assigned_name)
        faces = [name for name in names if self._master_group(name) == idno]
        if len(faces) != 1:
            return None
        entries = entries_of_image(read_journal_entries(self.paths, self.fs), faces[0])
        coin = coin_of(entries)
        if coin is None or not coin.confident:
            return None
        sizes = ((entry.get("details") or {}).get("image_size") for entry in reversed(entries))
        size = next((s for s in sizes if isinstance(s, list) and len(s) == 2), None)
        return coin, None if size is None else (int(size[0]), int(size[1]))

    def set_rotation(self, rotation_deg: int) -> list[SessionEvent]:
        """Sets the current image's rotation to an absolute value in one shot
        — journaling exactly once, regardless of how many V/Shift+V presses
        it took to get there (the GUI debounces `rotate_current` and calls
        this once the operator settles on a value, rather than once per
        intermediate press). Never triggers an export itself — the archival
        tiff/jpeg_master/jpeg_positive only need to reflect whatever
        rotation the operator has settled on when the image is actually
        left; `validate_current()` is the single point that queues them.
        """
        current = self.state.current_image
        if current is None or current.state != "IN_REVIEW":
            raise IllegalTransitionError(current.state if current else "NONE", "rotation")

        name = current.assigned_name
        before = current.rotation_deg
        after = rotation_deg % 360
        if after == before:
            return []
        current.rotation_deg = after
        # The content frame (if any) was computed against the previous
        # rotation and no longer lines up with the pixels it would be
        # cropping — cleared until the export queued at validate time
        # recomputes it.
        current.content_framing = None
        self.journal.log(
            "FRAMING",
            "rotation",
            image=name,
            details={"rotation_deg": {"before": before, "after": after}},
        )
        events: list[SessionEvent] = [RotationChanged(name=name, rotation_deg=after)]

        self._persist_state()
        return events

    # --- frame -----------------------------------------------------------------

    def apply_frame(
        self,
        name: str,
        *,
        x: int,
        y: int,
        width: int,
        height: int,
        angle_deg: float,
        confidence: float,
        source: str,  # auto | manual | raw
        journal_action: str,  # auto | manual | raw | recomputed
        components: dict[str, float] | None = None,
        level: str | None = None,
        image_size: tuple[int, int] | None = None,
        details_extra: dict[str, object] | None = None,
    ) -> list[SessionEvent]:
        """Records a detected/recomputed/edited frame for the current image.

        In `master` mode the frame is forced square (side = the larger of
        the two requested sides, kept inside the image when `image_size`,
        the reference width and height, is given) with no deskew, and
        becomes the frame proposed for the next image.

        Knows nothing about `imaging.framing` (primitive types only — `core`
        stays independent from the imaging pipeline); the caller (GUI)
        translates a `FrameResult` into plain parameters before calling this.
        Never triggers an export itself: `validate_current()` is the single
        point that queues the archival tiff/jpeg_master/jpeg_positive, once,
        against whatever frame the operator has settled on by the time the
        image is actually left — not against every intermediate detection
        or edit along the way.
        """
        current = self.state.current_image
        if current is None or current.assigned_name != name or current.state != "IN_REVIEW":
            raise IllegalTransitionError(current.state if current else "NONE", "framing")

        square = self.campaign.mode == MODE_MASTER
        if square:
            side = max(width, height)
            if image_size is not None:
                x, y, side = clamp_square(x, y, side, image_size)
                self.state.last_frame = to_fractions(x, y, side, image_size)
            width = height = side
            angle_deg = 0.0
            if journal_action in _SIDE_SETTING_ACTIONS:
                self._remember_idno_side(name, side)

        current.framing = FramingState(
            x=x,
            y=y,
            width=width,
            height=height,
            angle_deg=angle_deg,
            confidence=confidence,
            source=source,
        )
        # The content frame (if any) was computed against the previous
        # support frame and no longer lines up with the pixels it would be
        # cropping — cleared until the export queued at validate time
        # recomputes it.
        current.content_framing = None
        self._expected_frames.discard(name)
        extra: dict[str, object] = {"side_px": width} if square else {}
        extra.update(details_extra or {})
        self._journal_frame(name, journal_action, current.framing, components, extra)

        events: list[SessionEvent] = [
            FramingApplied(name=name, source=source, level=level, confidence=confidence)
        ]

        self._persist_state()
        return events

    def _journal_frame(
        self,
        name: str,
        journal_action: str,
        framing: FramingState,
        components: dict[str, float] | None,
        extra: dict[str, object] | None = None,
    ) -> None:
        details: dict[str, object] = {
            "x": framing.x,
            "y": framing.y,
            "width": framing.width,
            "height": framing.height,
            "angle_deg": framing.angle_deg,
            "confidence": framing.confidence,
        }
        if components:
            details["components"] = components
        if extra:
            details.update(extra)
        self.journal.log("FRAMING", journal_action, image=name, details=details)

    def master_square(
        self, image_size: tuple[int, int], *, initial: bool = False
    ) -> tuple[int, int, int]:
        """`(x, y, side)` in pixels proposed for a new image in `master` mode.

        The last applied frame, or the centered initial square when there is
        none yet or when `initial` asks for it.
        """
        last = self.state.last_frame
        if initial or last is None:
            return initial_square(image_size, self.campaign.master.square_side_pct)
        return square_from_fractions(last, image_size)

    # --- master: coin centering -----------------------------------------------

    def _master_group(self, name: str) -> str:
        """Inventory number whose faces share one square side, `""` for an image alone
        (no idno naming, or a colour chart)."""
        idno, chart = self._idno_of(name)
        return "" if chart else idno

    def _idno_side(self, idno: str) -> int | None:
        """Side of the number's frames: the latest one set by centering or by the operator."""
        if self._idno_sides is None:
            sides: dict[str, int] = {}
            try:
                entries = read_journal_entries(self.paths, self.fs)
            except Exception:
                get_logger().exception("reading the journal for the square sides failed")
                entries = []
            for entry in entries:
                details = entry.get("details") or {}
                image = entry.get("image")
                if (
                    entry.get("type") == "FRAMING"
                    and entry.get("action") in _SIDE_SETTING_ACTIONS
                    and isinstance(image, str)
                    and isinstance(details.get("side_px"), int)
                ):
                    group = self._master_group(image)
                    if group:
                        sides[group] = details["side_px"]
            self._idno_sides = sides
        return self._idno_sides.get(idno)

    def _remember_idno_side(self, name: str, side: int) -> None:
        group = self._master_group(name)
        if group:
            self._idno_side(group)  # hydrates
            assert self._idno_sides is not None
            self._idno_sides[group] = side

    def propose_master_frame(
        self,
        name: str,
        image_size: tuple[int, int],
        coin: CoinDetection | None,
        *,
        failure: str = "",
    ) -> CenteringProposal:
        """Frame for `name` in `master` mode: centered on `coin`, else the previous frame.

        The faces of a number share one side: it grows for a larger coin and is
        tightened for a coin that could not be centered with it. A face placed in the
        frame check gives its side to the others.
        """
        master = self.campaign.master
        group = self._master_group(name)
        group_side = self._idno_side(group) if group else None
        fallback = self.master_square(image_size)
        if not master.auto_center:
            coin, failure = None, "auto_center off"
        if coin is None or not coin.confident:
            return propose_square(
                coin,
                fallback,
                image_size,
                margin_pct=master.coin_margin_pct,
                group_side=group_side,
                failure=failure,
            )

        margin = master.coin_margin_pct
        others = self._number_faces(name)
        chosen = [face.context.width for face in others if face.marks.corrected]
        measured = measured_side(coin, margin, image_size)[0]
        forced = False
        if chosen:
            coins = [(coin, image_size)]
            coins += [
                (f.coin, image_size)
                for f in others
                if not f.marks.corrected and f.coin and f.coin.confident
            ]
            side = side_holding(max(chosen), coins)
            forced = side > max(chosen)
        else:
            raised = group_side is None or measured > group_side * (1 + GROWTH_TOLERANCE)
            side = measured if raised else group_side
            coins = [(coin, image_size)]
            coins += [(f.coin, image_size) for f in others if f.coin and f.coin.confident]
            tight = tightened_side(side, coins, margin)
            # Not for a few pixels: the earlier faces would be redone for nothing.
            if tight < side * (1 - SHRINK_TOLERANCE):
                side = tight
        offset = self._face_offsets(coin, others, side, image_size)[0]
        proposal = propose_square(
            coin,
            fallback,
            image_size,
            margin_pct=margin,
            group_side=side if group_side is not None or side != measured else None,
            fixed_side=True,
            offset_y=offset,
        )
        if group_side is not None and side > group_side:
            proposal = replace(proposal, raises_group_side=True)
        if forced:
            proposal = replace(proposal, details={**proposal.details, "coin_fit": True})
        return proposal

    @staticmethod
    def _following(others: list[_FaceFrame]) -> list[_FaceFrame]:
        """The faces whose frame follows their coin: they are placed with the new one."""
        return [
            f
            for f in others
            if not f.marks.corrected and f.marks.automatic and f.coin and f.coin.confident
        ]

    def _face_offsets(
        self,
        coin: CoinDetection,
        others: list[_FaceFrame],
        side: int,
        image_size: tuple[int, int],
    ) -> list[float]:
        """Height of each coin in its frame: the current one, then `_following(others)`."""
        coins = [(coin, image_size)]
        coins += [(f.coin, image_size) for f in self._following(others)]
        return vertical_offsets(coins, side, self.campaign.master.coin_margin_pct)

    def _face_targets(
        self, name: str, image_size: tuple[int, int], coin: CoinDetection, side: int
    ) -> list[_FaceFrame]:
        """What the number's earlier faces become when `name` gets the side `side`: a
        face moved by hand keeps its centre, one placed in the frame check is left alone
        unless `side` had to be raised above its own to keep a coin whole."""
        others = self._number_faces(name)
        following = self._following(others)
        offsets = self._face_offsets(coin, others, side, image_size)[1:]
        placed = dict(zip((f.name for f in following), offsets, strict=True))
        slack = max(1, round(side * SHRINK_TOLERANCE))
        targets = []
        for face in others:
            current = (face.context.x, face.context.y, face.context.width)
            if face.marks.corrected:
                if current[2] < side:
                    square = holding_square(current, side, face.coin, image_size)
                    targets.append(replace(face, square=square))
                continue
            if face.name in placed:
                square = coin_square(face.coin, side, image_size, placed[face.name])
            elif current[2] != side:
                square = resized_square(current, side, image_size)
            else:
                continue
            if current[2] != side or any(
                abs(a - b) > slack for a, b in zip(square, current, strict=True)
            ):
                targets.append(replace(face, square=square))
        return targets

    def _number_faces(self, name: str) -> list[_FaceFrame]:
        """The other finished faces of `name`'s number, with their frame on record."""
        group = self._master_group(name)
        if not group:
            return []
        faces: list[_FaceFrame] = []
        entries: list[dict] | None = None
        for row in self.inventory.rows:
            face = row[self.inventory.name_column]
            if (
                face == name
                or row.get(STATUS_COLUMN) != "done"
                or self._master_group(face) != group
            ):
                continue
            try:
                if entries is None:
                    entries = read_journal_entries(self.paths, self.fs)
                context = rebuild_export_context(
                    face, self.paths, self.fs, self.campaign.capture.extensions, entries=entries
                )
                if context is None:
                    continue
                own = entries_of_image(entries, face)
                faces.append(_FaceFrame(face, context, marks_of(own), coin_of(own)))
            except Exception:
                get_logger().exception("reading the frame of %s failed", face)
        return faces

    def apply_master_detection(
        self,
        name: str,
        image_size: tuple[int, int],
        coin: CoinDetection | None,
        *,
        failure: str = "",
        trigger: str = "",
    ) -> tuple[CenteringProposal, list[SessionEvent]]:
        """Centers the current image's frame on `coin` (`master`), or keeps the previous one.

        When this face changes the side of its number (larger coin, or one that could
        not be centered), the earlier faces follow and their exports are requeued (the
        view built from them follows).
        """
        proposal = self.propose_master_frame(name, image_size, coin, failure=failure)
        extra: dict[str, object] = dict(proposal.details)
        if proposal.reason:
            extra["reason"] = proposal.reason
        if trigger:
            extra["trigger"] = trigger
        centered = proposal.action == ACTION_CENTERED
        events = self.apply_frame(
            name,
            x=proposal.x,
            y=proposal.y,
            width=proposal.side,
            height=proposal.side,
            angle_deg=0.0,
            confidence=proposal.confidence,
            source="auto" if centered else "reused",
            journal_action=proposal.action,
            level=proposal.action,
            image_size=image_size,
            details_extra=extra,
        )
        if centered and coin is not None:
            events.extend(self._reframe_faces(name, image_size, coin, proposal.side))
        return proposal, events

    def _reframe_faces(
        self, name: str, image_size: tuple[int, int], coin: CoinDetection, side: int
    ) -> list[SessionEvent]:
        """Gives the earlier faces of `name`'s number their new square and requeues
        their exports. Never raises: a face that fails is journaled."""
        events: list[SessionEvent] = []
        kinds = [kind for kind in EXPORT_TASK_KINDS if self._export_enabled(kind)]
        try:
            targets = self._face_targets(name, image_size, coin, side)
        except Exception as exc:
            get_logger().exception("placing the other faces of %s failed", name)
            return [WarningEvent(code="E-06", details={"name": name, "reason": str(exc)})]
        for face in targets:
            try:
                context = face.context
                x, y, side = face.square
                raised = side > context.width
                self.journal.log(
                    "FRAMING",
                    "resized",
                    image=face.name,
                    details={
                        "x": x,
                        "y": y,
                        "width": side,
                        "height": side,
                        "angle_deg": 0.0,
                        "confidence": 1.0,
                        "side_px": side,
                        "before": {"x": context.x, "y": context.y, "side": context.width},
                        "reason": "number_side_raised" if raised else "number_side_reduced",
                        "caused_by": name,
                        # Placed by hand and raised nevertheless: to be looked at.
                        **({"coin_fit": True} if face.marks.corrected else {}),
                    },
                )
                framed = replace(context, x=x, y=y, width=side, height=side, angle_deg=0.0)
                self.enqueue_export_context(face.name, kinds, framed)
            except Exception as exc:
                get_logger().exception("reframing %s after %s failed", face.name, name)
                self.journal.log(
                    "FRAMING",
                    "resize_failed",
                    image=face.name,
                    level="error",
                    details={"message": str(exc), "caused_by": name},
                    result="error",
                )
                events.append(
                    WarningEvent(code="E-06", details={"name": face.name, "reason": str(exc)})
                )
        return events

    def reset_number_sides(self) -> None:
        """Forgets the sides read from the journal (after frames were rewritten elsewhere)."""
        self._idno_sides = None

    def set_last_frame(self, x: int, y: int, side: int, image_size: tuple[int, int]) -> None:
        """Makes `(x, y, side)` the frame proposed for the next image (`master`)."""
        x, y, side = clamp_square(x, y, side, image_size)
        self.state.last_frame = to_fractions(x, y, side, image_size)
        self._persist_state()

    # --- name conflict -----------------------------------------------------

    def resolve_conflict(self, option: int, *, new_name: str | None = None) -> list[SessionEvent]:
        """Resolves a pending name conflict (inline panel, not a popup)."""
        conflict = self._conflict
        if conflict is None:
            raise ValueError("no pending name conflict")

        if option == 1:
            events = self._resolve_conflict_rename_incoming(conflict, new_name)
        elif option == 2:
            events = self._resolve_conflict_replace_existing(conflict)
        elif option == 3:
            events = self._resolve_conflict_rename_existing(conflict, new_name)
        else:
            raise ValueError(f"invalid conflict resolution option: {option!r}")

        self._conflict = None
        return events

    def _resolve_conflict_rename_incoming(
        self, conflict: _PendingConflict, new_name: str | None
    ) -> list[SessionEvent]:
        """Option 1: renames the incoming file.

        The conflicting row (`conflict.name`) stays `todo`, untouched, for a
        later capture — unless `target` happens to be a real pending row
        itself (e.g. the "use next free name" suggestion in the GUI), in
        which case it's consumed like a normal ingestion (row marked, cursor
        advanced past it) rather than left dangling as an off-list name.
        """
        target = new_name or f"{conflict.name}_BIS"
        validate_name(target, max_name_length=self._max_name_length)
        if self._find_conflicting_path(target) is not None:
            raise ValueError(msg("msg.session.name_in_use", name=target))

        self.journal.log(
            "NAMING",
            "conflict_resolved",
            details={"option": 1, "old": conflict.name, "new": target},
        )
        events: list[SessionEvent] = [NameConflictResolved(option=1, old=conflict.name, new=target)]
        target_row = self.inventory.row(target)
        if target_row is not None and target_row[STATUS_COLUMN] == "todo":
            self.inventory.go_to_name(target)
            events.extend(self._ingest_one(conflict.path, target, csv_row=target))
        else:
            events.extend(self._ingest_one(conflict.path, target, csv_row=None))
        return events

    def resolve_exhaustion(self, new_name: str) -> list[SessionEvent]:
        """Assigns an explicit name to the RAW file stuck waiting for
        ingestion because the inventory ran out of `todo` rows (E-12) —
        the capture screen opens its name-entry field automatically the
        moment that happens, the operator types a name on the spot instead
        of having to add a row to the CSV and wait for the next pump to
        pick it up. Ingested off-list (`csv_row=None`), same fallback
        `_resolve_conflict_rename_incoming` uses when the given name isn't
        itself a pending `todo` row: there's no CSV row here to consume in
        the first place, exhaustion means there wasn't one to begin with.

        Raises `ValueError` for an invalid or already-used name (same
        validation `resolve_conflict` applies) rather than silently
        ignoring it — the caller (the GUI's submit handler) is expected to
        catch it and let the operator correct the field, not lose the
        image still waiting in `_pending_ingest`.
        """
        if not self._pending_ingest:
            raise ValueError("no image waiting for a name")
        validate_name(new_name, max_name_length=self._max_name_length)
        if self._find_conflicting_path(new_name) is not None:
            raise ValueError(msg("msg.session.name_in_use", name=new_name))
        source_path = self._pending_ingest.popleft()
        self.journal.log(
            "NAMING", "exhaustion_resolved", image=new_name, details={"name": new_name}
        )
        return self._ingest_one(source_path, new_name, csv_row=None)

    def _resolve_conflict_replace_existing(self, conflict: _PendingConflict) -> list[SessionEvent]:
        backup_files = self._backup_matching_files(conflict.name)
        details: dict[str, object] = {
            "option": 2,
            "old": conflict.name,
            "new": conflict.name,
            "backup_files": backup_files,
        }
        if self._forget_positive_override(conflict.name):
            details["print_override_dropped"] = True

        self.journal.log("NAMING", "conflict_resolved", details=details)
        events: list[SessionEvent] = [
            NameConflictResolved(option=2, old=conflict.name, new=conflict.name)
        ]
        events.extend(self._ingest_one(conflict.path, conflict.name, csv_row=conflict.name))
        return events

    def _resolve_conflict_rename_existing(
        self, conflict: _PendingConflict, new_name: str | None
    ) -> list[SessionEvent]:
        """Option 3: the existing file is renamed... into `BACKUP/`.

        A file in `RAW/` is never modified or renamed in place: only moves
        to `REJECTED/`/`BACKUP/` are legitimate. The `<NAME>_OLD` name
        becomes the file's name once it lands in `BACKUP/`.
        """
        target = new_name or f"{conflict.name}_OLD"
        validate_name(target, max_name_length=self._max_name_length)
        if self._find_conflicting_path(target) is not None:
            raise ValueError(msg("msg.session.name_in_use", name=target))

        backup_files = self._backup_matching_files(conflict.name, destination_name=target)
        details: dict[str, object] = {
            "option": 3,
            "old": conflict.name,
            "new": target,
            "backup_files": backup_files,
        }
        if self._forget_positive_override(conflict.name):
            details["print_override_dropped"] = True

        self.journal.log("NAMING", "conflict_resolved", details=details)
        events: list[SessionEvent] = [NameConflictResolved(option=3, old=conflict.name, new=target)]
        events.extend(self._ingest_one(conflict.path, conflict.name, csv_row=conflict.name))
        return events

    # --- naming by idno ----------------------------------------------------

    @property
    def naming_by_idno(self) -> bool:
        """True when images are named from the idno of a label (no CSV)."""
        return self._by_idno

    def _require_idno_source(self) -> None:
        if not self._by_idno:
            raise ValueError("this campaign is not named by idno")

    def _internal_failure(
        self, action: str, exc: Exception, *, key: str | None = None, **details: object
    ) -> list[SessionEvent]:
        """An unexpected exception, survived: logged once per `key`, shown in the banner.

        Always called from an `except` block (the technical log keeps the traceback).
        A disk trouble and a file of a newer version are named as such.
        """
        code, shown = _CODE_INTERNAL, {"action": action, **details}
        if isinstance(exc, SchemaTooNewError):
            code, key = _CODE_NEWER_BOOK, ""
            action = "book_newer"
        elif isinstance(exc, OSError) and not isinstance(exc, FileExistsError):
            code = _CODE_DISK
            path = exc.filename
            shown["folder"] = str(Path(path).parent if path else self.paths.root)
            shown["error"] = exc.strerror or str(exc)
            if action in _RETRIED_ACTIONS:  # the others keep their banner until dismissed
                self._disk_failures.add(action)
        marker = f"{action}:{key if key is not None else ''}"
        if key is None or marker not in self._pump_failures_notified:
            self._pump_failures_notified.add(marker)
            get_logger().exception("session: %s raised unexpectedly", action)
            try:
                self.journal.log(
                    "SYSTEM",
                    "error",
                    level="error",
                    details={
                        "code": code,
                        "action": action,
                        "error": f"{type(exc).__name__}: {exc}",
                        **details,
                    },
                    result="error",
                )
            except OSError:  # the journal may be what failed: the banner still tells
                get_logger().exception("session: %s not journaled", action)
        return [WarningEvent(code=code, details=shown)]

    @property
    def disk_trouble(self) -> bool:
        """True while an action a disk trouble holds up has not succeeded."""
        return bool(self._disk_failures)

    def _disk_failure_over(self, action: str) -> list[SessionEvent]:
        """`action` succeeded: a later failure is told again, and the banner of a
        disk trouble goes with the last of them."""
        if action not in self._disk_failures:
            return []
        self._disk_failures.discard(action)
        self._pump_failures_notified = {
            m for m in self._pump_failures_notified if not m.startswith(f"{action}:")
        }
        if self._disk_failures:
            return []
        return [WarningCleared(code=_CODE_DISK, actions=_RETRIED_ACTIONS)]

    def _taken_names(self) -> set[str]:
        """Names used by a file in RAW/TIFF/JPEG_* or by an inventory row.

        Names whose files sit in `REJECTED/` or `BACKUP/` are free. The positive
        JPEG counts under its own name, without the positive suffix.
        """
        suffix = self.campaign.exports.jpeg_positive.suffix
        column = self.inventory.name_column
        taken = {row[column] for row in self.inventory.rows}
        for attr in ("raw_dir", "tiff_dir", "jpeg_master_dir", "jpeg_positive_dir"):
            for entry in self.fs.list_dir(getattr(self.paths, attr)):
                taken.add(entry.stem)
                if attr == "jpeg_positive_dir" and suffix and entry.stem.endswith(suffix):
                    taken.add(entry.stem[: -len(suffix)])
        return taken

    def _name_for(self, idno: str, *, chart: bool, taken: set[str]) -> str:
        """Name the next file of `idno` gets (`NamingError` when none can be built)."""
        naming = self.campaign.naming
        transforms = naming.build_transforms()
        rules = NameRules(max_name_length=self._max_name_length)
        if chart:
            return chart_name(naming.build_chart_template(), transforms, rules, idno, taken)
        return first_free_name(naming.build_template(), transforms, rules, idno, taken)

    @staticmethod
    def _refusal_reason(exc: NamingError) -> str:
        if isinstance(exc, NameValidationError):
            problems = tuple(
                msg("msg.naming.problem_with_code", message=p.message, code=p.code)
                for p in exc.problems
            )
            return msg("msg.naming.invalid_reasons", reasons=problems)
        return exc.reason

    def _name_refused(self, idno: str, exc: NamingError, key: str | None = None) -> WarningEvent:
        """E-28: journaled (once per file when `key` is given), returned for the banner."""
        reason = self._refusal_reason(exc)
        marker = (key, "E-28", reason) if key is not None else None
        if marker is None or marker not in self._waiting_notified:
            if marker is not None:
                self._waiting_notified.add(marker)
            problems = (
                [p.code for p in exc.problems]
                if isinstance(exc, NameValidationError)
                else [exc.code]
            )
            self.journal.log(
                "NAMING",
                "name_refused",
                level="warn",
                details={
                    "idno": idno,
                    "name": getattr(exc, "name", ""),
                    "problems": problems,
                    **({"file": key} if key is not None else {}),
                },
            )
            self.journal.log(
                "SYSTEM",
                "error",
                level="warn",
                details={"code": "E-28", "idno": idno, "message": reason},
            )
        return WarningEvent(code="E-28", details={"idno": idno, "reason": reason})

    def _waiting_for_idno(self, file: str) -> list[SessionEvent]:
        """E-27: the file stays in the watched folder; journaled once per file."""
        marker = (file, "E-27", "")
        if marker not in self._waiting_notified:
            self._waiting_notified.add(marker)
            self.journal.log("NAMING", "waiting_idno", level="warn", details={"file": file})
            self.journal.log(
                "SYSTEM", "error", level="warn", details={"code": "E-27", "file": file}
            )
        return [WarningEvent(code="E-27", details={"file": file})]

    def _mark_for(self, path: Path) -> tuple[dict[str, object], list[SessionEvent]]:
        """The `file_marks` entry of a watched-folder file, created at its detection.

        Freezes the current idno and the armed chart (consumed here) with the file.
        """
        marks = self.state.file_marks
        mark = marks.get(path.name)
        events: list[SessionEvent] = []
        if mark is None:
            armed = self.state.chart_armed
            mark = {"idno": self.state.current_idno, "chart": armed}
            if self.book is not None:
                self.book.bind(path, mark)
            marks[path.name] = mark
            if armed:
                self.state.chart_armed = False
                self.journal.log(
                    "NAMING", "chart_armed", details={"armed": False, "file": path.name}
                )
                events.append(ChartArmedChanged(armed=False))
            self._persist_state()
        return mark, events

    def _freeze_detected(self, path: Path) -> list[SessionEvent]:
        try:
            return self._mark_for(path)[1]
        except Exception as exc:
            return self._internal_failure("detect", exc, key=path.name, file=path.name)

    def _idno_ingest_step(
        self,
        deadline: float | None,
        before_finalize_current: Callable[[], None] | None,
    ) -> tuple[list[SessionEvent], bool]:
        """Ingests the file at the head of the queue under its idno name.

        Returns the events and whether the queue is blocked (the head waits for an
        idno or a buildable name, or an unexpected failure): the file stays where it
        is, nothing is moved.
        """
        source_path = self._pending_ingest[0]
        file = source_path.name
        try:
            mark, events = self._mark_for(source_path)
            if not mark.get("idno") and self.state.current_idno:
                mark["idno"] = self.state.current_idno
            idno = str(mark.get("idno") or "")
            chart = bool(mark.get("chart"))
            if not idno:
                return events + self._waiting_for_idno(file), True
            if self.book is not None:
                stored, blocked = self.book.ingest(
                    source_path,
                    mark,
                    deadline=deadline,
                    before_finalize_current=before_finalize_current,
                )
                if not blocked:
                    self._waiting_notified = {m for m in self._waiting_notified if m[0] != file}
                    stored += self._disk_failure_over("ingest")
                return events + stored, blocked
            try:
                name = self._name_for(idno, chart=chart, taken=self._taken_names())
            except NamingError as exc:
                return [*events, self._name_refused(idno, exc, file)], True
            if self._find_conflicting_path(name) is not None:
                clash = NamingError(f"Name already used: {name}", code="duplicate")
                return [*events, self._name_refused(idno, clash, file)], True
            events.extend(
                self._ingest_one(
                    source_path,
                    name,
                    csv_row=None,
                    deadline=deadline,
                    before_finalize_current=before_finalize_current,
                    assignment=IdnoAssignment(idno, chart),
                )
            )
            self._pending_ingest.popleft()
            self._waiting_notified = {m for m in self._waiting_notified if m[0] != file}
            return events + self._disk_failure_over("ingest"), False
        except Exception as exc:
            if isinstance(exc, OSError) and (problem := self._storage_problem()) is not None:
                return self._enter_critical(problem[0], details=problem[1]), True
            self._delay_next_try()
            failure = self._internal_failure("ingest", exc, key=file, file=file)
            if not self.fs.exists(source_path):  # moved before the failure: nothing left to retry
                self._pending_ingest.popleft()
                return failure + self.sweep_unfinished_copies(), False
            return failure, True

    @_idno_guarded("set_idno")
    def set_idno(
        self,
        text: str,
        *,
        via: str = "click",
        chars: int | None = None,
        duration_ms: int | None = None,
    ) -> list[SessionEvent]:
        """Validates and adopts an idno typed or scanned (Enter in the idno field).

        Empty text: no effect. The current idno again: `IdnoConfirmed` (double reading).
        A name that cannot be built (E-28) refuses the idno: nothing changes and the
        returned events carry the warning. Warnings A-10 (idno already photographed),
        A-11 (same name base as another idno) and A-12 (outside `idno_pattern`)
        accompany an accepted idno. Files waiting without an idno receive it.
        `via`, `chars` and `duration_ms` only feed the journal.
        """
        idno = normalize_idno(text)
        if not idno:
            return []
        previous = self.state.current_idno
        if idno == previous:
            self.journal.log("NAMING", "idno_confirmed", details={"idno": idno})
            return [IdnoConfirmed(idno=idno)]
        problem = idno_text_problem(idno)
        if problem is not None:
            return [self._name_refused(idno, NamingError(problem, code="idno"))]
        naming = self.campaign.naming
        taken = self._taken_names()
        try:
            next_name = self._name_for(idno, chart=False, taken=taken)
            if self.book is not None:
                self.book.check_idno(idno)
        except NamingError as exc:
            return [self._name_refused(idno, exc)]

        self.state.current_idno = idno
        for mark in self.state.file_marks.values():
            if not mark.get("idno"):
                mark["idno"] = idno
        self._persist_state()
        details: dict[str, object] = {
            "idno": idno,
            "previous": previous,
            "via": via,
            "chars": chars if chars is not None else len(text),
        }
        if duration_ms is not None:
            details["duration_ms"] = duration_ms
        self.journal.log("NAMING", "idno_set", details=details)
        events: list[SessionEvent] = [IdnoChanged(idno=idno, previous=previous)]
        if self.book is not None:
            self.book.idno_changed(previous)

        if naming.idno_pattern and re.fullmatch(naming.idno_pattern, idno) is None:
            self.journal.log(
                "SYSTEM", "error", level="warn", details={"code": "A-12", "idno": idno}
            )
            events.append(
                WarningEvent(code="A-12", details={"idno": idno, "pattern": naming.idno_pattern})
            )
        other = self._idno_with_same_base(idno)
        if other is not None:
            self.journal.log(
                "SYSTEM",
                "error",
                level="warn",
                details={"code": "A-11", "idno": idno, "other": other},
            )
            events.append(WarningEvent(code="A-11", details={"idno": idno, "other": other}))
        existing = [] if self.book is not None else self._series_names_of(idno, taken)
        if existing:
            self.journal.log(
                "NAMING",
                "idno_known",
                details={"idno": idno, "existing": existing, "next": next_name},
            )
            events.append(
                WarningEvent(
                    code="A-10",
                    details={"idno": idno, "n": len(existing), "next": next_name},
                )
            )
        return events

    def _series_names_of(self, idno: str, taken: set[str]) -> list[str]:
        """Names of the idno's series already there, chart excluded."""
        naming = self.campaign.naming
        base = name_base(idno, naming.build_transforms())
        return series_names(naming.build_template(), base, taken)

    def _idno_with_same_base(self, idno: str) -> str | None:
        """Another idno of the inventory that gives the same name base (A-11)."""
        transforms = self.campaign.naming.build_transforms()
        base = name_base(idno, transforms).casefold()
        for row in self.inventory.rows:
            other = row.get(IDNO_COLUMN, "")
            if other and other != idno and name_base(other, transforms).casefold() == base:
                return other
        return None

    def idno_status(self) -> IdnoStatus:
        """Current idno, the name the next file would get and what waits for an idno."""
        self._require_idno_source()
        idno = self.state.current_idno
        waiting = tuple(p.name for p in self._pending_ingest) + tuple(
            Path(p).name for p in self.state.pause_queue
        )
        next_name: str | None = None
        problem: str | None = None
        existing: tuple[str, ...] = ()
        try:
            if idno:
                taken = self._taken_names()
                try:
                    next_name = self._name_for(idno, chart=False, taken=taken)
                except NamingError as exc:
                    problem = self._refusal_reason(exc)
                existing = tuple(self._series_names_of(idno, taken))
                if self.book is not None:
                    next_name, existing = self.book.next_name(), ()
        except Exception:
            get_logger().exception("idno naming: idno_status raised unexpectedly")
            problem = msg("msg.internal_error")
        without = 0 if idno else len(waiting)
        return IdnoStatus(
            idno=idno,
            next_name=next_name,
            problem=problem,
            existing=existing,
            chart_armed=self.state.chart_armed,
            waiting_files=waiting,
            files_without_idno=without,
        )

    @_idno_guarded("chart_armed")
    def set_chart_armed(self, armed: bool) -> list[SessionEvent]:
        """Arms (or disarms) the colour-chart photo: the next detected file is the chart."""
        if self.state.chart_armed == armed:
            return []
        self.state.chart_armed = armed
        self._persist_state()
        self.journal.log("NAMING", "chart_armed", details={"armed": armed})
        return [ChartArmedChanged(armed=armed)]

    # --- restart at 001 (idno) ----------------------------------------------

    def _series_of(self, idno: str, taken: set[str]) -> list[str]:
        """Every name of the idno's series: inventory rows of the idno, series names on
        disk, and its chart name when it exists."""
        naming = self.campaign.naming
        transforms = naming.build_transforms()
        found = {
            row[self.inventory.name_column]
            for row in self.inventory.rows
            if row.get(IDNO_COLUMN, "") == idno
        }
        found.update(self._series_names_of(idno, taken))
        try:
            chart = render(
                naming.build_chart_template(),
                NamingContext(values={"idno": idno}),
                transforms=transforms,
            ).name
        except NamingError:
            chart = ""
        if chart:
            found.update(n for n in taken if fold_name(n) == fold_name(chart))
        return sorted(found)

    def _reset_refusal(self, idno: str, names: list[str]) -> str | None:
        """Why the series cannot be restarted now (E-30), or `None`."""
        if not idno:
            return msg("msg.reset.no_idno")
        if not names:
            return msg("msg.reset.no_image")
        folded = {fold_name(n) for n in names}
        current = self.state.current_image
        if (
            current is not None
            and current.state == "IN_REVIEW"
            and fold_name(current.assigned_name) in folded
        ):
            return msg("msg.reset.under_review")
        waiting = [p.name for p in self._pending_ingest] + [
            Path(p).name for p in self.state.pause_queue
        ]
        for file in waiting:
            mark_idno = str((self.state.file_marks.get(file) or {}).get("idno") or "")
            if mark_idno in ("", idno):
                return msg("msg.reset.file_waiting")
        busy = {fold_name(e.name) for e in self.export_queue.to_state_entries()}
        busy |= {fold_name(n) for n in self._export_tracker.awaiting()}
        busy |= {fold_name(e.assigned_name) for e in self.state.held_exports}
        if folded & busy:
            return msg("msg.reset.exports_pending")
        return None

    def series_reset_blocker(self) -> str | None:
        """Why restarting the current idno would be refused now (E-30), or `None`.

        Read-only: nothing is journaled. Lets the screen tell when a refusal has ended."""
        self._require_idno_source()
        idno = self.state.current_idno
        names = self._series_of(idno, self._taken_names()) if idno else []
        return self._reset_refusal(idno, names)

    def _refuse_reset(self, idno: str, reason: str) -> list[SessionEvent]:
        self.journal.log(
            "NAMING",
            "series_reset",
            level="warn",
            details={"phase": "refused", "idno": idno, "reason": reason},
        )
        self.journal.log(
            "SYSTEM",
            "error",
            level="warn",
            details={"code": "E-30", "idno": idno, "message": reason},
        )
        return [WarningEvent(code="E-30", details={"idno": idno, "reason": reason})]

    @_idno_guarded("series_reset")
    def request_series_reset(self, now: float | None = None) -> list[SessionEvent]:
        """First step of "Restart at 001" for the current idno: nothing moves yet.

        Refused with E-30 while the image under review, a waiting file or an export
        belongs to the series. Otherwise `SeriesResetRequested` (the banner asks for
        confirmation); the request expires after `SERIES_RESET_CONFIRM_TIMEOUT_S`.
        `now`: monotonic clock, injectable for tests.
        """
        idno = self.state.current_idno
        names = self._series_of(idno, self._taken_names()) if idno else []
        reason = self._reset_refusal(idno, names)
        if reason is not None:
            self._reset_request = None
            return self._refuse_reset(idno, reason)
        clock = time.monotonic() if now is None else now
        self._reset_request = _SeriesResetRequest(idno, clock + SERIES_RESET_CONFIRM_TIMEOUT_S)
        return [
            SeriesResetRequested(
                idno=idno, count=len(names), expires_in_s=SERIES_RESET_CONFIRM_TIMEOUT_S
            )
        ]

    def cancel_series_reset(self) -> None:
        """Drops a pending restart request (Cancel button)."""
        self._reset_request = None

    @_idno_guarded("series_reset")
    def confirm_series_reset(self, now: float | None = None) -> list[SessionEvent]:
        """Second step: moves the whole series of the current idno to `BACKUP/`.

        Nothing happens without a live request for the current idno
        (`SeriesResetExpired`). Conditions are checked again (E-30).
        """
        request, self._reset_request = self._reset_request, None
        if request is None:
            return []
        clock = time.monotonic() if now is None else now
        idno = self.state.current_idno
        if clock > request.expires_at or request.idno != idno:
            return [SeriesResetExpired(idno=request.idno)]
        names = self._series_of(idno, self._taken_names())
        reason = self._reset_refusal(idno, names)
        if reason is not None:
            return self._refuse_reset(idno, reason)
        return self._perform_series_reset(idno, names)

    def _perform_series_reset(self, idno: str, names: list[str]) -> list[SessionEvent]:
        """Order that keeps a crash safe: per name, the inventory row goes (and the
        inventory is saved) before its files move, so no `done` row is left without
        its RAW. Files not moved by an interruption keep their name and show up again
        as the series; repeating the action finishes the job."""
        self.journal.log(
            "NAMING", "series_reset", details={"phase": "start", "idno": idno, "names": names}
        )
        events: list[SessionEvent] = []
        moved_names: list[str] = []
        moved_files = 0
        self._assembly.drop(idno, "series_reset")
        try:
            for name in names:
                self._remove_inventory_row(name, cause="series_reset", save_events=events)
                files = self._backup_matching_files(name)
                self._forget_positive_override(name)
                if self.book is not None:
                    self.book.removed(name)
                self.journal.log(
                    "NAMING",
                    "series_reset",
                    image=name,
                    details={"phase": "moved", "idno": idno, "name": name, "files": files},
                )
                moved_names.append(name)
                moved_files += len(files)
        except Exception as exc:
            get_logger().exception("idno naming: series restart interrupted")
            self.journal.log(
                "SYSTEM",
                "error",
                level="error",
                details={
                    "code": "E-29",
                    "idno": idno,
                    "moved": len(moved_names),
                    "total": len(names),
                    "error": f"{type(exc).__name__}: {exc}",
                },
                result="error",
            )
            self._persist_state()
            events.append(
                WarningEvent(
                    code="E-29",
                    details={"idno": idno, "n": len(moved_names), "m": len(names)},
                )
            )
            return events

        gone = {fold_name(n) for n in names}
        self._session_history = [e for e in self._session_history if fold_name(e.name) not in gone]
        for name in names:
            self._export_tracker.release(name)
        self.journal.log(
            "NAMING",
            "series_reset",
            details={"phase": "done", "idno": idno, "names": names, "files": moved_files},
        )
        self._persist_state()
        events.append(SeriesResetDone(idno=idno, names=tuple(names), files=moved_files))
        return events

    def _remove_inventory_row(
        self, name: str, *, cause: str, save_events: list[SessionEvent] | None = None
    ) -> bool:
        """Removes the row of `name` (idno campaigns: reject, restart, rename conflict).

        With `save_events`, the inventory is saved right away; if it cannot be
        (modified by another program), the row is put back and an error is raised so
        that nothing else moves.
        """
        row = self.inventory.row(name)
        if row is None:
            return False
        index = self.inventory.rows.index(row)
        self.inventory.remove_row(name)
        self.state.csv_cursor = self.inventory.cursor
        if save_events is not None:
            # A write that ends a suspension returns an event too: only the
            # suspension itself means the file does not have the removal.
            save_events.extend(self._save_inventory())
            if self._csv_write_suspended:
                self.inventory.rows.insert(index, row)
                self.state.unwritten_rows = self.inventory.unwritten_rows()
                raise OSError("inventory.csv could not be saved")
        self.journal.log("CSV", "row_removed", image=name, details={"name": name, "cause": cause})
        return True

    def _forget_positive_override(self, name: str) -> bool:
        """Drops a manual print override: it belonged to the image that left the name.

        Returns True when an override existed and was dropped."""
        if name in load_positive_overrides(self.paths, self.fs):
            write_positive_override(self.paths, self.fs, name, None)
            return True
        return False

    def _move_positive_override(self, old_name: str, new_name: str) -> bool:
        """Moves a manual print override with its image to its new name, so the next
        image taking `old_name` does not inherit it. Written under the new name before
        the old one is dropped: an interruption leaves a duplicate, never a loss."""
        override = load_positive_overrides(self.paths, self.fs).get(old_name)
        if override is None:
            return False
        write_positive_override(self.paths, self.fs, new_name, override)
        write_positive_override(self.paths, self.fs, old_name, None)
        return True

    # --- pause -----------------------------------------------------------------

    def pause(self) -> None:
        self.paused = True
        self.state.mode = "pause"
        self._persist_state()

    def resume(self) -> list[SessionEvent]:
        self.paused = False
        self.state.mode = "capture"
        for raw_path in self.state.pause_queue:
            self._pending_ingest.append(Path(raw_path))
        self.state.pause_queue = []
        self._ingest_retry_at = 0.0
        events = self._drain_pending_ingest(self._new_deadline())
        self._persist_state()
        return events

    def _resume_if_correction_auto_paused(self) -> list[SessionEvent]:
        """Lifts a `reopen_for_correction`-induced pause once its slot closes."""
        if not self._correction_auto_paused:
            return []
        self._correction_auto_paused = False
        return self.resume()

    # --- self-monitoring (disk space / folder accessibility) -------------------

    def _check_autosurveillance(
        self, now: float, before_finalize_current: Callable[[], None] | None = None
    ) -> list[SessionEvent]:
        """Checks folder accessibility + free disk space, every 10 s during capture.

        While suspended the check is closer, and processing resumes by itself once
        the cause is gone.
        """
        suspended = self._suspended_code is not None
        interval = _SUSPENDED_CHECK_INTERVAL_S if suspended else _AUTOSURVEILLANCE_INTERVAL_S
        if (
            self._last_autosurveillance_check is not None
            and now - self._last_autosurveillance_check < interval
        ):
            return []
        self._last_autosurveillance_check = now

        problem = self._storage_problem()
        if problem is not None:
            return self._enter_critical(problem[0], details=problem[1])
        free_gb = self._safe_free_space_gb(self.paths.root)
        if free_gb is None:
            return []
        if suspended:
            return self.resume_from_critical(before_finalize_current=before_finalize_current)
        if free_gb < self._disk_warn_gb:
            return self._warn_disk_space(free_gb)
        return []

    def _storage_problem(self) -> tuple[str, dict[str, object]] | None:
        """The code and details of whatever keeps images from being stored, if anything."""
        for folder in (self.paths.root, self.paths.raw_dir):
            if not self._probe_accessible(folder):
                return "E-02", {"folder": str(folder)}
        if not self._probe_accessible(self.monitor.folder):
            return "E-07", {"folder": str(self.monitor.folder)}
        free_gb = self._safe_free_space_gb(self.paths.root)
        if free_gb is not None and free_gb < self._disk_critical_gb:
            return "E-01", {"free_gb": free_gb}
        return None

    def check_folders(self) -> list[SessionEvent] | None:
        """To show before an operator action that moves files: None when every folder
        answers, else what is out of reach, and nothing should be moved."""
        problem = self._storage_problem()
        if problem is None or problem[0] not in _FOLDER_CODES:
            return None
        code, details = problem
        return self._enter_critical(code, details=details) or [
            CriticalError(code=code, details=details)
        ]

    def _probe_accessible(self, folder: Path) -> bool:
        try:
            self.fs.touch_and_remove(folder / ".scanassistant_probe")
        except OSError:
            return False
        return True

    def _safe_free_space_gb(self, path: Path) -> float | None:
        try:
            return self.fs.free_space_gb(path)
        except OSError:
            return None

    def _safe_mtime(self, path: Path) -> float | None:
        try:
            return self.fs.stat(path).mtime
        except OSError:
            return None

    def _enter_critical(
        self, code: str, *, details: dict[str, object] | None = None
    ) -> list[SessionEvent]:
        if self._suspended_code == code:
            return []  # already flagged, don't spam on every tick
        self._suspended_code = code
        payload = details or {}
        self.journal.log(
            "SYSTEM", "error", level="error", details={"code": code, **payload}, result="error"
        )
        return [CriticalError(code=code, details=payload)]

    def _warn_disk_space(self, free_gb: float) -> list[SessionEvent]:
        if self._disk_warned:
            return []
        self._disk_warned = True
        self.journal.log(
            "SYSTEM", "error", level="warn", details={"code": "E-01", "free_gb": free_gb}
        )
        return [WarningEvent(code="E-01", details={"free_gb": free_gb})]

    def resume_from_critical(
        self, *, before_finalize_current: Callable[[], None] | None = None
    ) -> list[SessionEvent]:
        """Resumes from a critical suspension (disk space / folder accessibility)."""
        if self._suspended_code is None:
            return []
        code = self._suspended_code
        self._suspended_code = None
        self._disk_warned = False
        self._last_autosurveillance_check = None  # re-check immediately on the next pump()
        self.journal.log("SYSTEM", "resumed", details={"code": code})
        self._ingest_retry_at = 0.0
        events: list[SessionEvent] = [CriticalResolved(code=code)]
        deadline = self._new_deadline()
        if not self.paused:
            for raw_path in self.state.pause_queue:
                self._pending_ingest.append(Path(raw_path))
            self.state.pause_queue = []
            events.extend(
                self._drain_pending_ingest(
                    deadline, before_finalize_current=before_finalize_current
                )
            )
        if self._suspended_code is None:
            events.extend(self._drain_exports(deadline))
        self._persist_state()
        return events

    # --- inventory: writes + external modification detection -------------------

    def _save_inventory(self) -> list[SessionEvent]:
        """Writes `inventory.csv`, detecting any external modification first."""
        current_mtime = self._safe_mtime(self.paths.inventory_csv)
        known_mtime = self.inventory.file_mtime
        changed = current_mtime is not None and known_mtime not in (None, current_mtime)
        events: list[SessionEvent] = []
        if self._csv_write_suspended:
            if changed or current_mtime is None:
                self.state.unwritten_rows = self.inventory.unwritten_rows()
                self._inventory_unsaved = False  # said by its own banner
                return []  # writes stay suspended until resolved (reload / overwrite)
            # The list has since been read again from that file, or the file it
            # was read from is back.
            self._csv_write_suspended = False
            cause = "file_restored" if known_mtime == self._suspended_mtime else "reload"
            self.journal.log("SYSTEM", "resumed", details={"code": "E-13", "cause": cause})
            events.append(CriticalResolved(code="E-13"))
        elif changed:
            self._csv_write_suspended = True
            self._suspended_mtime = known_mtime
            self.state.unwritten_rows = self.inventory.unwritten_rows()
            self.journal.log(
                "SYSTEM", "error", level="error", details={"code": "E-13"}, result="error"
            )
            return [CriticalError(code="E-13")]
        try:
            self.inventory.save(self.paths.inventory_csv)
        except OSError:
            if not self._inventory_unsaved:
                get_logger().exception("inventory not written, kept in memory")
            self._inventory_unsaved = True
            self._last_autosurveillance_check = None  # find out why at once
            self.state.unwritten_rows = self.inventory.unwritten_rows()
            return events
        self._inventory_unsaved = False
        self.state.unwritten_rows = {}
        return events

    def force_overwrite_inventory(self) -> list[SessionEvent]:
        """Overwrites the external modification with the app's own state.

        The externally modified file is first copied to `BACKUP/`; if that copy
        fails, nothing is overwritten and the suspension stays.
        """
        if not self._csv_write_suspended:
            return []
        try:
            backup = backup_inventory(self.paths, self.fs, now=self._now_wall.now())
        except OSError as exc:
            get_logger().exception("E-13: could not back up the modified inventory")
            self.journal.log(
                "SYSTEM",
                "error",
                level="error",
                details={"code": "E-13", "backup_failed": str(exc)},
                result="error",
            )
            return [CriticalError(code="E-13")]
        self._csv_write_suspended = False
        self.inventory.save(self.paths.inventory_csv)
        self.state.unwritten_rows = {}
        self._persist_state()
        self.journal.log("SYSTEM", "resumed", details={"code": "E-13", "backup": backup.name})
        return [CriticalResolved(code="E-13")]

    # --- session history (correction side panel) --------------------------

    def _record_session_history(self, current: CurrentImageState) -> None:
        """Snapshots a just-validated image, updating its earlier entry in
        place if there is one — a correction re-finalizing an image already
        in history must not bump it to the newest slot, or the panel's
        chronological order breaks the moment the operator fixes anything
        but the very last capture."""
        name = current.assigned_name
        entry = SessionHistoryEntry(
            name=name,
            source_file=current.source_file,
            extension=current.extension,
            rotation_deg=current.rotation_deg,
            framing=replace(current.framing),
        )
        for i, existing in enumerate(self._session_history):
            if existing.name == name:
                self._session_history[i] = entry
                return
        self._session_history.append(entry)

    def session_history(self) -> list[SessionHistoryEntry]:
        """Images finalized during this run, oldest first (history side panel)."""
        return list(self._session_history)

    def reopen_for_correction(self, name: str) -> list[SessionEvent]:
        """Reopens a finalized image from this session's history for correction.

        For catching a mistake (wrong rotation, bad crop) right after making
        it: doesn't change the CSV status (still `done`) or the image's
        position in the inventory — `validate_current()` re-finalizes it
        normally once the correction is confirmed. Pauses capture as a side
        effect so an incoming file can't collide with the reopened slot;
        `validate_current()`/`reject_current()` lift that pause again once
        the slot closes, provided the operator wasn't already paused before
        reopening (in which case it's their call to resume, not ours).
        """
        if self.state.current_image is not None:
            raise IllegalTransitionError(self.state.current_image.state, "reopen_for_correction")
        entry = next((e for e in self._session_history if e.name == name), None)
        if entry is None:
            raise ValueError(msg("msg.session.not_in_history", name=name))
        raw_path = self.paths.raw_dir / f"{entry.name}{entry.extension}"
        if not self.fs.exists(raw_path):
            raise ValueError(msg("msg.session.raw_missing", name=name))

        self._assembly.drop_of(name, "reopened")
        if not self.paused:
            self.pause()
            self._correction_auto_paused = True

        held = self.held_export(entry.name)
        if held is not None:
            # Taken back before its frame was found: validating it again decides.
            self._unhold(held)
            self._export_tracker.release(entry.name)
            self.expect_frame(entry.name)
        elif entry.framing.width <= 0:
            self.give_up_frame(entry.name)  # already saved without its frame
        self.state.current_image = CurrentImageState(
            assigned_name=entry.name,
            source_file=entry.source_file,
            extension=entry.extension,
            state="IN_REVIEW",
            rotation_deg=entry.rotation_deg,
            framing=replace(entry.framing),
            # `SessionHistoryEntry` never carries this — reconstructed from
            # the journal instead, so a reopened image shows the same crop
            # the operator last saw, instead of silently resetting to
            # "deferred" (unset).
            content_framing=reconstruct_content_framing_state(self.paths, self.fs, name),
        )
        self.journal.log("CAPTURE", "reopened_for_correction", image=name)
        self._persist_state()
        return [ImageStateChanged(name=name, previous="COMPLETED", new="IN_REVIEW")]

    # --- navigation --------------------------------------------------------

    def go_to_previous_name(self) -> bool:
        moved = self.inventory.go_to_previous_todo()
        self._save_cursor()
        return moved

    def go_to_next_name(self) -> bool:
        moved = self.inventory.go_to_next_todo()
        self._save_cursor()
        return moved

    def go_to_name(self, name: str) -> None:
        self.inventory.go_to_name(name)
        self._save_cursor()

    def _save_cursor(self) -> None:
        """A cursor placed by the operator is found there again at the next opening."""
        self.state.csv_cursor = self.inventory.cursor
        try:
            self._persist_state()
        except OSError as exc:
            get_logger().warning("cursor not saved", exc_info=True)
            try:
                self.journal.log(
                    "CSV",
                    "cursor_not_saved",
                    level="warn",
                    details={"error": str(exc)},
                    result="error",
                )
            except OSError:
                get_logger().warning("cursor: failure not journaled", exc_info=True)

    # --- startup / shutdown ------------------------------------------------

    def initial_scan(self, *, process: set[str] | None = None) -> list[SessionEvent]:
        """Initial scan: files already present in the watched folder at startup.

        `process`: file names (relative to the watched folder) to process
        normally; every other candidate is ignored by default.
        """
        process = process or set()
        events: list[SessionEvent] = self.sweep_unfinished_copies()
        events.extend(self._finish_interrupted_ingest())
        if self.book is not None:
            events.extend(self.book.recover())
        if self._csv_write_suspended:  # raised before anyone listened (crash recovery)
            events.append(CriticalError(code="E-13"))
        extensions = {e.lower() for e in self.campaign.capture.extensions}
        extra_ignored_suffixes = tuple(self.campaign.capture.extra_ignored_suffixes)
        candidates = [
            p
            for p in self.fs.list_dir(self.monitor.folder)
            if is_candidate_file(p, extensions, extra_ignored_suffixes=extra_ignored_suffixes)
        ]
        known_ignored = {f.name for f in self.state.ignored_files}
        to_seed: list[Path] = []

        for path in candidates:
            if path.name in known_ignored:
                continue
            if path.name in process or path.name in self.state.file_marks:
                # A marked file was detected before the last shutdown and never
                # ingested (waiting for an idno): it is processed, not ignored.
                to_seed.append(path)
                continue
            try:
                stat = self.fs.stat(path)
            except OSError:
                continue
            self.state.ignored_files.append(
                IgnoredFile(name=path.name, size=stat.size, mtime=stat.mtime, reason="initial_scan")
            )
            self.journal.log(
                "CAPTURE", "ignored", details={"reason": "initial_scan", "path": str(path)}
            )

        if to_seed:
            self.monitor.seed(to_seed)
        if self._by_idno and self.state.file_marks:
            present = {p.name for p in candidates}
            self.state.file_marks = {
                name: mark for name, mark in self.state.file_marks.items() if name in present
            }
        self._persist_state()
        return events

    def stop(
        self, *, wait_for_exports: bool = True, before_drain: Callable[[], None] | None = None
    ) -> list[SessionEvent]:
        """Exits capture mode / clean shutdown: finalizes the current image.

        `wait_for_exports=True` (default) fully drains the export queue,
        blocking (`deadline=None`), before leaving capture mode: unlike the
        periodic bounded drain in `pump()`, shutdown must wait for the queue
        to finish rather than abandon in-flight tasks. `wait_for_exports=False`
        (GUI-only: `processing.drain_on_exit`) still submits the whole
        backlog but returns immediately — safe because whatever is still in
        flight stays recorded in `state.export_queue` either way (`ExportQueue`
        tracks in-flight tasks) and is simply re-run from the untouched RAW
        on the next launch.
        """
        events = self.validate_current()
        if self.book is not None:
            self.book.drop_pending("stopped")
            events.extend(self.book.events())
        if self.book is not None:
            self.book.write_waiting()
        if before_drain is not None:
            before_drain()  # exports still held can be released, and waited for too
        # With a folder out of reach the tasks stay queued, rather than failing one by one.
        if self._suspended_code not in _FOLDER_CODES:
            events.extend(self._drain_exports(wait=wait_for_exports))
        self.state.mode = "preparation"
        self._persist_state()
        self.journal.flush()
        return events

    def wait_for_pending_exports(self) -> list[SessionEvent]:
        """Blocks until every export currently queued or in flight (either
        executor) has actually finished and been journaled/logged.

        `regenerate_positive`/`apply_manual_print_overrides`/etc. all submit through
        `_drain_exports` with a short, bounded deadline — by design, meant
        for a caller with its own periodic pump (`CaptureScreen`'s pump
        timer) that will collect the result on a *later* call, not this
        one. A caller with no periodic pump of its own (the positive
        calibration screen) has no later call coming — without this, a
        journal/state read immediately after one of those methods returns
        can silently see stale data (the regenerate is still running on the
        executor's own worker thread)."""
        events = self._drain_exports(deadline=None)
        self._persist_state()
        return events

    def shutdown_executors(self) -> None:
        """Releases both background executors' worker thread(s), if any —
        `self.export_executor` and, when configured, the print_engine
        finalize pool. Call after `stop()`."""
        if self._assembly.busy:
            # A view still running when the capture closes is journaled, not left unreported.
            self.export_executor.wait_idle()
            for task, result in self.export_executor.collect_completed():
                if isinstance(task, AssemblyTask):
                    self._assembly.finish(task, result)
        self.export_executor.shutdown()
        if self._positive_finalize_executor is not None:
            self._positive_finalize_executor.shutdown()

    @property
    def exports_suspended(self) -> bool:
        """A critical fault holds the export queue: nothing moves until resumed."""
        return self._suspended_code is not None

    def collect_export_progress(self) -> list[SessionEvent]:
        """Non-blocking check-in while waiting out a `stop(wait_for_exports=False)`.

        Collects whatever the background executor has finished since the
        last call (bookkeeping: journal, CSV status, `state.export_queue`)
        without submitting anything new or blocking — the backlog was
        already fully submitted by `stop()`. Persists the shrunk queue so a
        crash during the wait never re-does more than what's genuinely
        still in flight.
        """
        events = self._drain_exports(wait=False)
        self._persist_state()
        return events

    # --- introspection (used by the CLI) ------------------------------------

    @property
    def is_idle(self) -> bool:
        """True once no further processing can happen without a new event.

        Used by the CLI (`__main__.py`) to know when to stop automatically
        (CSV exhausted, nothing pending, no unresolved conflict).
        """
        return (
            not self._pending_ingest
            and self._conflict is None
            and self.state.current_image is None
            and (self._by_idno or self.inventory.is_exhausted())
        )

    # --- persistence -------------------------------------------------------

    def persist_state(self) -> None:
        """Writes `state.json` (public: used by `core.crash_recovery`)."""
        self._persist_state()

    def _record_export_queue(self) -> None:
        """Puts this session's queue into the campaign state.

        The state may be shared with another session of the same campaign (capture,
        and the screens used outside of it): the tasks this one never had are the
        other's, and stay recorded until it is done with them.
        """
        entries = self.export_queue.to_state_entries()
        own = {(entry.name, kind) for entry in entries for kind in entry.tasks}
        for entry in self.state.export_queue:
            others = [
                kind for kind in entry.tasks if (entry.name, kind) not in own | self._recorded_tasks
            ]
            if others:
                entries.append(ExportQueueEntry(name=entry.name, tasks=others))
        self._recorded_tasks = own
        self.state.export_queue = entries

    def _persist_state(self) -> None:
        with self._exports_lock:
            self._record_export_queue()
            self.state.cursor_row = self.inventory.cursor_context(self.state.csv_cursor)
            try:
                save_state(self.state, self.paths.state_json)
            except OSError:
                if not self._state_unsaved:
                    get_logger().exception("state not written, kept in memory")
                    self._last_autosurveillance_check = None  # find out why at once
                self._state_unsaved = True
            else:
                self._state_unsaved = False
