"""Capture screen.

Drives a `core.session.CaptureSession` through a `QTimer` loop (polling
mode). Preview extraction runs in a `PreviewWorker` (dedicated thread) to
never block the Qt thread.

Base shortcuts are centralized in `keyPressEvent` — a single handler,
not scattered `QShortcut` instances — so the context-priority rule
(text field > capture) stays verifiable in one place.
"""

from __future__ import annotations

import contextlib
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import shiboken6
from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent, QResizeEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QCompleter,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from scanassistant.camera.backend import CameraBackend, LiveViewFrame
from scanassistant.camera.backend import is_available as _is_camera_available
from scanassistant.camera.controller import CameraController
from scanassistant.camera.errors import CODE_CAPTURE_TIMEOUT as _CODE_CAPTURE_TIMEOUT
from scanassistant.camera.errors import CODE_LIVE_VIEW_FAILED as _CODE_LIVE_VIEW_FAILED
from scanassistant.camera.errors import CODE_NOT_DETECTED as _CODE_NOT_DETECTED
from scanassistant.camera.errors import CODE_NOT_RAW_ONLY as _CODE_NOT_RAW_ONLY
from scanassistant.camera.errors import CODE_USB_BUSY as _CODE_USB_BUSY
from scanassistant.camera.errors import CameraError
from scanassistant.camera.trace import CameraTrace
from scanassistant.config import CameraConfig, ThresholdsConfig
from scanassistant.core.crash_recovery import RecoveryReport, perform_crash_recovery
from scanassistant.core.errors import IllegalTransitionError, NameConflictError
from scanassistant.core.events import (
    ChartArmedChanged,
    CriticalError,
    CriticalResolved,
    IdnoChanged,
    IdnoConfirmed,
    ImageDetected,
    ImageErrored,
    ImageRejected,
    ImageStabilized,
    ImageStateChanged,
    NameConflictDetected,
    SeriesResetDone,
    SeriesResetExpired,
    SeriesResetRequested,
    SessionEvent,
    StabilizationTimedOut,
    WarningCleared,
)
from scanassistant.core.events import Warning as WarningEvent
from scanassistant.core.fs import FileSystem
from scanassistant.core.queue import (
    ExportExecutor,
    ExportRunner,
    InlineExportExecutor,
)
from scanassistant.core.session import CaptureSession, SessionHistoryEntry
from scanassistant.core.session_factory import (
    SessionSettings,
    build_export_runner,
    build_positive_pool,
    build_session,
)
from scanassistant.gui.errors import format_critical, format_warning
from scanassistant.gui.preview_worker import (
    DetectionSlots,
    PreviewResult,
    PreviewWorker,
    wait_for_running_workers,
)
from scanassistant.gui.screens.capture_idno import IdnoController, ScreenCalls
from scanassistant.gui.shortcuts import (
    CAPTURE,
    NAME_CONFLICT,
    matches,
    matches_shifted,
    merge_with_defaults,
)
from scanassistant.gui.widgets.histogram_widget import HistogramWidget
from scanassistant.gui.widgets.live_view_widget import LiveViewWidget
from scanassistant.gui.widgets.preview_area import PreviewArea
from scanassistant.i18n import display_key, format_number, localized, t
from scanassistant.imaging.coin_detect import CoinDetection
from scanassistant.imaging.decoders import default_decoder
from scanassistant.imaging.framing import (
    IMPOSSIBLE,
    ConfidenceComponents,
    FrameResult,
)
from scanassistant.imaging.geometry import FrameGeometry, apply_geometry
from scanassistant.imaging.highlights import HighlightStats
from scanassistant.imaging.preview import Preview
from scanassistant.imaging.raw import RawDecoder
from scanassistant.imaging.white_balance import sample_white_balance
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.metadata.writer import is_available as is_exiftool_available
from scanassistant.project.campaign import MODE_MASTER, Campaign, save_campaign
from scanassistant.project.errors import InvalidCampaignError
from scanassistant.project.inventory import MAX_NAME_LENGTH, STATUS_COLUMN, Inventory
from scanassistant.project.layout import CampaignPaths
from scanassistant.project.state import CurrentImageState, FramingState, ProjectState
from scanassistant.watcher.stability import poll_interval_s

_STATUS_MESSAGE_DURATION_MS = 5000
_MIN_PUMP_INTERVAL_MS = 100
# `session.pump()` raising unexpectedly — see `_handle_pump_crash`.
_CODE_PUMP_FAILED = "E-09"
_CODE_DISK = "E-32"
_CODE_PHOTO_SET_ASIDE = "A-17"
_CODE_UNWRITABLE = "E-02"
_LIST_SHOWN = 3  # file names spelled out in the banner
_ROTATION_COMMIT_DELAY_MS = 2500
_FRAME_COMMIT_DELAY_MS = 2500
# `imaging.framing.detect_frame` (GrabCut) measured up
# to ~14.5s at the highest quality/time budget tier (`BUDGET_TIERS_S`) plus
# preview extraction — comfortable margin above that so quitting mid-
# detection waits it out rather than risking Qt aborting the process over
# a still-running QThread; still bounded, not indefinite, in case a
# detection genuinely hangs for an unrelated reason.
_PREVIEW_WORKER_SHUTDOWN_TIMEOUT_MS = 20000
# How long a validated image may keep its exports back for its frame; past it they
# are queued without one. Longer in a burst, where detections wait for each other.
_HELD_FRAME_TIMEOUT_S = 30.0
_HELD_FRAME_TIMEOUT_PER_IMAGE_S = 10.0
# The veil over a photo never outlasts this, whatever became of its detection.
_VEIL_TIMEOUT_S = 30.0
# How long to wait, after the camera confirms a remote trigger fired, for the
# resulting file to actually show up in the watched folder before flagging
# E-22 (card full/missing) — generous compared to normal write+stabilization
# time, since giving up too early would misreport a merely slow write.
_CAPTURE_TRIGGER_TIMEOUT_S = 15.0
# Background poll while a tethered camera isn't connected yet — cheap
# no-op once it is (`CameraController.connect()` is idempotent), so this
# just needs to be short enough that plugging in/powering on the camera
# feels like it "just works" without a wait that feels stuck.
_CAMERA_RECONNECT_POLL_MS = 5000
# Ceiling this backs off to (doubling on each consecutive E-17/E-18) while
# the camera stays unreachable — confirmed in real use (soyouz, 2026-08-03):
# a camera stuck failing to connect got retried every 5s for ~24 minutes
# (~280 attempts) and leaked USB file descriptors somewhere below
# `python-gphoto2`/`libgphoto2` on every single one, eventually exhausting
# the process's file descriptor table (EMFILE) — which then broke
# unrelated things too, including journal writes. Backing off doesn't fix
# that underlying leak, but it cuts the attempt rate enough that a normal
# session should never get anywhere near the limit. Reset to the base
# interval the moment a connection actually succeeds.
_CAMERA_RECONNECT_MAX_POLL_MS = 60000
# Camera-side zoom level requested by the "100%" button of the enlarged live
# view (see `GphotoCameraBackend.set_live_view_zoom_level`) — a fixed
# "tight enough to actually judge focus by" step, not something the
# operator picks. Both 100% and 200% were confirmed off-center on the reference
# D750 (operator report); kept at level 3, the camera's 100% step (the
# original behavior), since level 4 (200%) didn't fix it and only
# tightened the crop further.
_FOCUS_CHECK_ZOOM_LEVEL = 3
# Small and out of the way — a quick exposure/contrast glance, not a
# precision tool worth more screen real estate.
_HISTOGRAM_WIDTH_FRACTION = 0.09
_HISTOGRAM_ASPECT = 2.2  # width / height

_LEVEL_LABELS = {
    "reliable": ("capture.confidence_reliable", "ok"),
    "review": ("capture.confidence_review", "warning"),
    "impossible": ("capture.confidence_impossible", "critical"),
    # "manual": GUI-only sentinel (a nudge, resize, rotate, or drag on the
    # crop), not a possible output of `imaging.framing.classify()`.
    "manual": ("capture.confidence_manual", "ok"),
}


def _critical_text(code: str, details: dict[str, object]) -> str:
    """The red banner's message, naming the folder out of reach when it is known."""
    folder = details.get("folder")
    if folder and code == "E-02":
        return t("capture.campaign_folder_lost", folder=folder)
    if folder and code == "E-07":
        return t("capture.watched_folder_lost", folder=folder)
    return format_critical(code, details)


def _short_list(names: list[str]) -> str:
    text = ", ".join(names[:_LIST_SHOWN])
    if len(names) > _LIST_SHOWN:
        text += t("book.and_more", count=len(names) - _LIST_SHOWN)
    return text


def _set_role(widget: QWidget, role: str) -> None:
    widget.setProperty("role", role)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


def _format_share(percent: float) -> str:
    """Pourcentage lisible : deux décimales sous 1 %, une sous 10 %, entier au-delà."""
    if percent < 1:
        return format_number(percent, ".2f")
    if percent < 10:
        return format_number(percent, ".1f")
    return format_number(percent, ".0f")


def _reference_size(preview: Preview) -> tuple[int, int]:
    """Full-resolution (width, height) of the image a preview stands for."""
    return (
        preview.reference_width or round(preview.width * preview.scale_factor),
        preview.reference_height or round(preview.height * preview.scale_factor),
    )


def _frame_record(frame: FrameResult, scale: float, journal_action: str) -> dict[str, object]:
    """A detection result as the session records it, in reference pixels."""
    if frame.level == IMPOSSIBLE and journal_action == "auto":
        journal_action = "raw"
    reference = _to_reference_space(frame, scale)
    return {
        "x": reference.x,
        "y": reference.y,
        "width": reference.width,
        "height": reference.height,
        "angle_deg": frame.angle_deg,
        "confidence": frame.confidence,
        "source": "raw" if frame.level == IMPOSSIBLE else "auto",
        "journal_action": journal_action,
        "components": {
            "c_fill": frame.components.c_fill,
            "c_rect": frame.components.c_rect,
            "c_size": frame.components.c_size,
            "c_border": frame.components.c_border,
            "c_solidity": frame.components.c_solidity,
        },
        "level": frame.level,
    }


def _to_reference_space(frame: FrameResult, scale_factor: float) -> FrameResult:
    """Converts a frame from preview space to full-resolution reference space.

    `detect_frame()` and edit mode both work in the displayed preview's
    coordinate space (overlay, keyboard moves); only the boundary with
    `session.apply_frame()` (full-resolution coordinates, consumed by
    `imaging.geometry`) needs to convert via `Preview.scale_factor` —
    identity if the preview is already full resolution.
    """
    if scale_factor == 1.0:
        return frame
    return replace(
        frame,
        x=round(frame.x * scale_factor),
        y=round(frame.y * scale_factor),
        width=round(frame.width * scale_factor),
        height=round(frame.height * scale_factor),
    )


def _frame_after_rotation(
    frame: FrameResult, rotation_deg: int, pixel_height: int, pixel_width: int
) -> FrameResult:
    """Rotates a frame's coordinates the same way `rotation_deg` (90°
    multiples) rotates the `pixel_height` x `pixel_width` image it was drawn
    over — the coordinate-only half of `_rotated_for_display`, reused by the
    inverse transform below. `angle_deg` (deskew) is left as-is: it describes
    a tilt relative to whatever's currently "up", which a 90°-multiple
    rotation doesn't change.
    """
    times = (rotation_deg // 90) % 4
    x, y, width, height = frame.x, frame.y, frame.width, frame.height
    image_height, image_width = pixel_height, pixel_width
    for _ in range(times):
        x, y, width, height = image_height - y - height, x, height, width
        image_height, image_width = image_width, image_height
    return replace(frame, x=x, y=y, width=width, height=height)


def _rotate_delta_to_canonical(dx: float, dy: float, rotation_deg: int) -> tuple[float, float]:
    """Converts an arrow-key nudge — dx/dy expressed the way the operator
    sees them on screen, right/down positive — to the canonical, un-rotated
    frame space `_current_frame_result` is stored in. Without this, nudging
    while a 90°-multiple rotation is active moves the frame in whatever
    direction "right"/"down" happen to mean in canonical space, which looks
    inverted or transposed on screen. Inverse of the per-step map
    `_frame_after_rotation` applies to a frame's position.
    """
    times = (rotation_deg // 90) % 4
    for _ in range(times):
        dx, dy = dy, -dx
    return dx, dy


def _canonical_frame_from_display(
    frame: FrameResult, rotation_deg: int, canonical_height: int, canonical_width: int
) -> FrameResult:
    """Inverse of `_frame_after_rotation`: converts a frame expressed in the
    currently-displayed (possibly rotated) pixel space — what `PreviewArea`
    reports back while dragging the overlay — to the canonical, un-rotated
    space `_current_frame_result` is always stored in the rest of the time.
    """
    times = (rotation_deg // 90) % 4
    if times == 0:
        return frame
    display_height, display_width = (
        (canonical_width, canonical_height) if times % 2 else (canonical_height, canonical_width)
    )
    return _frame_after_rotation(frame, (360 - rotation_deg) % 360, display_height, display_width)


def _rotated_for_display(
    pixels: np.ndarray, frame: FrameResult | None, rotation_deg: int
) -> tuple[np.ndarray, FrameResult | None]:
    """Applies the image's stored `rotation_deg` (V key, cycles 0/90/180/270°)
    to the plain negative view — display only, `pixels`/`frame` themselves
    (canonical, reference-space) are untouched.
    """
    times = (rotation_deg // 90) % 4
    if times == 0:
        return pixels, frame
    rotated_pixels = np.ascontiguousarray(np.rot90(pixels, k=-times))
    rotated_frame = (
        _frame_after_rotation(frame, rotation_deg, pixels.shape[0], pixels.shape[1])
        if frame is not None
        else None
    )
    return rotated_pixels, rotated_frame


def _canonical_point_from_display(
    x: float, y: float, rotation_deg: int, canonical_height: int, canonical_width: int
) -> tuple[float, float]:
    """Inverse of the per-step rotation `_frame_after_rotation` applies to a
    frame's origin, for a bare point instead of a whole frame — used by the
    white balance picker (`W` key) to convert a click in the currently
    displayed (possibly rotated) preview back to the RAW's own un-rotated
    pixel grid. Reuses `_canonical_frame_from_display` (a zero-size "frame"
    at the point) rather than a separate derivation of the same rotation.
    """
    dummy = FrameResult(
        x=round(x),
        y=round(y),
        width=0,
        height=0,
        angle_deg=0.0,
        confidence=0.0,
        level="manual",
        components=ConfidenceComponents(0, 0, 0, 0, 0),
    )
    canonical = _canonical_frame_from_display(
        dummy, rotation_deg, canonical_height, canonical_width
    )
    return canonical.x, canonical.y


@dataclass
class _HeldFrame:
    """The detection still running for an image already validated."""

    held: CurrentImageState
    worker: PreviewWorker
    journal_action: str
    deadline: float


class _CameraBridge(QObject):
    """`CameraController`'s callbacks fire on its own background thread —
    this relays them as Signals, which Qt delivers safely to the Qt thread
    regardless of which thread `emit()` was called from."""

    connected = Signal()
    disconnected = Signal()
    frameReady = Signal(object)  # LiveViewFrame
    captureTriggered = Signal()
    captureDownloaded = Signal(object)  # list[Path]
    filesComplete = Signal(object)  # list[tuple[Path, int, float]]
    fileRenamed = Signal(str, str)
    filesSetAside = Signal(object, object, str)  # saved names, names left, error
    cardChecked = Signal(object, str)  # names left on the card, error
    errorOccurred = Signal(object)  # CameraError
    liveViewRecovery = Signal(int, int, str)  # attempt, total, reason
    liveViewStopped = Signal(str)  # reason


class CaptureScreen(QWidget):
    stopped = Signal()
    card_notice = Signal(str)  # what the camera card holds, told after the stop
    queue_changed = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        decoder: RawDecoder | None = None,
        export_runner: ExportRunner | None = None,
        export_executor: ExportExecutor | None = None,
        export_executor_factory: Callable[[], ExportExecutor] | None = None,
        shortcuts: dict[str, dict[str, str]] | None = None,
        camera_config: CameraConfig | None = None,
        camera_backend: CameraBackend | None = None,
        persist_camera_config: Callable[[], None] | None = None,
        camera_trace: CameraTrace | None = None,
        camera_active: bool = True,
        positive_finalize_workers: int = 3,
        highlight_clip_pct: float | None = None,
        veil_until_framed: bool = True,
    ) -> None:
        super().__init__(parent)
        self._camera_trace = camera_trace if camera_trace is not None else CameraTrace()
        self._highlight_clip_pct = (
            ThresholdsConfig().highlight_clip_pct
            if highlight_clip_pct is None
            else highlight_clip_pct
        )
        self.session: CaptureSession | None = None
        self._shortcuts = merge_with_defaults(shortcuts or {})
        self._decoder = decoder or default_decoder()
        self._export_runner_override = export_runner
        # Default stays `InlineExportExecutor` (synchronous, deterministic —
        # what every test relies on): only `gui.main_window`'s real,
        # user-facing instantiation goes through `export_executor_factory`
        # below (a real `ThreadedExportExecutor`), so a slow export never
        # freezes the Qt thread.
        self._export_executor_override = export_executor
        # A *factory*, not a stored instance: `stop()` (`drain_on_exit`)
        # shuts its single worker thread down for good on every "Stop
        # capture", so reusing one fixed instance across a Stop → Start
        # cycle within the same app run would silently accept every
        # tiff/jpeg_master task into a dead thread's inbox forever after —
        # no exception, no journal entry, just a queue that never drains
        # (confirmed in real use, 2026-08-13: `jpeg_positive`, on its own
        # pool rebuilt fresh in `start()` below, kept working the whole
        # time). Calling this fresh in `start()` gives every session its
        # own live executor, exactly like `positive_finalize_executor`
        # already does.
        self._export_executor_factory = export_executor_factory
        # `processing.positive_finalize_workers`:
        # sizes the dedicated pool built per-session below, only ever used
        # for a print_engine campaign's jpeg_positive.
        self._positive_finalize_workers = positive_finalize_workers
        self._preview_worker: PreviewWorker | None = None
        self._preview_journal_action = "auto"
        self._detection_slots = DetectionSlots()
        # By load number, negative for a detection started for a held image alone.
        self._held_frames: dict[int, _HeldFrame] = {}
        self._held_number = 0
        # Each load of a preview takes a new number: what an earlier one still
        # delivers afterwards is dropped.
        self._load_number = 0
        # The frame of the image at hand is still being computed: validating it
        # waits. `_frame_detecting`: the image is already on screen.
        self._frame_pending = False
        self._frame_detecting = False
        self._validate_when_framed = False
        self._pump_crash_logged = False
        self._pump_disk_crash = False
        self._stabilizing: set[Path] = set()
        self._loaded_preview_for: str | None = None
        self._current_frame_result: FrameResult | None = None
        self._current_preview_pixels: np.ndarray | None = None
        self._current_preview_scale_factor: float = 1.0
        self._current_reference_size: tuple[int, int] = (0, 0)  # width, height
        self._reference_coin_key: tuple | None = None
        # `master`: coin found on the current image (reference pixels), or why not.
        self._current_coin: CoinDetection | None = None
        self._current_coin_error = ""
        self._master_preview_active = False
        self._pending_conflict: NameConflictDetected | None = None
        # Same conflict panel, reused for a `rename_current` conflict (an
        # already-in-review image, not an arriving one) — this alone tells
        # `_resolve_conflict` which session call to dispatch to.
        self._conflict_is_rename = False
        self._capture_trigger_deadline: float | None = None
        self._picking_white_balance = False
        # `QLineEdit` leaves Return/Enter unaccepted after emitting
        # `returnPressed` (so a dialog's default button can still react to
        # it) — Qt then propagates that same key event up to this widget's
        # own `keyPressEvent`, which maps bare Return to `finalize_current`
        # in the CAPTURE context. By the time it arrives here, the field
        # that just handled it (`go_to_name_edit`/`rename_edit`) has already
        # been hidden by the very same `_submit_*` call, so checking its
        # visibility/focus no longer catches it. Set immediately before
        # closing the field, consumed as the very first thing `keyPressEvent`
        # does — otherwise looking a name up, or renaming, silently
        # finalizes whatever image happens to be on screen as a side effect.
        self._suppress_next_capture_key = False
        # Which action `rename_edit`'s next submit resolves — the same
        # field is reused for two different session calls (renaming the
        # already-current image vs. naming a RAW stuck on E-12 exhaustion,
        # which doesn't have a current image yet to rename).
        self._rename_mode: str | None = None
        # Carries `CaptureSession.session_history()` forward across a
        # stop/start capture-mode cycle (`self` — unlike `self.session` — is
        # never recreated during the app's lifetime), keyed by campaign root
        # so switching to a *different* campaign doesn't leak history into
        # it. Cleared by nothing short of quitting the app.
        self._session_history_by_root: dict[Path, list[SessionHistoryEntry]] = {}

        self.preview_area = PreviewArea()
        self.preview_area.frame_dragged.connect(self._on_frame_dragged)
        self.preview_area.frame_drag_finished.connect(self._on_frame_drag_finished)
        self.preview_area.point_picked.connect(self._on_white_balance_point_picked)
        self.preview_area.picking_cancel_requested.connect(self.toggle_white_balance_picker)
        # The photo stays veiled until its frame is found, so it is not taken for ready.
        self._veil_until_framed = veil_until_framed
        self._veil_timer = QTimer(self)
        self._veil_timer.setSingleShot(True)
        self._veil_timer.timeout.connect(self._on_veil_timeout)
        self._late_frame_warning: dict[str, object] | None = None
        # Names whose frame the operator has not seen, by campaign (this run only).
        self._unseen_frames_by_root: dict[Path, set[str]] = {}

        self.histogram_widget = HistogramWidget(parent=self)
        self.histogram_widget.set_clip_threshold(self._highlight_clip_pct / 100)

        self._camera_config = camera_config
        self._persist_camera_config = persist_camera_config
        self._camera_controller: CameraController | None = None
        self._card_bridge: _CameraBridge | None = None
        self._card_journal: Journal | None = None
        # Set when capture mode is left: the next one gets a new camera session.
        self._renew_camera_session = False
        self._camera_active = camera_active
        self._release_gvfs_claim: Callable[[], None] | None = None
        self.live_view_widget: LiveViewWidget | None = None
        # Set by `_build_camera` if `camera.enabled` is true but `gphoto2`
        # isn't actually installed — surfaced once capture actually starts
        # (`start()`), since the warning banner doesn't exist yet this early
        # in construction.
        self._camera_unavailable = False
        # Last "camera not on RAW only" report, kept for a session opened after it.
        self._camera_raw_warning: CameraError | None = None
        if camera_config is not None and camera_config.enabled:
            self._build_camera(camera_config, camera_backend)

        # Stage header: name + confidence, in a bar of its own directly
        # above the preview — never drawn on top of the image itself, only
        # the frame overlay is (it has to be, it shows where the crop is).
        self.name_label = QLabel()
        self.name_label.setStyleSheet("font-size: 28pt; font-weight: bold;")
        self.confidence_label = QLabel()
        stage_header = QHBoxLayout()
        stage_header.addWidget(self.name_label)
        stage_header.addSpacing(16)
        stage_header.addWidget(self.confidence_label)
        stage_header.addStretch(1)
        stage_header.addWidget(self._build_idno())
        self.stage_header_widget = QWidget()
        self.stage_header_widget.setProperty("role", "stage-header")
        self.stage_header_widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.stage_header_widget.setLayout(stage_header)

        # Console: status message, then next/queue/progress, then mode —
        # everything that isn't about the current image specifically.
        self.progress_label = QLabel()
        self.progress_label.setProperty("role", "secondary")
        self.highlights_label = QLabel()
        self.highlights_label.setProperty("role", "secondary")
        self.next_label = QLabel()
        self.next_label.setProperty("role", "secondary")
        self.queue_label = QLabel()
        self.queue_label.setProperty("role", "secondary")

        self.go_to_name_edit = QLineEdit()
        self.go_to_name_edit.setVisible(False)
        self.go_to_name_edit.setPlaceholderText(t("capture.go_to_name_placeholder"))
        self.go_to_name_edit.returnPressed.connect(self._submit_go_to_name)

        # Capture ▸ Rename current image… (menu-only, no shortcut).
        self.rename_edit = QLineEdit()
        self.rename_edit.setVisible(False)
        self.rename_edit.returnPressed.connect(self._submit_rename)

        # Name conflict panel: inline, never a popup — 1/Rename,
        # 2/Replace (button, explicit confirmation), 3/Rename existing;
        # Escape = option 1 with an empty field.
        self.conflict_label = QLabel()
        self.conflict_option1_edit = QLineEdit()
        self.conflict_option1_edit.returnPressed.connect(self._submit_conflict_option1)
        self.conflict_use_next_free_button = QPushButton(t("capture.conflict_use_next_free"))
        self.conflict_use_next_free_button.clicked.connect(self._use_next_free_name)
        self.conflict_replace_button = QPushButton(t("capture.conflict_option2"))
        self.conflict_replace_button.clicked.connect(lambda: self._resolve_conflict(2))
        self.conflict_option3_edit = QLineEdit()
        self.conflict_option3_edit.returnPressed.connect(self._submit_conflict_option3)
        conflict_row1 = QHBoxLayout()
        conflict_row1.addWidget(QLabel(t("capture.conflict_option1")))
        conflict_row1.addWidget(self.conflict_option1_edit, 1)
        conflict_row1.addWidget(self.conflict_use_next_free_button)
        conflict_row2 = QHBoxLayout()
        conflict_row2.addWidget(self.conflict_replace_button)
        conflict_row2.addStretch(1)
        conflict_row3 = QHBoxLayout()
        conflict_row3.addWidget(QLabel(t("capture.conflict_option3")))
        conflict_row3.addWidget(self.conflict_option3_edit, 1)
        conflict_layout = QVBoxLayout()
        conflict_layout.addWidget(self.conflict_label)
        conflict_layout.addLayout(conflict_row1)
        conflict_layout.addLayout(conflict_row2)
        conflict_layout.addLayout(conflict_row3)
        self.conflict_panel = QWidget()
        self.conflict_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.conflict_panel.setProperty("role", "critical-banner")
        self.conflict_panel.setLayout(conflict_layout)
        self.conflict_panel.setVisible(False)

        # Persistent banners: warning (yellow, clickable) and critical (red,
        # "Resume processing" button) — distinct from the status line
        # (transient, 5 s).
        self.warning_banner = QPushButton()
        self.warning_banner.setFlat(True)
        self.warning_banner.setProperty("role", "warning-banner")
        self.warning_banner.clicked.connect(self._show_warning_detail)
        self.warning_banner_close = QPushButton("×")
        self.warning_banner_close.setFlat(True)
        self.warning_banner_close.setProperty("role", "warning-banner-close")
        self.warning_banner_close.setToolTip(t("capture.dismiss_warning"))
        self.warning_banner_close.setFixedWidth(28)
        self.warning_banner_close.clicked.connect(self._hide_warning_banner)
        warning_row = QHBoxLayout()
        warning_row.setContentsMargins(0, 0, 0, 0)
        warning_row.setSpacing(0)
        warning_row.addWidget(self.warning_banner, 1)
        warning_row.addWidget(self.restart_series_button)
        warning_row.addWidget(self.warning_banner_close)
        self.warning_banner_widget = QWidget()
        self.warning_banner_widget.setLayout(warning_row)
        self.warning_banner_widget.setVisible(False)
        self._last_warning: tuple[str, dict[str, object]] | None = None

        self.critical_banner_label = QLabel()
        self.resume_button = QPushButton(t("capture.resume_processing"))
        self.resume_button.setDefault(True)  # Enter triggers it when the banner has focus
        self.resume_button.clicked.connect(self._on_resume_processing)
        critical_row = QHBoxLayout()
        critical_row.addWidget(self.critical_banner_label, 1)
        critical_row.addWidget(self.resume_button)
        self.critical_banner = QWidget()
        self.critical_banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.critical_banner.setProperty("role", "critical-banner")
        self.critical_banner.setLayout(critical_row)
        self.critical_banner.setVisible(False)
        self._critical_code: str | None = None
        self._campaign_root: Path | None = None
        self._storage_warning: dict[str, object] | None = None
        self._storage_notice = ""

        self.status_label = QLabel()
        self.status_label.setProperty("role", "secondary")
        self.mode_label = QLabel()
        # Two rows: the status message gets the full width to itself — the
        # instructional text shown during frame edit is long enough that it
        # would otherwise crowd into next/queue/progress on the same line.
        console_status_row = QHBoxLayout()
        console_status_row.addWidget(self.status_label, 1)
        console_info_row = QHBoxLayout()
        console_info_row.addWidget(self.next_label)
        console_info_row.addSpacing(16)
        console_info_row.addWidget(self.queue_label)
        console_info_row.addSpacing(16)
        console_info_row.addWidget(self.progress_label)
        console_info_row.addSpacing(16)
        console_info_row.addWidget(self.highlights_label)
        console_info_row.addStretch(1)
        console_info_row.addWidget(self.mode_label)
        console_layout = QVBoxLayout()
        console_layout.addLayout(console_status_row)
        console_layout.addLayout(console_info_row)
        self.console_widget = QWidget()
        self.console_widget.setProperty("role", "console")
        self.console_widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.console_widget.setLayout(console_layout)

        layout = QVBoxLayout(self)
        layout.addWidget(self.stage_header_widget)
        layout.addWidget(self.preview_area, 1)
        layout.addWidget(self.go_to_name_edit)
        layout.addWidget(self.rename_edit)
        layout.addWidget(self.conflict_panel)
        layout.addWidget(self.warning_banner_widget)
        layout.addWidget(self.series_reset_banner)
        layout.addWidget(self.critical_banner)
        layout.addWidget(self.console_widget)

        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda: self.status_label.setText(""))

        self._pump_timer = QTimer(self)
        self._pump_timer.timeout.connect(self._pump)

        # V/Shift+V only updates the display immediately; the actual
        # cancel-and-re-export (`session.set_rotation`) is debounced so that
        # rotating several times in a row doesn't re-decode the RAW and
        # re-export once per intermediate press.
        self._pending_rotation_deg: int | None = None
        self._rotation_commit_timer = QTimer(self)
        self._rotation_commit_timer.setSingleShot(True)
        self._rotation_commit_timer.timeout.connect(self._commit_pending_rotation)

        # Crop nudge/resize/rotate (keyboard) and drag (mouse) only update
        # the display immediately; the actual `session.apply_frame()` call
        # is debounced the same way — see `_commit_pending_frame`. A mouse
        # release commits immediately instead of waiting for the timer.
        self._frame_commit_pending = False
        self._frame_commit_timer = QTimer(self)
        self._frame_commit_timer.setSingleShot(True)
        self._frame_commit_timer.timeout.connect(self._commit_pending_frame)

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.resume_button.installEventFilter(self)
        self._keep_keys_on_screen()
        # A banner appearing resizes the preview without resizing this screen: follow it.
        self.preview_area.installEventFilter(self)
        self._reposition_live_view()
        self._reposition_histogram()

    def _keep_keys_on_screen(self) -> None:
        """No control takes the focus: a key typed after a click still reaches this screen.

        Text fields keep theirs.
        """
        for widget in self.findChildren(QWidget):
            if isinstance(widget, QLineEdit | QAbstractSpinBox | QTextEdit | QPlainTextEdit):
                continue
            if isinstance(widget, QComboBox) and widget.isEditable():
                continue
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    @property
    def shutter_key(self) -> str:
        return self._shortcuts[CAPTURE]["trigger_capture"]

    def _build_camera(
        self, camera_config: CameraConfig, camera_backend: CameraBackend | None
    ) -> None:
        """Constructs the `CameraController` + `LiveViewWidget`, only ever
        called when `camera_config.enabled` — `gphoto2` itself is imported
        here, not at module load time, so a user without a tethered camera
        never pays the cost of it (or a broken install of it).

        `camera.enabled` can end up `true` in `config.json` without ever
        going through Preferences' own install-offer flow (an old config
        file restored onto a fresh install, a hand edit) — `is_available()`
        catches that case here too, not just there, so a missing `gphoto2`
        degrades to "no camera" instead of taking the whole window down
        before it ever shows."""
        if camera_backend is None:
            if not _is_camera_available():
                self._camera_unavailable = True
                return
            from scanassistant.camera.gphoto_backend import (
                GphotoCameraBackend,
                release_gvfs_claim,
            )

            camera_backend = GphotoCameraBackend(self._camera_trace)
            self._release_gvfs_claim = release_gvfs_claim

        bridge = _CameraBridge(self)
        bridge.connected.connect(self._on_camera_connected)
        bridge.disconnected.connect(self._on_camera_disconnected)
        bridge.frameReady.connect(self._on_camera_frame)
        bridge.captureTriggered.connect(self._on_camera_capture_triggered)
        bridge.captureDownloaded.connect(self._on_camera_capture_downloaded)
        bridge.filesComplete.connect(self._on_camera_files_complete)
        bridge.fileRenamed.connect(self._on_camera_file_renamed)
        bridge.filesSetAside.connect(self._on_camera_files_set_aside)
        bridge.cardChecked.connect(self._on_card_checked)
        self._card_bridge = bridge
        bridge.errorOccurred.connect(self._on_camera_error)
        bridge.liveViewRecovery.connect(self._on_camera_live_view_recovery)
        bridge.liveViewStopped.connect(self._on_camera_live_view_stopped)
        self._camera_controller = CameraController(
            camera_backend,
            capture_target=camera_config.capture_target,
            on_connected=bridge.connected.emit,
            on_disconnected=bridge.disconnected.emit,
            on_frame=bridge.frameReady.emit,
            on_capture_triggered=bridge.captureTriggered.emit,
            on_capture_downloaded=bridge.captureDownloaded.emit,
            on_files_complete=bridge.filesComplete.emit,
            on_error=bridge.errorOccurred.emit,
            on_live_view_recovery=bridge.liveViewRecovery.emit,
            on_live_view_stopped=bridge.liveViewStopped.emit,
            on_file_renamed=bridge.fileRenamed.emit,
            on_trigger_done=self._on_camera_trigger_done,
            on_files_left=self._on_camera_files_left,
            on_files_set_aside=bridge.filesSetAside.emit,
            trace=self._camera_trace,
        )
        self._camera_controller.set_live_view_fps(camera_config.live_view_fps)

        self.live_view_widget = LiveViewWidget(
            camera_config, parent=self, is_master=lambda: self._is_master
        )
        self.live_view_widget.toggleRequested.connect(self.toggle_live_view)
        self.live_view_widget.fpsChanged.connect(self._on_live_view_fps_changed)
        self.live_view_widget.opacityChanged.connect(self._on_live_view_opacity_changed)
        self.live_view_widget.expandedChanged.connect(self._on_live_view_expanded_changed)
        self.live_view_widget.closeRequested.connect(self.toggle_live_view_panel_visibility)
        self.live_view_widget.positionChanged.connect(self._on_live_view_position_changed)
        self.live_view_widget.guideToggled.connect(self._on_live_view_position_changed)
        self.live_view_widget.guideToggled.connect(
            lambda shown: self._camera_trace.action(
                f"centering symbol {'shown' if shown else 'hidden'}"
            )
        )
        self.live_view_widget.gainChanged.connect(
            lambda gain: self._camera_trace.action(f"live view gain x{gain}")
        )
        self.live_view_widget.stretched.connect(
            lambda: self._camera_trace.action("live view stretched")
        )
        self.live_view_widget.focusZoomToggled.connect(self._on_live_view_focus_zoom_toggled)
        self.live_view_widget.set_zoom_key(self._shortcuts[CAPTURE]["toggle_live_view_zoom"])
        self.live_view_widget.show()

        # Automatic: a tethered camera that's on and plugged in connects
        # without the operator having to do anything (start a capture
        # session, click Release camera...) — first attempt right away,
        # then a background poll in case it wasn't ready yet (still
        # booting, plugged in a few seconds later...). `connect()` is a
        # no-op once already connected, so this never fights `start()`'s
        # own call on every capture-session entry.
        self._camera_reconnect_timer = QTimer(self)
        self._camera_reconnect_timer.setInterval(_CAMERA_RECONNECT_POLL_MS)
        self._camera_reconnect_timer.timeout.connect(self._camera_controller.connect)
        if self._camera_active:
            self._camera_controller.connect()
            self._camera_reconnect_timer.start()

    def _on_camera_trigger_done(self, token: object, files: list[Path] | None) -> None:
        """End of one shot, on the camera thread: for a screen that fixes names at
        the trigger."""

    def _on_camera_files_left(self, names: list[str], asked: bool, error: str) -> None:
        """Photos left on the card, on the camera thread. `asked`: the card was asked,
        here when capture stops."""
        if asked:
            with contextlib.suppress(RuntimeError):  # the screen is being destroyed
                self._card_bridge.cardChecked.emit(names, error)

    def _check_card_after_stop(self) -> None:
        """A last photo that arrived too late is still on the card: asked for without
        holding the stop, and told when the camera answers."""
        controller = self._camera_controller
        if controller is None or self.session.book is not None or not controller.is_connected():
            return  # a book asks before stopping, to keep the answer with its pages
        self._card_journal = self.session.journal
        controller.check_card()

    def _on_card_checked(self, names: list[str], error: str) -> None:
        journal, self._card_journal = self._card_journal, None
        if journal is None or not (names or error):
            return
        journal.log(
            "FILE",
            "camera_file_left_on_card",
            level="warn",
            details={"left_on_card": names, "error": error},
        )
        if names:
            message = t("capture.left_on_card_at_stop", names=_short_list(names))
        else:
            message = t("capture.card_not_checked")
        if self.session is None:
            self.card_notice.emit(message)
        else:  # capture started again meanwhile
            self._show_warning_banner(_CODE_PHOTO_SET_ASIDE, {"message": message})

    def take_stop_notice(self) -> str:
        """What the last stop has to say once capture is left."""
        return ""

    def set_camera_active(self, active: bool) -> None:
        """Only one capture screen at a time holds the camera: a second session
        could not claim it, and could take it over after a replug."""
        if self._camera_controller is None or active == self._camera_active:
            return
        self._camera_active = active
        if active:
            self._camera_controller.connect()
            self._camera_reconnect_timer.start()
        else:
            self._camera_reconnect_timer.stop()
            self._camera_controller.disconnect()
            # Closed now: the next activation opens a new session by itself.
            self._renew_camera_session = False

    def set_shortcuts(self, shortcuts: dict[str, dict[str, str]]) -> None:
        """Applies a new shortcut map (Preferences ▸ Shortcuts) without restarting capture."""
        self._shortcuts = merge_with_defaults(shortcuts)
        self.idno.refresh_tooltip()
        if self.live_view_widget is not None:
            self.live_view_widget.set_zoom_key(self._shortcuts[CAPTURE]["toggle_live_view_zoom"])

    # --- lifecycle ---------------------------------------------------------

    def _make_export_executor(self) -> ExportExecutor:
        """A fresh `ExportExecutor` for `start()` — never a stored instance
        reused across sessions (see `_export_executor_factory`'s docstring
        for why that used to silently break tiff/jpeg_master after a
        Stop → Start cycle)."""
        if self._export_executor_override is not None:
            return self._export_executor_override
        if self._export_executor_factory is not None:
            return self._export_executor_factory()
        return InlineExportExecutor()

    def start(
        self,
        *,
        campaign: Campaign,
        state: ProjectState,
        inventory: Inventory,
        paths: CampaignPaths,
        journal: Journal,
        fs: FileSystem,
        exiftool_executable: str = "",
        was_stale: bool = False,
        disk_warn_gb: float = 10.0,
        disk_critical_gb: float = 2.0,
        max_name_length: int = MAX_NAME_LENGTH,
        export_queue_warn_threshold: int = 20,
    ) -> None:
        # A banner left by the previous capture: what still holds is raised again.
        self._hide_critical_banner()
        if self._campaign_root != paths.root:  # what was said of another campaign is over
            self._hide_warning_banner()
            self._last_warning = None
            self._campaign_root = paths.root
        self._storage_warning = None
        self._storage_notice = ""
        if self._camera_controller is not None:
            self._camera_controller.set_download_folder(
                Path(campaign.capture.watched_folder), aside=paths.unnamed_dir
            )
        export_runner = self._export_runner_override or build_export_runner(
            campaign=campaign,
            paths=paths,
            journal=journal,
            decoder=self._decoder,
            exiftool_executable=exiftool_executable,
        )
        # An injected runner (tests) takes the positives too.
        if self._export_runner_override is not None:
            positive_finalize = (self._export_runner_override, self._make_export_executor())
        else:
            positive_finalize = build_positive_pool(
                campaign=campaign,
                paths=paths,
                journal=journal,
                decoder=self._decoder,
                workers=self._positive_finalize_workers,
                exiftool_executable=exiftool_executable,
            )
        self.session = build_session(
            campaign=campaign,
            state=state,
            inventory=inventory,
            paths=paths,
            journal=journal,
            watched_folder=Path(campaign.capture.watched_folder),
            fs=fs,
            export_runner=export_runner,
            export_executor=self._make_export_executor(),
            positive_finalize=positive_finalize,
            settings=SessionSettings(
                exiftool_executable=exiftool_executable,
                disk_warn_gb=disk_warn_gb,
                disk_critical_gb=disk_critical_gb,
                max_name_length=max_name_length,
                export_queue_warn_threshold=export_queue_warn_threshold,
            ),
            session_history=self._session_history_by_root.get(paths.root),
        )
        self.session.turn_new_photos_180 = lambda: bool(
            self._camera_config is not None and self._camera_config.rotate_photos_180
        )
        self.idno.configure(campaign.naming.source == "idno")
        # Before recovery, which validates the image a crash left under review.
        self.session.awaits_frames = campaign.framing.enabled and campaign.mode != MODE_MASTER
        self._held_frames.clear()
        recovery_failed = False
        if was_stale:
            report = perform_crash_recovery(self.session)
            recovery_failed = bool(report.failed_steps)
            self._show_recovery_report(report)
        if not is_exiftool_available(exiftool_executable):
            # Persistent warning: exports will be produced without metadata.
            self._show_warning_banner("A-01", {"message": t("metadata.exiftool_unavailable")})
        elif self._camera_unavailable:
            self._show_warning_banner("A-02", {"message": t("capture.camera_unavailable")})
        elif self._camera_raw_warning is not None:
            self._on_camera_error(self._camera_raw_warning)
        self._dispatch(self.session.initial_scan())
        self._stabilizing.clear()
        self._loaded_preview_for = None
        self._refresh_banner()
        self._follow_held_frames()  # exports a crash left waiting for their frame
        self._refresh_preview_state()
        if self._camera_controller is not None:
            if self._renew_camera_session:
                self._renew_camera_session = False
                self._camera_controller.reconnect()
            else:
                self._camera_controller.connect()

        interval_ms = max(
            _MIN_PUMP_INTERVAL_MS,
            int(poll_interval_s(campaign.capture.stabilization_delay_s) * 1000),
        )
        self._pump_timer.start(interval_ms)
        if recovery_failed:  # after the other startup warnings, so none replaces it
            message = {"message": t("capture.recovery_incomplete")}
            self._set_status(format_warning(_CODE_PUMP_FAILED, message))
            self._show_warning_banner(_CODE_PUMP_FAILED, message)
        self._keep_keys_on_screen()  # widgets built since the screen was
        self.setFocus()

    def stop(self, *, wait_for_exports: bool = True) -> None:
        self._pump_timer.stop()
        limit = self._settle_pending_frame()
        self._flush_pending_edits()  # never leave a rotation/crop edit un-exported
        if self.session is not None:
            # `session.stop()` itself calls `validate_current()` internally
            # — an image still `IN_REVIEW` at this exact moment (captured,
            # but its preview never got a chance to reach the screen before
            # the operator left) gets finalized and recorded into session
            # history *during* that call. Snapshotting before it would miss
            # that entry entirely: its exports still run (validated all the
            # same), but it would silently vanish from the carried-forward
            # history the next time capture mode opens.
            self._dispatch(
                self.session.stop(
                    wait_for_exports=wait_for_exports,
                    before_drain=lambda: self._settle_held_frames(limit),
                )
            )
            self._session_history_by_root[self.session.paths.root] = self.session.session_history()
            self._check_card_after_stop()
            folder = self.session.unsaved_folder
            if folder is not None:
                self._storage_notice = t("capture.stopped_unsaved", folder=folder)
            if wait_for_exports:
                self.session.shutdown_executors()  # releases the background thread(s), if any
            # else: abandoned deliberately (Quit without waiting) — the
            # daemon thread dies with the process, whatever it was still
            # writing is safely re-run from the untouched RAW next launch.
        self.session = None
        self._held_frames.clear()
        self._forget_image()
        self.idno.reset_series_banner()
        self._pending_conflict = None
        self._conflict_is_rename = False
        self.conflict_panel.setVisible(False)
        self._capture_trigger_deadline = None
        if self._camera_controller is not None:
            # Releases the mirror-up state rather than the whole USB
            # connection: leaving capture mode is expected to be temporary
            # (back to the project screen, then capture again), unlike
            # `finish_shutdown()`.
            self._camera_controller.stop_live_view()
            self._renew_camera_session = True
            if self.live_view_widget is not None:
                self.live_view_widget.set_live(False)

    def _settle_pending_frame(self) -> float:
        """Before leaving capture mode: held images, then the one at hand (validated
        on the way out), get the frame still being computed.

        Returns the time limit of the whole wait."""
        limit = time.monotonic() + _PREVIEW_WORKER_SHUTDOWN_TIMEOUT_MS / 1000
        self._settle_held_frames(limit)
        worker = self._preview_worker
        name = self._loaded_preview_for
        if not self._frame_pending or worker is None or name is None:
            return limit
        self._validate_when_framed = False  # leaving validates it anyway
        unseen = self._frame_detecting  # on screen, its frame not yet drawn
        worker.delivered.wait(max(0.0, limit - time.monotonic()))
        if worker.result is None:
            get_logger().warning("leaving capture without the frame of %s", name)
            if self.session is not None and self._is_current_image(name):
                self.session.give_up_frame(name)
                self._tell_validated_before_frame(name, "leaving_capture")
                self._mark_frame_unseen(name)
            return limit
        try:
            self._on_preview_ready(
                worker.result, name, self._preview_journal_action, self._load_number
            )
        except Exception:
            get_logger().exception("applying the frame of %s on the way out failed", name)
        if unseen:
            self._mark_frame_unseen(name)
        return limit

    # --- exports held until their frame -----------------------------------------

    def _hold_preview_worker(self, name: str) -> None:
        """The image at hand was validated while its frame was being computed: the
        same detection now serves its exports."""
        held = self.session.held_export(name) if self.session is not None else None
        worker = self._preview_worker
        if held is None or worker is None:
            return  # no worker left: `_follow_held_frames` starts one
        self._held_frames[self._load_number] = _HeldFrame(
            held, worker, self._preview_journal_action, self._held_deadline()
        )

    def _held_deadline(self) -> float:
        ahead = len(self._held_frames)
        return time.monotonic() + max(
            _HELD_FRAME_TIMEOUT_S, _HELD_FRAME_TIMEOUT_PER_IMAGE_S * (ahead + 1)
        )

    def _follow_held_frames(self) -> None:
        """One detection for each held image; drops those no longer wanted or too long."""
        session = self.session
        if session is None:
            return
        waiting = list(session.state.held_exports)
        for number, job in list(self._held_frames.items()):
            if not any(job.held is held for held in waiting):
                del self._held_frames[number]  # reopened or moved to backup
                job.worker.cancel()
            elif time.monotonic() > job.deadline:
                job.worker.cancel()
                self._deliver_held_frame(number, None, reason="timeout")
        for held in list(session.state.held_exports):
            if not any(job.held is held for job in self._held_frames.values()):
                try:
                    self._detect_held_frame(held)
                except Exception:
                    self._report_held_failure(held.assigned_name)

    def _detect_held_frame(self, held: CurrentImageState) -> None:
        """For a held image whose preview was never loaded (restart, several files at once)."""
        session = self.session
        worker = PreviewWorker(
            session.paths.raw_dir / f"{held.assigned_name}{held.extension}",
            self._decoder,
            session.campaign.framing,
            user_wb=session.campaign.imaging.white_balance,
            slots=self._detection_slots,
        )
        self._held_number -= 1
        number = self._held_number
        worker.succeeded.connect(lambda result, i=number: self._on_held_frame(i, result))
        worker.failed.connect(lambda _error, i=number: self._on_held_frame(i, None))
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(lambda w=worker: self._clear_preview_worker(w))
        self._held_frames[number] = _HeldFrame(held, worker, "auto", self._held_deadline())
        worker.start()

    def _on_held_frame(self, number: int, result: PreviewResult | None) -> None:
        if shiboken6.isValid(self):
            self._deliver_held_frame(number, result)

    def _deliver_held_frame(
        self, number: int, result: PreviewResult | None, *, reason: str = "detection_failed"
    ) -> None:
        """Gives a held image its frame, or queues its exports without it."""
        job = self._held_frames.pop(number, None)
        session = self.session
        if job is None or session is None:
            return
        name = job.held.assigned_name
        self._mark_frame_unseen(name)
        try:
            if result is not None and result.frame is not None:
                events = session.apply_held_frame(
                    job.held,
                    **_frame_record(result.frame, result.preview.scale_factor, job.journal_action),
                )
            else:
                bare = job.held.framing.width <= 0
                events = session.release_held_exports(job.held)
                if events is not None and bare:
                    self._tell_validated_before_frame(name, reason)
            if events:
                self._dispatch(events)
        except Exception:
            self._report_held_failure(name)

    def _report_held_failure(self, name: str) -> None:
        """Still held: tried again at the next tick."""
        get_logger().exception("releasing the exports of %s failed", name)
        try:
            self.session.journal.log(
                "SYSTEM",
                "error",
                image=name,
                level="error",
                details={"code": _CODE_PUMP_FAILED, "action": "held_exports"},
                result="error",
            )
        except Exception:
            get_logger().exception("journaling the failure of %s failed", name)
        message = {"message": t("capture.held_export_failed", name=name)}
        self._show_warning_banner(_CODE_PUMP_FAILED, message)

    def _settle_held_frames(self, limit: float) -> None:
        """Waits, up to `limit`, for the frames of held images, oldest first."""
        try:
            self._follow_held_frames()
            for number, job in list(self._held_frames.items()):
                job.worker.delivered.wait(max(0.0, limit - time.monotonic()))
                self._deliver_held_frame(number, job.worker.result, reason="leaving_capture")
        except Exception:
            get_logger().exception("settling the held frames on the way out failed")

    # --- non-blocking shutdown (drain_on_exit) ----------------------------------

    def begin_shutdown(self) -> int:
        """First step of closing the app while a capture session is open.

        Stops monitoring the watched folder, finalizes the current image,
        and submits the whole export backlog without blocking. The session
        is kept alive (unlike `stop()`) so the caller can either wait it out
        (`poll_export_progress`) or abandon it (`finish_shutdown`).
        Returns the number of exports still pending right after submission.
        """
        self._pump_timer.stop()
        limit = self._settle_pending_frame()
        self._lift_veil()  # the screen stays up while the exports finish
        self._flush_pending_edits()  # never leave a rotation/crop edit un-exported
        if self.session is None:
            return 0
        self._dispatch(
            self.session.stop(
                wait_for_exports=False,
                before_drain=lambda: self._settle_held_frames(limit),
            )
        )
        return len(self.session.export_queue)

    def poll_export_progress(self) -> int:
        """Call periodically after `begin_shutdown()`. Returns the number of
        exports still pending; 0 once it is safe to actually close."""
        if self.session is None:
            return 0
        self._dispatch(self.session.collect_export_progress())
        return len(self.session.export_queue)

    def finish_shutdown(self, *, wait_for_exports: bool) -> None:
        """Second step, after `begin_shutdown()`. `wait_for_exports=True` only
        once `poll_export_progress()` has reached 0 (never blocks then);
        `False` abandons whatever is still in flight (Quit without waiting)."""
        # A still-running detection thread must never be abandoned here: if
        # it is destroyed while running, Qt aborts the whole process rather
        # than raising a catchable error. All of them are awaited, not only
        # the current one (an older, slower detection may still be going).
        # Bounded, not indefinite — this only fires at the moment of
        # quitting, not during capture.
        wait_for_running_workers(_PREVIEW_WORKER_SHUTDOWN_TIMEOUT_MS)
        if self.session is not None:
            if wait_for_exports:
                self.session.shutdown_executors()
            self.session = None
        self._held_frames.clear()
        self._end_frame_wait()
        self.idno.reset_series_banner()
        self._pending_conflict = None
        self._conflict_is_rename = False
        self.conflict_panel.setVisible(False)
        if self._camera_controller is not None:
            self._camera_controller.set_download_folder(None)
            self._camera_controller.shutdown()

    # --- loop ----------------------------------------------------------------

    def _forget_image(self) -> None:
        """Nothing shown or measured for one campaign is carried to the next."""
        self._end_frame_wait()
        self._cancel_superseded_detection()
        self._loaded_preview_for = None
        self._current_frame_result = None
        self._current_preview_pixels = None
        self._current_preview_scale_factor = 1.0
        self._current_reference_size = (0, 0)
        self._current_coin = None
        self._current_coin_error = ""
        self._master_preview_active = False
        self._pending_rotation_deg = None
        self._frame_commit_pending = False
        self._picking_white_balance = False
        self.preview_area.set_picking_enabled(False)
        self._stabilizing.clear()
        self._pump_crash_logged = False
        self._reference_coin_key = None
        if self.live_view_widget is not None:
            self.live_view_widget.set_reference_coin(None)
        self.go_to_name_edit.setVisible(False)
        self.rename_edit.setVisible(False)
        self._rename_mode = None
        self.histogram_widget.set_pixels(None)
        self._reset_highlights()
        self.name_label.setText("")
        self.confidence_label.setText("")
        self.status_label.setText("")

    def take_storage_notice(self) -> str:
        """What the last capture could not write, told once on the next screen."""
        notice, self._storage_notice = self._storage_notice, ""
        return notice

    def _pump(self) -> None:
        if self.session is None:
            return
        # A newly-arrived, stabilized file can implicitly validate whatever
        # is still `current` inside this very `pump()` call — a rotation or
        # crop edit still only debounced in this screen's own state (not yet
        # committed to `session`) would then export with the stale,
        # pre-edit value. `before_finalize_current` flushes it, but only on
        # the (rare) tick where that's actually about to happen: flushing
        # unconditionally on every tick — this runs every ~100 ms — would
        # cut the debounce down to that same ~100 ms and defeat it entirely.
        try:
            events = self.session.pump(
                time.monotonic(), before_finalize_current=self._flush_pending_edits
            )
        except Exception:
            self._handle_pump_crash()
            return
        self._pump_crash_logged = False
        if self._pump_disk_crash and not self.session.disk_trouble:
            self._pump_disk_crash = False
            self._clear_warning(_CODE_DISK, (None,))  # that banner names no action
        self._dispatch(events)
        try:
            self._follow_held_frames()
        except Exception:
            self._handle_pump_crash()
            return
        self._follow_storage_warning()
        self._refresh_banner()
        self._refresh_preview_state()
        self._refresh_reference_coin()
        self._check_capture_trigger_timeout()
        self.queue_changed.emit()

    def _follow_storage_warning(self) -> None:
        """Says which folder cannot be written; gone as soon as it is written again."""
        folder = self.session.unwritable_folder
        if folder is None:
            warning, self._storage_warning = self._storage_warning, None
            shown = self._last_warning is not None and self._last_warning[1] is warning
            if warning is not None and shown:
                self._hide_warning_banner()
        elif self._storage_warning is None or (
            # Another warning took its place and has gone since: the trouble lasts.
            self.warning_banner_widget.isHidden()
            and self._last_warning is not None
            and self._last_warning[1] is not self._storage_warning
        ):
            self._storage_warning = {"message": t("capture.folder_unwritable", folder=folder)}
            self._show_warning_banner(_CODE_UNWRITABLE, self._storage_warning)

    def _refresh_reference_coin(self) -> None:
        """Circle of the first face on the live view while the second one is to be shot.
        Read from the journal when the image at hand changes, never per frame."""
        widget = self.live_view_widget
        if widget is None:
            return
        session = self.session
        key = None
        if session is not None and self._is_master:
            current = session.state.current_image
            key = (
                id(session),
                session.state.current_idno,
                session.state.chart_armed,
                current.assigned_name if current is not None else None,
                self._current_coin is not None,
                len(session.inventory.rows),
            )
        if key == self._reference_coin_key:
            return
        self._reference_coin_key = key
        reference = None
        if session is not None and key is not None:
            try:
                found = session.first_face_coin()
            except Exception:
                get_logger().exception("reading the first face's coin failed")
                found = None
            if found is not None:
                coin, size = found
                width, height = size or self._current_reference_size
                if width > 0 and height > 0:
                    reference = (coin.cx / width, coin.cy / height, coin.diameter / 2 / height)
        widget.set_reference_coin(reference)

    def _handle_pump_crash(self) -> None:
        """`session.pump()` drives every automatic step (detection, ingestion,
        exports) off this timer; if it ever raises, PySide6 swallows the
        exception at the Qt slot boundary and simply calls this timer again
        on schedule — nothing here would otherwise tell the operator
        anything actually stopped, and this project's desktop launcher
        routes stderr to `/dev/null`, so the traceback itself would
        otherwise vanish completely. Logged and journaled once per episode
        (silenced again the moment a `pump()` call succeeds) rather than on
        every ~100 ms tick, which would flood both."""
        if self._pump_crash_logged:
            return
        self._pump_crash_logged = True
        error = sys.exc_info()[1]
        get_logger().exception("pump() raised unexpectedly — automatic processing stalled")
        if self.session is not None:
            self.session.journal.log(
                "SYSTEM",
                "error",
                level="critical",
                details={"code": _CODE_PUMP_FAILED},
                result="error",
            )
        code, details = _CODE_PUMP_FAILED, {}
        if isinstance(error, OSError) and self.session is not None:  # retried every tick
            path = error.filename
            folder = str(Path(path).parent if path else self.session.paths.root)
            code, details = _CODE_DISK, {"folder": folder, "error": error.strerror or str(error)}
            self._pump_disk_crash = True
        self._set_status(format_warning(code, details))
        self._show_warning_banner(code, details)

    def _check_capture_trigger_timeout(self) -> None:
        """E-22: a remote trigger confirmed camera-side, but its file never
        showed up (card full/missing, `capturetarget` mismatch). Cleared as
        soon as a new file is detected (`ImageDetected`, `_handle_event`),
        so this only ever fires on genuine silence."""
        if self._capture_trigger_deadline is None:
            return
        if time.monotonic() < self._capture_trigger_deadline:
            return
        self._clear_capture_trigger_deadline()
        self._set_status(format_warning(_CODE_CAPTURE_TIMEOUT, {}))
        self._show_warning_banner(_CODE_CAPTURE_TIMEOUT, {})

    def _clear_capture_trigger_deadline(self) -> None:
        self._capture_trigger_deadline = None
        if self.live_view_widget is not None:
            self.live_view_widget.clear_capturing()

    def _flush_pending_edits(self) -> None:
        self._commit_pending_rotation()
        self._commit_pending_frame()

    def _dispatch(self, events: list[SessionEvent]) -> None:
        """Routes session-returned events to the same handler `_pump()` uses.

        Every `CaptureSession` action called directly from this screen
        (reject, validate, rotate, resolve conflict, resume, …) can — like
        `pump()` — surface a conflict panel or a critical/warning banner as
        a *side effect* of what it does internally (e.g. draining a paused
        queue). Those events must reach `_handle_event` exactly like the
        ones from the polling loop, or they're silently lost.
        """
        for event in events:
            self._handle_event(event)

    def _handle_event(self, event: object) -> None:
        if isinstance(event, ImageDetected):
            self._stabilizing.add(event.path)
            if self._capture_trigger_deadline is not None:
                self._clear_capture_trigger_deadline()
        elif isinstance(event, ImageStabilized | StabilizationTimedOut):
            self._stabilizing.discard(event.path)
        elif isinstance(event, ImageRejected):
            self._set_status(t("capture.status_rejected", name=event.name))
        elif isinstance(event, NameConflictDetected):
            self._set_status(t("capture.status_conflict", name=event.name))
            self._show_conflict_panel(event)
        elif isinstance(event, CriticalError):
            self._set_status(_critical_text(event.code, event.details))
            if event.code == "E-12":
                # Handled inline (name field), not the blocking banner —
                # the operator can resolve it in one keystroke without
                # leaving the capture screen to edit the CSV externally.
                self._open_exhaustion_name_field()
            else:
                self._show_critical_banner(event.code, event.details)
        elif isinstance(event, CriticalResolved):
            self._hide_critical_banner()
            if event.code != "E-13":
                self._set_status(t("capture.processing_resumed"))
        elif isinstance(event, WarningCleared):
            self._clear_warning(event.code, event.actions)
        elif isinstance(event, WarningEvent):
            self._set_status(format_warning(event.code, event.details))
            self._show_warning_banner(event.code, event.details)
            if event.code == "E-27":
                self.idno.set_attention(True)
        elif isinstance(event, IdnoChanged | IdnoConfirmed | ChartArmedChanged):
            self.idno.handle_idno_event(event)
        elif isinstance(event, SeriesResetRequested | SeriesResetExpired | SeriesResetDone):
            self.idno.handle_series_reset_event(event)
        elif isinstance(event, ImageErrored):
            self._set_status(t("capture.status_image_errored", name=event.name, code=event.code))
        elif isinstance(event, ImageStateChanged) and event.new == "COMPLETED":
            self._set_status(t("capture.status_export_done", name=event.name))
        elif isinstance(event, ImageStateChanged) and event.new == "VALIDATED":
            if self._frame_pending and event.name == self._loaded_preview_for:
                self._hold_preview_worker(event.name)

    def _tell_validated_before_frame(self, name: str, reason: str) -> None:
        """The image that went without its frame is named, with what to do."""
        try:
            self.session.journal.log(
                "CAPTURE",
                "validated_before_frame",
                image=name,
                level="warn",
                details={"reason": reason},
            )
        except Exception:
            get_logger().exception("journaling the missing frame of %s failed", name)
        message = t(
            "capture.frame_missed",
            name=name,
            key=self._shortcuts[CAPTURE]["recompute_frame"],
        )
        self._show_warning_banner(t("capture.frame_missed_title"), {"message": message})

    # --- persistent banners ----------------------------------------------------

    def _show_warning_banner(self, code: str, details: dict[str, object]) -> None:
        """Warning (yellow): persistent until the operator dismisses it (×) or
        acts on it, clickable elsewhere on the row for detail.

        Only one banner shown at a time (most recent warning) rather than a
        stack per code: real warnings are rare, a full queue would be
        unwarranted complexity here. Some warnings (e.g. E-15, a growing
        export queue) can legitimately stay relevant for a while — dismissal
        is a deliberate operator action, never an automatic timeout, so it's
        never missed and never stuck either.
        """
        self._last_warning = (code, details)
        self.warning_banner.setText(format_warning(code, details))
        self.idno.warning_shown(code)
        self.warning_banner_widget.setVisible(True)

    def _hide_warning_banner(self) -> None:
        self.warning_banner_widget.setVisible(False)

    def _clear_warning(self, code: str, actions: tuple[str | None, ...]) -> None:
        """Takes down the banner of `code` for `actions`, when it is still the one shown."""
        if self._last_warning is None:
            return
        shown, details = self._last_warning
        if shown == code and details.get("action") in actions:
            self._hide_warning_banner()

    def _show_warning_detail(self) -> None:
        if self._last_warning is None:
            return
        code, details = self._last_warning
        QMessageBox.information(self, code, format_warning(code, details))

    def _show_critical_banner(self, code: str, details: dict[str, object] | None = None) -> None:
        self.critical_banner_label.setText(_critical_text(code, details or {}))
        self._critical_code = code
        self.resume_button.setText(
            t("capture.overwrite_inventory" if code == "E-13" else "capture.resume_processing")
        )
        self.critical_banner.setVisible(True)
        self.resume_button.setFocus()

    def _hide_critical_banner(self) -> None:
        if self.resume_button.hasFocus():
            self.setFocus()  # hiding it would hand the focus to the next field
        self.critical_banner.setVisible(False)

    def _on_resume_processing(self) -> None:
        """Critical banner button — Enter also triggers it (default button).

        E-13 (inventory modified elsewhere): overwrites the file with the
        session's state; the other codes resume the suspended processing.
        """
        session = self.session
        if session is None:
            return
        self._hide_critical_banner()  # first: whatever still holds raises it again
        try:
            if self._critical_code == "E-13":
                self._dispatch(session.force_overwrite_inventory())
            else:
                self._dispatch(session.resume_from_critical())
        except Exception:
            self.critical_banner.setVisible(True)
            self._handle_pump_crash()
            return
        self._refresh_banner()
        self._refresh_preview_state()

    def _show_recovery_report(self, report: RecoveryReport) -> None:
        """Recovery panel shown after an unclean shutdown."""
        if report.is_empty:
            return
        QMessageBox.information(
            self,
            t("capture.recovery_report_title"),
            "\n".join(localized(line) for line in report.summary_lines()),
        )

    # --- banner + preview ------------------------------------------------------

    def _refresh_banner(self) -> None:
        session = self.session
        if session is None:
            return
        current = session.state.current_image
        self.name_label.setText(current.assigned_name if current else "")

        total = len(session.inventory.rows)
        done = sum(1 for row in session.inventory.rows if row[STATUS_COLUMN] == "done")
        pct = round(100 * done / total) if total else 0
        self.progress_label.setText(t("capture.progress", done=done, total=total, pct=pct))

        # An idno campaign has no list to follow: its next name is shown by the idno field.
        next_name = None if self.idno.by_idno else session.inventory.current_name()
        self.next_label.setText(t("capture.next", name=next_name) if next_name else "")
        self.queue_label.setText(t("capture.queue", count=len(session.export_queue)))

        self._update_confidence_label()
        self._set_mode(session.paused)
        self.idno.refresh_status()
        self.idno.refresh_warning()

    def _update_confidence_label(self) -> None:
        frame = self._current_frame_result
        if frame is None:
            if self._frame_detecting:
                self.confidence_label.setText(t("capture.frame_detecting"))
                _set_role(self.confidence_label, "secondary")
            else:
                self.confidence_label.setText("")
            return
        if self._is_master:
            side_px = round(frame.width * self._current_preview_scale_factor)
            self.confidence_label.setText(t("capture.frame_square", side=side_px))
            _set_role(self.confidence_label, "ok")
            return
        label = _LEVEL_LABELS.get(frame.level)
        if label is None:  # a level of another mode: nothing to say of it
            self.confidence_label.setText("")
            return
        key, role = label
        self.confidence_label.setText(t(key, score=format_number(frame.confidence, ".2f")))
        _set_role(self.confidence_label, role)

    @property
    def _is_master(self) -> bool:
        return self.session is not None and self.session.campaign.mode == MODE_MASTER

    def _refresh_preview_state(self) -> None:
        session = self.session
        if session is None:
            return
        current = session.state.current_image
        if current is not None:
            if self._loaded_preview_for != current.assigned_name:
                self._load_preview(current.assigned_name, current.extension)
            return

        self._loaded_preview_for = None
        self._current_frame_result = None
        self._end_frame_wait()
        self._cancel_superseded_detection()
        self.histogram_widget.set_pixels(None)
        self._reset_highlights()
        if self._stabilizing:
            name = next(iter(self._stabilizing)).name
            self.preview_area.show_stabilizing(name)
        else:
            waiting_name = (
                self.idno.next_name if self.idno.by_idno else session.inventory.current_name()
            )
            self.preview_area.show_waiting(waiting_name or "")

    def _load_preview(self, name: str, extension: str, *, journal_action: str = "auto") -> None:
        assert self.session is not None
        # Defense in depth: finalize/reject already flush a pending rotation
        # or crop edit before the cursor moves on, but never let one linger
        # onto a different image's export regardless of how we got here.
        self._flush_pending_edits()
        # Each new image starts back in plain negative view — master preview
        # is a per-image check, not a standing preference to carry forward.
        self._master_preview_active = False
        self._loaded_preview_for = name
        self._current_frame_result = None
        self._current_coin = None
        self._current_coin_error = ""
        self._load_number += 1
        number = self._load_number
        self._end_frame_wait()
        self._cancel_superseded_detection()
        self._update_confidence_label()
        self._reset_highlights()
        self.preview_area.show_processing(name)
        raw_path = self.session.paths.raw_dir / f"{name}{extension}"

        # No parent widget: detection can take over a second (rescue on an
        # unreadable negative), and Qt aborts the process outright if a
        # QThread is destroyed while still running. Parenting it to this
        # screen would let a window close mid-detection do exactly that.
        worker = PreviewWorker(
            raw_path,
            self._decoder,
            self.session.campaign.framing,
            # `master`: no negative frame to detect, the coin is found instead.
            skip_detection=self._is_master,
            user_wb=self.session.campaign.imaging.white_balance,
            measure_highlights=True,
            find_coin=self._is_master and self.session.campaign.master.auto_center,
            slots=self._detection_slots,
        )
        worker.highlights_measured.connect(
            lambda stats, n=name: self._on_highlights_measured(stats, n)
        )
        worker.highlights_failed.connect(lambda error, n=name: self._on_highlights_failed(error, n))
        # Target name is bound into the connection closure, not re-read from
        # `self._loaded_preview_for` when the signal fires: if another image
        # was already loaded in the meantime, that field would have changed
        # and the (stale) result would otherwise land on the wrong image.
        self._frame_pending = worker.detects_frame
        if self._frame_pending:
            self.session.expect_frame(name)
        worker.preview_ready.connect(
            lambda result, n=name, i=number: self._on_preview_before_frame(result, n, i)
        )
        worker.succeeded.connect(
            lambda result, n=name, ja=journal_action, i=number: self._on_preview_ready(
                result, n, ja, i
            )
        )
        worker.failed.connect(lambda error, i=number: self._on_preview_failed(error, i))
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(lambda w=worker: self._clear_preview_worker(w))
        self._preview_worker = worker
        self._preview_journal_action = journal_action
        worker.start()

    def _cancel_superseded_detection(self) -> None:
        """A detection still waiting its turn for a result nobody will use is skipped."""
        worker = self._preview_worker
        if worker is not None and not any(j.worker is worker for j in self._held_frames.values()):
            worker.cancel()

    def _clear_preview_worker(self, worker: PreviewWorker) -> None:
        # `deleteLater` (connected alongside this) only runs once the event
        # loop gets to it — `self._preview_worker` must stop pointing at the
        # worker the instant it actually finishes, not after, or a shutdown
        # check landing in between would touch an already-deleted C++ object.
        if not shiboken6.isValid(self):
            return
        for number, job in list(self._held_frames.items()):
            if job.worker is worker:  # ended without delivering anything
                self._deliver_held_frame(number, worker.result)
        if self._preview_worker is worker:
            self._preview_worker = None
            if self._frame_pending:
                # Ended without delivering anything: stop waiting, keep the image.
                get_logger().error("preview worker ended without a result")
                self._give_up_current_frame()
                if self._end_frame_wait():
                    self._set_status(self._validation_dropped_text())
                self._update_confidence_label()

    def _give_up_current_frame(self) -> None:
        if self.session is not None and self._loaded_preview_for is not None:
            self.session.give_up_frame(self._loaded_preview_for)

    def _is_awaited(self, name: str, number: int) -> bool:
        """True while what load `number` delivers is still about the image at hand."""
        return number == self._load_number and self._is_current_image(name)

    def _on_preview_before_frame(self, result: PreviewResult, name: str, number: int) -> None:
        """The image, shown while its frame is still being computed."""
        if not self._is_awaited(name, number) or not self._frame_pending:
            return
        self._current_preview_pixels = result.preview.pixels
        self._current_preview_scale_factor = result.preview.scale_factor
        self._current_reference_size = _reference_size(result.preview)
        self._frame_detecting = True
        self._display_current_preview()
        self._update_confidence_label()
        if self._veil_until_framed:
            self.preview_area.show_veil(t("capture.frame_veil"))
            self._veil_timer.start(round(_VEIL_TIMEOUT_S * 1000))

    def set_veil_until_framed(self, enabled: bool) -> None:
        self._veil_until_framed = enabled
        if not enabled:
            self._lift_veil()

    def _lift_veil(self, *, fade: bool = False) -> None:
        self._veil_timer.stop()
        self.preview_area.lift_veil(fade=fade)

    def _on_veil_timeout(self) -> None:
        """A detection that never answers: the photo is shown, and said to be without frame."""
        if not self.preview_area.is_veiled:
            return
        self._lift_veil()
        name = self._loaded_preview_for
        try:
            get_logger().warning("frame of %s still not found: veil lifted", name)
            if self.session is not None:
                self.session.journal.log("CAPTURE", "frame_late", image=name, level="warn")
        except Exception:
            get_logger().exception("journaling the late frame of %s failed", name)
        key = self._shortcuts[CAPTURE]["recompute_frame"]
        self._late_frame_warning = {"message": t("capture.frame_late", key=key)}
        self._show_warning_banner(t("capture.frame_late_title"), self._late_frame_warning)

    def _clear_late_frame_warning(self) -> None:
        late, self._late_frame_warning = self._late_frame_warning, None
        if late is not None and self._last_warning is not None and self._last_warning[1] is late:
            self._hide_warning_banner()

    def _end_frame_wait(self, *, fade: bool = False) -> bool:
        """Stops waiting for a frame; True if a validation was waiting for it."""
        self._lift_veil(fade=fade)
        self._clear_late_frame_warning()
        asked = self._validate_when_framed
        self._frame_pending = False
        self._frame_detecting = False
        self._validate_when_framed = False
        return asked

    def _on_preview_ready(
        self, result: PreviewResult, name: str, journal_action: str, number: int
    ) -> None:
        # This screen may have been torn down (e.g. app closed) before detection
        # — rescue in particular can run a second or more — finished; the worker
        # outlives it by design (never destroyed while running), and the image
        # may have changed (validated/rejected) meanwhile.
        if shiboken6.isValid(self) and number in self._held_frames:
            self._deliver_held_frame(number, result)  # already validated
            return
        if not self._is_awaited(name, number):
            return
        validate = self._end_frame_wait(fade=True)
        self._mark_frame_seen(name)
        self._current_frame_result = result.frame
        self._current_preview_pixels = result.preview.pixels
        self._current_preview_scale_factor = result.preview.scale_factor
        self._current_reference_size = _reference_size(result.preview)
        if self._is_master:
            self._current_coin = result.coin
            self._current_coin_error = result.coin_error
            self._apply_master_frame(name, coin=result.coin, failure=result.coin_error)
            return
        self._display_current_preview()
        self._update_confidence_label()
        if result.frame is not None:
            self._apply_frame_result(name, journal_action, result.frame)
        if validate:
            # Validated from under the wait: it leaves the screen with its frame unseen.
            self._mark_frame_unseen(name)
            self.finalize_current()

    def _on_preview_failed(self, error: str, number: int) -> None:
        if shiboken6.isValid(self) and number in self._held_frames:
            self._deliver_held_frame(number, None)
            return
        if not shiboken6.isValid(self) or number != self._load_number:
            return  # see `_on_preview_ready`
        if self._frame_pending:
            self._give_up_current_frame()
        validate = self._end_frame_wait()
        self._update_confidence_label()
        self.preview_area.show_message(t("capture.preview_unavailable", error=error))
        self.histogram_widget.set_pixels(None)
        self._reset_highlights()
        if validate:
            self._set_status(self._validation_dropped_text())

    def _validation_dropped_text(self) -> str:
        key = self._shortcuts[CAPTURE]["finalize"]
        return t("capture.status_validation_dropped", key=key)

    # --- RAW highlight measurement ---------------------------------------------

    def _reset_highlights(self) -> None:
        self.highlights_label.setText("")
        _set_role(self.highlights_label, "secondary")
        self.histogram_widget.set_highlights_clipped(False)

    def _is_current_image(self, name: str) -> bool:
        if not shiboken6.isValid(self) or self.session is None:
            return False
        current = self.session.state.current_image
        return current is not None and current.assigned_name == name

    def _on_highlights_measured(self, stats: HighlightStats | None, name: str) -> None:
        if not self._is_current_image(name):
            return  # image already changed before the measurement finished
        if stats is None:
            return  # not a RAW mosaic (raster file): nothing to measure
        clipped = stats.over(self._highlight_clip_pct)
        self.histogram_widget.set_highlights_clipped(bool(clipped))
        if clipped:
            channels = ", ".join(
                t("capture.highlights_channel", channel=c, share=_format_share(v))
                for c, v in clipped.items()
            )
            self.highlights_label.setText(t("capture.highlights_clipped", channels=channels))
            _set_role(self.highlights_label, "warning")
        else:
            self.highlights_label.setText(t("capture.highlights_ok"))
            _set_role(self.highlights_label, "secondary")

    def _on_highlights_failed(self, error: str, name: str) -> None:
        # Already logged by the worker; the operator must not read the absence
        # of an alert as "no clipping".
        if not self._is_current_image(name):
            return
        self.highlights_label.setText(t("capture.highlights_unmeasured"))
        _set_role(self.highlights_label, "warning")

    def _load_preview_known_frame(self, name: str, extension: str, framing: FramingState) -> None:
        """Loads the preview for a reopened image (history panel) without re-detecting.

        Unlike `_load_preview`, the frame is already known (session history)
        and must not be replaced by a fresh, possibly different detection.
        """
        assert self.session is not None
        self._loaded_preview_for = name
        self._current_frame_result = None
        self._load_number += 1
        number = self._load_number
        self._end_frame_wait()
        self._cancel_superseded_detection()
        self._update_confidence_label()
        self._reset_highlights()
        raw_path = self.session.paths.raw_dir / f"{name}{extension}"

        # No parent widget: same reasoning as `_load_preview` — a QThread
        # destroyed mid-run (window closing while this is still reading the
        # RAW file) aborts the process rather than raising a catchable error.
        worker = PreviewWorker(
            raw_path,
            self._decoder,
            self.session.campaign.framing,
            skip_detection=True,
            user_wb=self.session.campaign.imaging.white_balance,
            measure_highlights=True,
        )
        worker.highlights_measured.connect(
            lambda stats, n=name: self._on_highlights_measured(stats, n)
        )
        worker.highlights_failed.connect(lambda error, n=name: self._on_highlights_failed(error, n))
        worker.succeeded.connect(
            lambda result, n=name, f=framing, i=number: self._on_known_frame_preview_ready(
                result, n, f, i
            )
        )
        worker.failed.connect(lambda error, i=number: self._on_preview_failed(error, i))
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(lambda w=worker: self._clear_preview_worker(w))
        self._preview_worker = worker
        worker.start()

    def _on_known_frame_preview_ready(
        self, result: PreviewResult, name: str, framing: FramingState, number: int
    ) -> None:
        if not self._is_awaited(name, number):
            return  # see `_on_preview_ready`
        self._mark_frame_seen(name)
        self._current_preview_pixels = result.preview.pixels
        self._current_preview_scale_factor = result.preview.scale_factor
        self._current_reference_size = _reference_size(result.preview)
        # `framing` is in full-resolution (reference) space, same as what
        # `_to_reference_space` produces — inverted here to redraw the
        # overlay at preview resolution.
        scale = result.preview.scale_factor
        self._current_frame_result = FrameResult(
            x=round(framing.x / scale),
            y=round(framing.y / scale),
            width=round(framing.width / scale),
            height=round(framing.height / scale),
            angle_deg=framing.angle_deg,
            confidence=framing.confidence,
            level="manual",
            components=ConfidenceComponents(0.0, 0.0, 0.0, 0.0, 0.0),
        )
        self._display_current_preview()
        self._update_confidence_label()

    # --- master preview (T key) -------------------------------------------------

    def toggle_master_preview(self) -> None:
        """Toggles the "frame applied" render (T key)."""
        if self._current_preview_pixels is None:
            return
        self._master_preview_active = not self._master_preview_active
        self._display_current_preview()

    # --- cycle preview (K key) ---------------------------------------------------

    def cycle_preview_action(self, *, direction: int = 1) -> None:
        """K key: negative ↔ master (Shift+K: the other way around) — a
        2-state cycle, same underlying toggle as T. Positive judgment no
        longer lives in capture at all: tonal review
        happens post-capture, in the dedicated calibration screen."""
        if self._current_preview_pixels is None:
            return
        self._master_preview_active = not self._master_preview_active
        self._display_current_preview()

    def _display_current_preview(self) -> None:
        """Switches between negative / master (T) preview in the same area."""
        pixels = self._current_preview_pixels
        if pixels is None:
            return
        if self._master_preview_active:
            image = self._render_master_preview(pixels)
            self.preview_area.show_image(image)
            self.preview_area.set_frame_overlay(None)  # frame is already applied, no need to repeat
        else:
            rotation_deg = self._effective_rotation_deg()
            rotated_pixels, rotated_frame = _rotated_for_display(
                pixels, self._current_frame_result, rotation_deg
            )
            self.preview_area.show_image(rotated_pixels)
            self.preview_area.set_frame_overlay(rotated_frame)
            # Negative view only — deliberately not refreshed when toggled to
            # master (T), a differently-cropped view the histogram isn't
            # meant to track.
            self.histogram_widget.set_pixels(rotated_pixels)

    def _render_master_preview(self, preview_pixels: np.ndarray) -> np.ndarray:
        """Preview with the frame *and rotation* applied, on the preview already in
        memory — no RAW redecode.

        Same geometry logic as the real export (`imaging.geometry.apply_geometry`,
        reused as-is), but always in `native` mode: this toggle shows the
        crop/deskew/rotation, not the campaign's `fixed` scaling, which
        wouldn't make sense at preview resolution.

        Falls back to a whole-image `FrameGeometry` (width/height 0) rather
        than bailing out to the raw, unrotated `preview_pixels` when no frame
        is available yet (detection disabled, or still running in the
        background): `apply_geometry` already turns a degenerate frame into
        "crop = whole image" — dropping straight to `preview_pixels` here
        used to also skip the rotation, which is the one thing this preview
        exists to show.
        """
        current = self.session.state.current_image if self.session is not None else None
        if current is None:
            return preview_pixels
        frame = self._current_frame_result
        geometry = apply_geometry(
            preview_pixels,
            FrameGeometry(
                x=frame.x if frame is not None else 0,
                y=frame.y if frame is not None else 0,
                width=frame.width if frame is not None else 0,
                height=frame.height if frame is not None else 0,
                angle_deg=frame.angle_deg if frame is not None else 0.0,
            ),
            rotation_deg=current.rotation_deg,
            size_mode="native",
        )
        return geometry.pixels

    def _apply_frame_result(self, name: str, journal_action: str, frame: FrameResult) -> None:
        session = self.session
        if session is None:
            return
        events: list[SessionEvent] = []
        with contextlib.suppress(IllegalTransitionError):
            events = session.apply_frame(
                name,
                **_frame_record(frame, self._current_preview_scale_factor, journal_action),
            )
        self._dispatch(events)

    def _apply_master_frame(
        self,
        name: str,
        *,
        coin: CoinDetection | None = None,
        failure: str = "",
        trigger: str = "",
        initial: bool = False,
    ) -> None:
        """`master`: the frame centered on `coin` (side of the number), else the previous
        frame; with `initial`, the campaign's initial square. Applied and shown."""
        session = self.session
        if session is None or self._current_preview_pixels is None:
            return
        size = self._current_reference_size
        proposal = None
        events: list[SessionEvent] = []
        with contextlib.suppress(IllegalTransitionError):
            if initial:
                x, y, side = session.master_square(size, initial=True)
                events = session.apply_frame(
                    name,
                    x=x,
                    y=y,
                    width=side,
                    height=side,
                    angle_deg=0.0,
                    confidence=1.0,
                    source="reused",
                    journal_action="recomputed",
                    level="reused",
                    image_size=size,
                )
            else:
                try:
                    proposal, events = session.apply_master_detection(
                        name, size, coin, failure=failure, trigger=trigger
                    )
                except IllegalTransitionError:
                    raise
                except Exception as exc:
                    # Qt swallows an exception at the slot boundary: keep the previous frame,
                    # journal it and say so, rather than leave the image without a frame.
                    get_logger().exception("centering on the coin failed on %s", name)
                    message = f"{type(exc).__name__}: {exc}"
                    try:
                        proposal, events = session.apply_master_detection(
                            name, size, None, failure=message, trigger=trigger
                        )
                    except IllegalTransitionError:
                        raise
                    except Exception as fallback_exc:
                        # Not even the previous frame could be applied: the shot goes on
                        # with the frame in place, and the operator is told.
                        get_logger().exception("keeping the previous frame failed on %s", name)
                        self._journal_frame_failure(name, message, fallback_exc)
                        self._set_status(t("capture.status_frame_failed", error=message))
        self._dispatch(events)
        self._show_session_frame(name, level="reused" if proposal is None else proposal.action)
        if proposal is not None and not proposal.centered and session.campaign.master.auto_center:
            self._set_status(t("capture.status_coin_not_found", reason=proposal.reason))

    def _journal_frame_failure(self, name: str, first: str, second: Exception) -> None:
        """JSONL trace of a frame that could not be applied (the technical log has the trace)."""
        if self.session is None:
            return
        try:
            self.session.journal.log(
                "FRAMING",
                "center_failed",
                image=name,
                level="error",
                details={"first": first, "then": f"{type(second).__name__}: {second}"},
                result="error",
            )
        except Exception:
            get_logger().exception("journaling the frame failure of %s failed", name)

    def _show_session_frame(self, name: str, *, level: str) -> None:
        """Shows the frame the session holds for `name` (it may have squared or bounded it)."""
        current = self.session.state.current_image if self.session is not None else None
        if current is None or current.assigned_name != name:
            return
        framing = current.framing
        scale = self._current_preview_scale_factor
        self._current_frame_result = FrameResult(
            x=round(framing.x / scale),
            y=round(framing.y / scale),
            width=round(framing.width / scale),
            height=round(framing.height / scale),
            angle_deg=framing.angle_deg,
            confidence=framing.confidence,
            level=level,
            components=ConfidenceComponents(0.0, 0.0, 0.0, 0.0, 0.0),
        )
        self._display_current_preview()
        self._update_confidence_label()

    def recompute_frame(self) -> None:
        """C key: reruns automatic frame detection (`master`: recenters on the coin, or back
        to the initial square when none was found)."""
        session = self.session
        current = session.state.current_image if session is not None else None
        if session is None or current is None:
            return
        if self._is_master:
            self._flush_pending_edits()
            coin = self._current_coin
            if coin is not None and coin.confident and session.campaign.master.auto_center:
                self._apply_master_frame(current.assigned_name, coin=coin, trigger="recompute")
            else:
                self._apply_master_frame(current.assigned_name, initial=True)
            return
        self._load_preview(current.assigned_name, current.extension, journal_action="recomputed")

    # --- status line -------------------------------------------------------

    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)
        self._status_timer.start(_STATUS_MESSAGE_DURATION_MS)

    def show_status_message(self, text: str) -> None:
        """Message passager sur la ligne d'état de la console, effacé seul."""
        self._set_status(text)

    def _set_mode(self, paused: bool) -> None:
        if paused:
            self.mode_label.setText(t("capture.mode_pause"))
            _set_role(self.mode_label, "warning")
        else:
            self.mode_label.setText(t("capture.mode_capture"))
            _set_role(self.mode_label, "ok")

    # --- keyboard shortcuts, CAPTURE context ------------------------------------

    def event(self, event: QEvent) -> bool:
        # `Tab` never reaches `keyPressEvent` under Qt's default focus
        # policy — `QWidget` intercepts it here, in `event()`, for focus
        # traversal, before a key event is even dispatched. Only swallowed
        # when some capture action is actually bound to it right now (so an
        # operator who remaps it away gets ordinary Tab navigation back),
        # and only outside the text-field/conflict contexts, which need
        # their own (unrelated) Tab-based navigation untouched.
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() == Qt.Key.Key_Tab
            and self._pending_conflict is None
            and not (self.go_to_name_edit.isVisible() and self.go_to_name_edit.hasFocus())
            and not (self.rename_edit.isVisible() and self.rename_edit.hasFocus())
            and not self.idno.field_focused()
            and "Tab" in self._shortcuts[CAPTURE].values()
        ):
            self.keyPressEvent(event)
            return True
        if event.type() == QEvent.Type.KeyPress and self._refuse_suspended_shot(event):
            return True
        return super().event(event)

    def _refuse_suspended_shot(self, event: QEvent) -> bool:
        """The shutter key while processing is suspended: no photo, and it is said."""
        if (
            not isinstance(event, QKeyEvent)
            or self.session is None
            or not self.session.exports_suspended
            or self._camera_controller is None
            or isinstance(self.focusWidget(), QLineEdit)
            and self.focusWidget().hasFocus()
            or not matches(event, self._shortcuts[CAPTURE]["trigger_capture"])
        ):
            return False
        if not event.isAutoRepeat():
            key = display_key(self._shortcuts[CAPTURE]["trigger_capture"])
            self._set_status(t("capture.suspended_no_shot", key=key))
        event.accept()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        # See `_suppress_next_capture_key`'s own comment: this is the same
        # Return key event a text field's `returnPressed` already acted on,
        # arriving here because `QLineEdit` leaves it unaccepted.
        if self._suppress_next_capture_key:
            self._suppress_next_capture_key = False
            event.accept()
            return

        # Context priority order: text field > conflict > capture. Single
        # handler, no scattered `QShortcut` instances.
        if self.idno.field_focused():
            if not self.idno.handle_key(event):
                super().keyPressEvent(event)
            return

        # Before any other field or panel: a barcode reading starts with this key, and
        # must never be typed elsewhere.
        if self.take_idno_key(event):
            return

        if self.go_to_name_edit.isVisible() and self.go_to_name_edit.hasFocus():
            if event.key() == Qt.Key.Key_Escape:
                self._close_go_to_name()
                event.accept()
                return
            super().keyPressEvent(event)
            return

        if self.rename_edit.isVisible() and self.rename_edit.hasFocus():
            if event.key() == Qt.Key.Key_Escape:
                self._close_rename()
                event.accept()
                return
            super().keyPressEvent(event)
            return

        if self._pending_conflict is not None:
            self._handle_conflict_key(event)
            return

        if self._picking_white_balance and event.key() == Qt.Key.Key_Escape:
            self.toggle_white_balance_picker()
            event.accept()
            return

        # Escape outside the idno field first disarms an armed colour chart; the next
        # Escape stops the capture as usual.
        if (
            self.idno.by_idno
            and event.key() == Qt.Key.Key_Escape
            and self.session is not None
            and self.session.state.chart_armed
        ):
            self.toggle_chart()
            event.accept()
            return

        # Plain arrows, +/-/=, and Ctrl+arrows are reserved (shortcuts.py:
        # `_CAPTURE_RESERVED`) and always active — the crop's move/resize/
        # deskew, not a remappable pick-a-letter shortcut.
        key = event.key()
        modifiers = event.modifiers()
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        if ctrl and key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            step_deg = (10 if shift else 1) * 0.1
            self._rotate_frame(step_deg if key == Qt.Key.Key_Right else -step_deg)
        elif key == Qt.Key.Key_Left:
            self._nudge_frame(dx=-(10 if shift else 1))
        elif key == Qt.Key.Key_Right:
            self._nudge_frame(dx=(10 if shift else 1))
        elif key == Qt.Key.Key_Up:
            self._nudge_frame(dy=-(10 if shift else 1))
        elif key == Qt.Key.Key_Down:
            self._nudge_frame(dy=(10 if shift else 1))
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self._resize_frame(1 + (0.05 if shift else 0.01))
        elif key == Qt.Key.Key_Minus:
            self._resize_frame(1 - (0.05 if shift else 0.01))
        else:
            actions = self._shortcuts[CAPTURE]
            if matches(event, actions["finalize"]):
                self.finalize_current()
            elif matches(event, actions["reject"]):
                self.reject_current_image()
            elif matches(event, actions["rotate"]):
                self.rotate_image_action()
            elif matches_shifted(event, actions["rotate"]):
                self.rotate_image_action(direction=-1)
            elif matches(event, actions["recompute_frame"]):
                self.recompute_frame()
            elif matches(event, actions["toggle_guides"]):
                self._toggle_guides()
            elif matches(event, actions["master_preview"]):
                self.toggle_master_preview()
            elif matches(event, actions["cycle_preview"]):
                self.cycle_preview_action()
            elif matches_shifted(event, actions["cycle_preview"]):
                self.cycle_preview_action(direction=-1)
            elif self.idno.by_idno and matches(event, actions["mark_chart"]):
                self.toggle_chart()
            elif matches(event, actions["toggle_center_cross"]):
                self.toggle_live_view_guide()
            elif matches(event, actions["cycle_live_view_gain"]):
                self.cycle_live_view_gain()
            elif matches(event, actions["toggle_live_view_zoom"]):
                self.toggle_live_view_zoom()
            elif matches(event, actions["go_to_name"]):
                self.open_go_to_name()
            elif matches(event, actions["trigger_capture"]):
                self.trigger_capture_remote()
            elif matches(event, actions["pause_resume"]):
                self.toggle_pause()
            elif matches(event, actions["toggle_live_view"]):
                self.toggle_live_view()
            elif matches(event, actions["toggle_live_view_panel"]):
                self.toggle_live_view_panel_visibility()
            elif matches(event, actions["pick_white_balance"]):
                self.toggle_white_balance_picker()
            elif matches(event, actions["stop_capture"]):
                self.stop_capture()
            else:
                super().keyPressEvent(event)
                return
        event.accept()

    def _handle_conflict_key(self, event: QKeyEvent) -> None:
        """CONFLICT context: Escape always resolves as option 1 with an empty field."""
        if event.key() == Qt.Key.Key_Escape:
            self._resolve_conflict(1, None)
            event.accept()
            return

        focused = self.focusWidget()
        if focused in (self.conflict_option1_edit, self.conflict_option3_edit):
            super().keyPressEvent(event)
            return

        actions = self._shortcuts[NAME_CONFLICT]
        if matches(event, actions["option_1"]):
            self._select_conflict_option(1)
        elif matches(event, actions["option_2"]):
            self._select_conflict_option(2)
        elif matches(event, actions["option_3"]):
            self._select_conflict_option(3)
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    # --- crop editing: keyboard nudge/resize/rotate, always active in
    # capture, plus mouse drag on the frame overlay (`PreviewArea`) ------------

    def _ensure_negative_view_for_editing(self) -> None:
        """Framing is judged on the raw negative, not an already-applied
        crop — switch back to it before editing."""
        if self._master_preview_active:
            self._master_preview_active = False
            self._display_current_preview()

    def _nudge_frame(self, *, dx: int = 0, dy: int = 0) -> None:
        if self._current_frame_result is None:
            return
        self._ensure_negative_view_for_editing()
        dx, dy = _rotate_delta_to_canonical(dx, dy, self._effective_rotation_deg())
        frame = self._current_frame_result
        # The frame and a step are both in preview pixels: no scale factor.
        new_frame = replace(frame, x=frame.x + dx, y=frame.y + dy)
        self._start_frame_edit(new_frame)

    def _resize_frame(self, factor: float) -> None:
        if self._current_frame_result is None:
            return
        self._ensure_negative_view_for_editing()
        frame = self._current_frame_result
        new_width = max(1, round(frame.width * factor))
        new_height = max(1, round(frame.height * factor))
        center_x = frame.x + frame.width / 2
        center_y = frame.y + frame.height / 2
        new_frame = replace(
            frame,
            x=round(center_x - new_width / 2),
            y=round(center_y - new_height / 2),
            width=new_width,
            height=new_height,
        )
        self._start_frame_edit(new_frame)

    def _rotate_frame(self, delta_deg: float) -> None:
        if self._current_frame_result is None or self._is_master:
            return  # the square frame has no deskew
        self._ensure_negative_view_for_editing()
        frame = self._current_frame_result
        new_angle = max(-45.0, min(45.0, frame.angle_deg + delta_deg))
        self._start_frame_edit(replace(frame, angle_deg=new_angle))

    def _toggle_guides(self) -> None:
        """G key: rule-of-thirds guide lines within the frame."""
        self.preview_area.toggle_guides()

    def toggle_live_view_guide(self) -> None:
        """Shows/hides the centering symbol on the live view; the choice is
        kept in the configuration like the other live view settings."""
        widget = self.live_view_widget
        if widget is None:
            return
        widget.toggle_guide()  # stored through `guideToggled`

    def cycle_live_view_gain(self) -> None:
        """B key: next display-only brightening step of the live view."""
        if self.live_view_widget is not None:
            self.live_view_widget.cycle_gain()

    def toggle_live_view_zoom(self) -> None:
        """Z key: camera zoom 100 % on the live view, and back."""
        if self.live_view_widget is not None:
            self.live_view_widget.toggle_focus_zoom()

    def toggle_white_balance_picker(self) -> None:
        """W key: arms/disarms picking a neutral point on the current
        preview to define the session's white balance (typically done once,
        on the first captured image) — the next click on the preview
        samples it. Pressing W or Escape again while armed cancels."""
        if self.session is None or self._current_preview_pixels is None:
            return
        self._picking_white_balance = not self._picking_white_balance
        self.preview_area.set_picking_enabled(self._picking_white_balance)
        if self._picking_white_balance:
            self._ensure_negative_view_for_editing()
            self._set_status(t("capture.status_white_balance_pick"))
        else:
            self._set_status(t("capture.status_white_balance_cancelled"))

    def _on_white_balance_point_picked(self, point: QPointF) -> None:
        self._picking_white_balance = False
        self.preview_area.set_picking_enabled(False)
        if self.session is None or self._current_preview_pixels is None:
            return
        current = self.session.state.current_image
        if current is None:
            return
        height, width = self._current_preview_pixels.shape[:2]
        rotation_deg = self._effective_rotation_deg()
        canonical_x, canonical_y = _canonical_point_from_display(
            point.x(), point.y(), rotation_deg, height, width
        )
        scale = self._current_preview_scale_factor
        x = round(canonical_x * scale)
        y = round(canonical_y * scale)
        raw_path = self.session.paths.raw_dir / f"{current.assigned_name}{current.extension}"
        try:
            white_balance = sample_white_balance(self._decoder, raw_path, x, y)
        except Exception:
            self._set_status(t("capture.status_white_balance_error"))
            return
        self._apply_white_balance(white_balance, current.assigned_name)

    def _apply_white_balance(self, white_balance: list[float], picked_on: str) -> None:
        """Persists the session-wide white balance on the campaign — every
        development from now on uses it instead of the camera's own
        per-shot white balance. If `picked_on` (typically the calibration
        shot itself) was already fully exported, its exports are
        regenerated too, same reuse of `retry_error_image` as
        `core.completeness.regenerate_selection`."""
        assert self.session is not None
        before = self.session.campaign.imaging.white_balance
        self.session.campaign.imaging.white_balance = white_balance
        try:
            save_campaign(self.session.campaign, self.session.paths.campaign_json)
        except InvalidCampaignError:
            self.session.campaign.imaging.white_balance = before
            self._set_status(t("capture.status_white_balance_error"))
            return
        self.session.journal.log(
            "PROJECT",
            "setting_changed",
            details={"key": "imaging.white_balance", "before": before, "after": white_balance},
        )
        inventory = self.session.inventory
        row = next(
            (r for r in inventory.rows if r[inventory.name_column] == picked_on),
            None,
        )
        if row is not None and row.get(STATUS_COLUMN) == "done":
            self._dispatch(self.session.retry_error_image(picked_on))
        self._set_status(t("capture.status_white_balance_set"))

        # The image just picked from is still on screen with its old,
        # camera-white-balanced preview — reload it (known frame, no
        # re-detection) so the operator sees the corrected color
        # immediately, not only from the next capture onwards.
        current = self.session.state.current_image
        if current is not None and current.assigned_name == picked_on:
            if self._frame_pending:  # no known frame yet: detect again with the new colors
                self._load_preview(current.assigned_name, current.extension)
            else:
                self._load_preview_known_frame(
                    current.assigned_name, current.extension, current.framing
                )

    def _effective_rotation_deg(self) -> int:
        """The rotation currently reflected on screen: the not-yet-committed
        value while a V/Shift+V debounce is pending, the session's committed
        value otherwise."""
        if self._pending_rotation_deg is not None:
            return self._pending_rotation_deg
        current = self.session.state.current_image if self.session is not None else None
        return current.rotation_deg if current is not None else 0

    def _start_frame_edit(self, new_frame: FrameResult) -> None:
        self._current_frame_result = new_frame
        rotation_deg = self._effective_rotation_deg()
        display_frame = new_frame
        if rotation_deg and self._current_preview_pixels is not None:
            height, width = self._current_preview_pixels.shape[:2]
            display_frame = _frame_after_rotation(new_frame, rotation_deg, height, width)
        self.preview_area.set_frame_overlay(display_frame)
        self._frame_commit_pending = True
        self._frame_commit_timer.start(_FRAME_COMMIT_DELAY_MS)

    def _commit_pending_frame(self) -> None:
        """Debounced, same pattern as rotation: a nudge/resize/rotate key, or
        a finished mouse drag, only calls `session.apply_frame()` (which
        re-queues all three exports) once the operator settles on a value —
        several quick successive adjustments collapse into a single export
        instead of flooding the queue with one full export per tiny change.
        Still never loses an edit: every screen exit point (`finalize_current`,
        `reject_current_image`, `stop`, `begin_shutdown`, `_load_preview`)
        calls this defensively first, so a pending edit is committed
        immediately rather than dropped if the operator moves on before the
        timer fires."""
        self._frame_commit_timer.stop()
        if not self._frame_commit_pending:
            return
        self._frame_commit_pending = False
        session = self.session
        current = session.state.current_image if session is not None else None
        frame = self._current_frame_result
        if session is None or current is None or frame is None:
            return
        reference = _to_reference_space(frame, self._current_preview_scale_factor)
        events: list[SessionEvent] = []
        with contextlib.suppress(IllegalTransitionError):
            events = session.apply_frame(
                current.assigned_name,
                x=reference.x,
                y=reference.y,
                width=reference.width,
                height=reference.height,
                angle_deg=frame.angle_deg,
                confidence=frame.confidence,
                source="manual",
                journal_action="manual",
                level=None,
                image_size=self._current_reference_size if self._is_master else None,
            )
        self._dispatch(events)
        if self._is_master:
            self._show_session_frame(current.assigned_name, level="manual")
            return
        manual_frame = replace(frame, level="manual")
        self._current_frame_result = manual_frame
        rotation_deg = self._effective_rotation_deg()
        display_frame = manual_frame
        if rotation_deg and self._current_preview_pixels is not None:
            height, width = self._current_preview_pixels.shape[:2]
            display_frame = _frame_after_rotation(manual_frame, rotation_deg, height, width)
        self.preview_area.set_frame_overlay(display_frame)
        self._update_confidence_label()

    def _on_frame_dragged(self, frame: FrameResult) -> None:
        # `frame` comes back from `PreviewArea` in the currently-displayed
        # (possibly rotated) pixel space — `_current_frame_result` is always
        # canonical/un-rotated, so it needs converting back first.
        rotation_deg = self._effective_rotation_deg()
        if rotation_deg and self._current_preview_pixels is not None:
            height, width = self._current_preview_pixels.shape[:2]
            frame = _canonical_frame_from_display(frame, rotation_deg, height, width)
        self._current_frame_result = frame
        self._frame_commit_pending = True
        # The overlay is already redrawn by `PreviewArea` itself during the drag.

    def _on_frame_drag_finished(self) -> None:
        # Debounced like a keyboard edit (see `_commit_pending_frame`) rather
        # than committed immediately: several short drags in a row (fine-
        # tuning the crop) collapse into one export instead of one each.
        self._frame_commit_timer.start(_FRAME_COMMIT_DELAY_MS)

    def finalize_current(self) -> None:
        if self.session is None:
            return
        current = self.session.state.current_image
        if current is not None and self._frame_pending:
            # Validating now would export the image without its frame.
            self._validate_when_framed = True
            self._set_status(t("capture.status_validation_waiting"))
            return
        self._flush_pending_edits()  # the export must reflect the final rotation/crop
        try:
            events = self.session.validate_current()
        except IllegalTransitionError:
            return
        self._dispatch(events)
        self._refresh_banner()
        self._refresh_preview_state()

    def _folder_out_of_reach(self) -> bool:
        """True, and said, when an action that moves files cannot be carried out."""
        events = self.session.check_folders()
        if events is None:
            return False
        self._dispatch(events)
        return True

    def reject_current_image(self) -> None:
        if self.session is None or self._folder_out_of_reach():
            return
        self._flush_pending_edits()
        try:
            events = self.session.reject_current()
        except IllegalTransitionError:
            return
        except OSError:  # gone between the check and the move
            self._handle_pump_crash()
            return
        except ValueError as exc:
            # Defense in depth (no unhandled system error during
            # capture) — shouldn't happen once the CSV row is reset
            # to `todo` before the cursor move inside `reject_current()`.
            self._set_status(localized(exc))
            return
        self._dispatch(events)
        self._refresh_banner()
        self._refresh_preview_state()

    def rotate_image_action(self, *, direction: int = 1) -> None:
        """V key (clockwise) / Shift+V (counter-clockwise): rotates the
        current image 90°, live preview updated immediately.

        Rotates the plain negative view itself (pixels and frame overlay
        both), rather than switching to the master preview — the operator
        stays on whichever view they were on, and the crop rectangle never
        disappears.

        Only the display updates right away: the actual re-export
        (`session.set_rotation`, cancel-and-re-queue) is debounced —
        rotating several times in a row shouldn't re-decode the RAW and
        produce a new TIFF/JPEG set after every intermediate press, only
        once the operator settles on a value.
        """
        session = self.session
        if session is None or session.state.current_image is None:
            return
        current = session.state.current_image
        if current.state != "IN_REVIEW":
            return  # matches the IllegalTransitionError set_rotation would raise
        base = (
            self._pending_rotation_deg
            if self._pending_rotation_deg is not None
            else current.rotation_deg
        )
        self._pending_rotation_deg = (base + 90 * direction) % 360
        self._display_current_preview()
        self._rotation_commit_timer.start(_ROTATION_COMMIT_DELAY_MS)
        self._set_status(t("capture.status_rotation", rotation_deg=self._pending_rotation_deg))

    def _commit_pending_rotation(self) -> None:
        """Debounced: applies whatever rotation the operator settled on, in
        one `set_rotation` call regardless of how many presses it took."""
        self._rotation_commit_timer.stop()
        pending = self._pending_rotation_deg
        self._pending_rotation_deg = None
        if self.session is None or pending is None:
            return
        try:
            events = self.session.set_rotation(pending)
        except IllegalTransitionError:
            return
        self._dispatch(events)

    def toggle_pause(self) -> None:
        if self.session is None:
            return
        if self.session.paused:
            self._flush_pending_edits()  # resuming may validate the image at hand
            self._dispatch(self.session.resume())
        else:
            self.session.pause()
        self._refresh_banner()
        self._refresh_preview_state()

    def stop_capture(self) -> None:
        self.stop()
        self.stopped.emit()

    # --- tethered camera: remote trigger + live view ------------------------

    def has_camera(self) -> bool:
        return self._camera_controller is not None

    def release_camera_from_file_manager(self) -> None:
        """Capture ▸ Release camera from file manager. The file manager's
        own auto-mount (Nemo/gvfs) claims a PTP-mode camera the instant
        it's plugged in, which is what usually makes the camera read as
        "not detected" here — this releases that claim and opens a
        new camera session. A no-op if tethered capture isn't enabled."""
        if self._camera_controller is None:
            return
        self._camera_trace.action("release camera")
        if self._release_gvfs_claim is not None:
            self._release_gvfs_claim()
        self._camera_controller.reconnect()
        self._set_status(t("capture.camera_release_status"))

    def toggle_live_view_panel_visibility(self) -> None:
        """H key, View ▸ Show/hide live view panel, or the panel's own ×
        button (hide only). A no-op if tethered capture isn't enabled.

        Hiding stops the feed too rather than leaving it running behind an
        invisible widget — pointless USB/CPU cost with nothing to show for
        it. Showing it again never restarts the feed on its own, same
        "manual only" rule as `toggle_live_view` itself."""
        if self.live_view_widget is None:
            return
        hiding = self.live_view_widget.isVisible()
        self._camera_trace.action(f"live view panel {'hidden' if hiding else 'shown'}")
        if hiding:
            # Also with no image shown: a live view waiting for a lost camera
            # to come back must not reopen behind a hidden panel.
            if self._camera_controller is not None:
                self._camera_controller.stop_live_view()
                self.live_view_widget.set_live(False)
            self.live_view_widget.setVisible(False)
        else:
            self.live_view_widget.setVisible(True)
            self._reposition_live_view()

    def trigger_capture_remote(self) -> None:
        """Space key: fires the shutter on the tethered camera. A no-op if
        the feature isn't enabled. The resulting file is downloaded straight
        into the watched folder over the same PTP session, then picked up
        by the folder monitor exactly like a manually transferred file —
        naming, preview, and exports all follow the usual path."""
        if self._camera_controller is None:
            return
        self._camera_trace.action("shutter requested")
        self._camera_controller.trigger_capture()

    def toggle_live_view(self) -> None:
        """L key, or the button on `live_view_widget` itself. Manual only —
        never starts on its own — so the mirror doesn't stay up longer than
        the operator actually needs it."""
        if self._camera_controller is None or self.live_view_widget is None:
            return
        if self.live_view_widget.is_live():
            self._camera_trace.action("live view close")
            self._camera_controller.stop_live_view()
            self.live_view_widget.set_live(False)
        else:
            self._camera_trace.action("live view open")
            self._camera_controller.start_live_view()

    def _on_camera_connected(self) -> None:
        # Unlike other warnings (deliberately never auto-dismissed — see
        # `_show_warning_banner`), a stale "camera not detected"/"USB busy"
        # banner is actively wrong the moment the connection it was about
        # recovers, not just less relevant — worth a narrow exception.
        # The RAW-only warning is re-evaluated by each new connection.
        self._camera_raw_warning = None
        if self._last_warning is not None and self._last_warning[0] in (
            _CODE_NOT_DETECTED,
            _CODE_USB_BUSY,
            _CODE_NOT_RAW_ONLY,
            _CODE_LIVE_VIEW_FAILED,
        ):
            self._hide_warning_banner()
        self._camera_reconnect_timer.setInterval(_CAMERA_RECONNECT_POLL_MS)

    def _on_camera_disconnected(self) -> None:
        if self.live_view_widget is not None:
            self.live_view_widget.set_live(False)

    def _on_camera_live_view_recovery(self, attempt: int, total: int, reason: str) -> None:
        """Automatic live view restart: a discreet status line, no banner."""
        if self.session is not None:
            self.session.journal.log(
                "SYSTEM",
                "live_view_recovery",
                level="warn",
                details={"attempt": attempt, "total": total, "reason": reason},
            )
        self._set_status(t("live_view.recovering", attempt=attempt, total=total))

    def _on_camera_live_view_stopped(self, reason: str) -> None:
        if self.session is not None:
            self.session.journal.log(
                "SYSTEM",
                "live_view_stopped",
                level="error",
                details={"reason": reason},
            )
        if self.live_view_widget is not None:
            self.live_view_widget.set_live(False)

    def _on_camera_frame(self, frame: LiveViewFrame) -> None:
        if self.live_view_widget is None:
            return
        self.live_view_widget.show_frame(frame)
        if not self.live_view_widget.is_live():
            self.live_view_widget.set_live(True)

    def _on_camera_capture_triggered(self) -> None:
        self._capture_trigger_deadline = time.monotonic() + _CAPTURE_TRIGGER_TIMEOUT_S
        if self.live_view_widget is not None:
            self.live_view_widget.show_capturing()

    def _on_camera_file_renamed(self, original: str, saved: str) -> None:
        """A file of that name was still in the watched folder: both are kept."""
        if self.session is not None:
            self.session.journal.log(
                "SYSTEM",
                "camera_file_renamed",
                level="warn",
                details={"camera_name": original, "saved_as": saved},
            )

    def _on_camera_files_set_aside(self, saved: list[str], left: list[str], error: str) -> None:
        """Photos taken before the shot, kept out of the naming: the names that
        follow may no longer match what the operator counts on."""
        if self.session is not None:
            self.session.journal.log(
                "FILE",
                "camera_file_set_aside",
                level="warn",
                details={"saved": saved, "left_on_card": left, "error": error},
            )
        parts = []
        if saved:
            parts.append(t("capture.photo_set_aside", names=_short_list(saved)))
        if left:
            parts.append(t("capture.photo_left_on_card", names=_short_list(left)))
        if error and not parts:
            parts.append(t("capture.card_not_checked"))
        parts.append(t("capture.check_last_names"))
        self._show_warning_banner(_CODE_PHOTO_SET_ASIDE, {"message": " ".join(parts)})

    def _on_camera_files_complete(self, files: list[tuple[Path, int, float]]) -> None:
        """Files downloaded whole: taken at once, without the stabilization wait
        nor the next pump."""
        if self.session is None:
            return
        for path, size, mtime in files:
            self.session.monitor.declare_complete(path, size, mtime)
        if self._pump_timer.isActive():
            QTimer.singleShot(0, self, self._pump)

    def _on_camera_capture_downloaded(self, paths: list[Path]) -> None:
        # No status/banner update here: the folder monitor picks up these
        # same files off disk and drives the normal
        # detection path (which is what clears the capture-trigger
        # deadline) — this is purely so a look at the log confirms the
        # tethered download itself, not just the ingest that follows it.
        get_logger().info(
            "tethered capture downloaded %d file(s): %s",
            len(paths),
            ", ".join(p.name for p in paths),
        )

    def _on_camera_error(self, error: CameraError) -> None:
        if error.code == _CODE_NOT_RAW_ONLY:
            self._camera_raw_warning = error
            if self.session is not None:
                self.session.journal.log(
                    "SYSTEM",
                    "camera_not_raw_only",
                    level="warn",
                    details=dict(error.details),
                )
        self._set_status(format_warning(error.code, error.details))
        self._show_warning_banner(error.code, error.details)
        if error.code in (_CODE_NOT_DETECTED, _CODE_USB_BUSY):
            next_interval = min(
                self._camera_reconnect_timer.interval() * 2, _CAMERA_RECONNECT_MAX_POLL_MS
            )
            self._camera_reconnect_timer.setInterval(next_interval)

    def _on_live_view_fps_changed(self, fps: int | None) -> None:
        if self._camera_controller is not None:
            self._camera_controller.set_live_view_fps(fps)
        if self._persist_camera_config is not None:
            self._persist_camera_config()

    def _on_live_view_opacity_changed(self, _opacity: float) -> None:
        if self._persist_camera_config is not None:
            self._persist_camera_config()

    def _on_live_view_position_changed(self) -> None:
        if self._persist_camera_config is not None:
            self._persist_camera_config()

    def _on_live_view_expanded_changed(self, expanded: bool) -> None:
        self._camera_trace.action(f"live view {'enlarged' if expanded else 'reduced'}")
        # Enlarging shows the whole image: the camera-side zoom is only
        # requested by the "100%" button of the enlarged live view.
        self._reposition_live_view()

    def _on_live_view_focus_zoom_toggled(self, zoomed: bool) -> None:
        self._camera_trace.action(f"live view 100% {'on' if zoomed else 'off'}")
        if self._camera_controller is not None:
            # Camera-side zoom (real detail, not this app's own digital
            # zoom/pan re-scaling the same pixels) while checking focus —
            # see `GphotoCameraBackend.set_live_view_zoom_level`.
            self._camera_controller.set_live_view_zoom_level(
                _FOCUS_CHECK_ZOOM_LEVEL if zoomed else 0
            )

    def _reposition_live_view(self) -> None:
        if self.live_view_widget is None:
            return
        container = QRectF(self.preview_area.geometry())
        self.live_view_widget.setGeometry(self.live_view_widget.size_for(container).toRect())
        self.live_view_widget.raise_()

    def _reposition_histogram(self) -> None:
        # Bottom-left, opposite corner from the live view vignette
        # (bottom-right) — small and out of the way of both the frame
        # overlay and the live view widget.
        container = self.preview_area.geometry()
        width = container.width() * _HISTOGRAM_WIDTH_FRACTION
        height = width / _HISTOGRAM_ASPECT
        margin = 10
        self.histogram_widget.setGeometry(
            round(container.left() + margin),
            round(container.bottom() - height - margin),
            round(width),
            round(height),
        )
        self.histogram_widget.raise_()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._reposition_live_view()
        self._reposition_histogram()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # The button has the focus for Enter; the shutter key is never a press on it.
        if (
            watched is self.resume_button
            and event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease)
            and isinstance(event, QKeyEvent)
            and matches(event, self._shortcuts[CAPTURE]["trigger_capture"])
        ):
            if event.type() == QEvent.Type.KeyPress:
                QApplication.sendEvent(self, event)
            return True
        if watched is self.preview_area and event.type() in (QEvent.Type.Resize, QEvent.Type.Move):
            self._reposition_live_view()
            self._reposition_histogram()
        return super().eventFilter(watched, event)

    # --- session history (correction side panel) ---------------------------

    def session_history(self) -> list[SessionHistoryEntry]:
        return self.session.session_history() if self.session is not None else []

    def unseen_frames(self) -> frozenset[str]:
        """Images that left before their frame was shown."""
        if self.session is None:
            return frozenset()
        return frozenset(self._unseen_frames_by_root.get(self.session.paths.root, ()))

    def _mark_frame_unseen(self, name: str) -> None:
        if self.session is not None:
            self._unseen_frames_by_root.setdefault(self.session.paths.root, set()).add(name)

    def _mark_frame_seen(self, name: str) -> None:
        if self.session is not None:
            self._unseen_frames_by_root.get(self.session.paths.root, set()).discard(name)

    def reopen_image_for_correction(self, name: str) -> None:
        """Reopens a finalized image from the history panel for correction.

        Refuses (silently, status line only) if an image is already loaded —
        finalize or reject it first.
        """
        session = self.session
        if session is None:
            return
        held = session.held_export(name) is not None  # its frame is still to come
        try:
            events = session.reopen_for_correction(name)
        except IllegalTransitionError:
            self._set_status(t("capture.status_reopen_busy"))
            return
        except ValueError as exc:
            self._set_status(localized(exc))
            return
        self._dispatch(events)
        current = session.state.current_image
        assert current is not None
        self._mark_frame_seen(name)
        self._master_preview_active = False
        if held:
            self._load_preview(current.assigned_name, current.extension)
        else:
            self._load_preview_known_frame(
                current.assigned_name, current.extension, current.framing
            )
        self._refresh_banner()
        self._set_status(t("capture.status_reopened", name=name))

    def open_go_to_name(self) -> None:
        if self.session is None or self.idno.by_idno:  # no list to jump in
            return
        inventory = self.session.inventory
        todo_names = [
            row[inventory.name_column] for row in inventory.rows if row[STATUS_COLUMN] == "todo"
        ]
        completer = QCompleter(todo_names, self.go_to_name_edit)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.go_to_name_edit.setCompleter(completer)
        self.go_to_name_edit.clear()
        self.go_to_name_edit.setVisible(True)
        self.go_to_name_edit.setFocus()

    def _close_go_to_name(self) -> None:
        self.go_to_name_edit.setVisible(False)
        self.go_to_name_edit.clear()
        self.setFocus()

    def _submit_go_to_name(self) -> None:
        if self.session is None:
            return
        name = self.go_to_name_edit.text().strip()
        self._suppress_next_capture_key = True
        self._close_go_to_name()
        if not name:
            return
        try:
            self.session.go_to_name(name)
        except ValueError:
            self._set_status(t("capture.status_unknown_name", name=name))
            return
        self._refresh_banner()

    # --- rename (menu-only, "Capture ▸ Rename current image…") -------------

    def rename_current_image(self) -> None:
        if self.session is None or self.session.state.current_image is None:
            return
        current = self.session.state.current_image.assigned_name
        self._rename_mode = "rename"
        self.rename_edit.setPlaceholderText("")
        self.rename_edit.setText(current)
        self.rename_edit.selectAll()
        self.rename_edit.setVisible(True)
        self.rename_edit.setFocus()

    def _open_exhaustion_name_field(self) -> None:
        """The inventory ran out of `todo` rows (E-12) while a RAW was
        waiting to be ingested — opens the same field `rename_current_image`
        uses, empty, so the operator can name it on the spot instead of
        adding a CSV row and waiting for the next pump to pick it up.
        Re-fired every pump while still exhausted (`CaptureSession` doesn't
        deduplicate the event itself past the journal entry) — a no-op if
        the field is already open, so it never yanks focus away mid-type."""
        if self.rename_edit.isVisible():
            return
        self._rename_mode = "exhaustion"
        self.rename_edit.clear()
        self.rename_edit.setPlaceholderText(t("capture.exhaustion_name_placeholder"))
        self.rename_edit.setVisible(True)
        self.rename_edit.setFocus()

    def _close_rename(self) -> None:
        self.rename_edit.setVisible(False)
        self.rename_edit.setPlaceholderText("")
        self.rename_edit.clear()
        self._rename_mode = None
        self.setFocus()

    def _submit_rename(self) -> None:
        if self.session is None:
            return
        new_name = self.rename_edit.text().strip()
        mode = self._rename_mode
        self._suppress_next_capture_key = True
        if new_name and self._folder_out_of_reach():
            return  # the typed name stays in its field
        self._close_rename()
        if not new_name:
            return
        if mode == "exhaustion":
            try:
                events = self.session.resolve_exhaustion(new_name)
            except ValueError as exc:
                self._set_status(localized(exc))
                return
            self._dispatch(events)
            self._refresh_banner()
            return
        try:
            self.session.rename_current(new_name)
        except NameConflictError as exc:
            # The operator is deliberately reusing a name already on disk
            # (redoing a bad shot) — same duplicate-name panel the
            # incoming-file conflict flow already shows, reused here
            # rather than a dead-end status message.
            self._show_conflict_panel(
                NameConflictDetected(
                    name=str(exc.details["name"]),
                    existing_path=str(exc.details["existing_path"]),
                ),
                is_rename=True,
            )
            return
        except ValueError as exc:
            self._set_status(localized(exc))
            return
        except OSError:  # gone between the check and the move
            self._handle_pump_crash()
            return
        self._refresh_banner()
        self._reload_renamed()

    def _reload_renamed(self) -> None:
        """Shows the image at hand under its new name, keeping its reviewed frame;
        detected again if the frame had not arrived yet."""
        current = self.session.state.current_image
        if self._frame_pending:
            self._load_preview(current.assigned_name, current.extension)
        else:
            self._load_preview_known_frame(
                current.assigned_name, current.extension, current.framing
            )

    # --- naming by idno -----------------------------------------------------------

    def _build_idno(self) -> QWidget:
        """Creates the idno controller; returns its part of the stage header."""
        self.idno = IdnoController(
            self,
            ScreenCalls(
                session=lambda: self.session,
                focus_shortcut=lambda: self._shortcuts[CAPTURE]["focus_idno"],
                focus_screen=self.setFocus,
                suppress_next_capture_key=self._suppress_capture_key_once,
                dispatch=self._dispatch,
                set_status=self._set_status,
                last_warning=lambda: self._last_warning,
                warning_hidden=lambda: self.warning_banner_widget.isHidden(),
                show_warning=self._show_warning_banner,
                hide_warning=self._hide_warning_banner,
                refresh_banner=self._refresh_banner,
                refresh_preview=self._refresh_preview_state,
                queue_changed=self.queue_changed.emit,
            ),
        )
        self.idno_container = self.idno.container
        self.idno_edit = self.idno.edit
        self.chart_button = self.idno.chart_button
        self.idno_next_label = self.idno.next_label
        self.chart_label = self.idno.chart_label
        self.restart_series_button = self.idno.restart_button
        self.series_reset_banner = self.idno.reset_banner
        self.series_reset_label = self.idno.reset_label
        self.series_reset_confirm_button = self.idno.confirm_button
        self.series_reset_cancel_button = self.idno.cancel_button
        return self.idno_container

    @property
    def naming_by_idno(self) -> bool:
        """True while the running campaign names its images by idno."""
        return self.idno.by_idno

    def take_idno_key(self, event: QKeyEvent) -> bool:
        """The idno field shortcut, wherever it was typed: true once acted upon."""
        if (
            self.session is None
            or not self.idno.by_idno
            or not matches(event, self._shortcuts[CAPTURE]["focus_idno"])
        ):
            return False
        self.focus_idno_field()
        event.accept()
        return True

    def focus_idno_field(self) -> None:
        self.idno.focus_field()

    def toggle_chart(self, *_args: object) -> None:
        self.idno.toggle_chart()

    def request_series_reset(self, *_args: object) -> None:
        self.idno.request_series_reset()

    def _suppress_capture_key_once(self) -> None:
        """Ignores the next key reaching the screen (the Enter of a text field); the timer
        clears the flag if that key never arrives."""
        self._suppress_next_capture_key = True
        QTimer.singleShot(0, self._clear_suppress_capture_key)

    def _clear_suppress_capture_key(self) -> None:
        self._suppress_next_capture_key = False

    # --- name conflict -----------------------------------------------------

    def _show_conflict_panel(self, event: NameConflictDetected, *, is_rename: bool = False) -> None:
        self._pending_conflict = event
        self._conflict_is_rename = is_rename
        self.conflict_label.setText(t("capture.conflict_title", name=event.name))
        self.conflict_option1_edit.setText(f"{event.name}_BIS")
        self.conflict_option3_edit.setText(f"{event.name}_OLD")
        # "Use next free name" only makes sense for an arriving file that
        # could just as well take the next pending CSV row instead — a
        # manual rename conflict has no such row to suggest.
        self.conflict_use_next_free_button.setEnabled(
            not is_rename and self._next_free_name() is not None
        )
        self.conflict_panel.setVisible(True)

    def _hide_conflict_panel(self) -> None:
        self._pending_conflict = None
        self._conflict_is_rename = False
        self.conflict_panel.setVisible(False)
        self.setFocus()

    def _next_free_name(self) -> str | None:
        """Next `todo` row after the conflicting one — a suggestion for option 1.

        Read-only: unlike `Inventory.go_to_next_todo()`, doesn't move the
        cursor (this is just filling a text field, not resolving anything).
        """
        if self.session is None:
            return None
        inventory = self.session.inventory
        for row in inventory.rows[inventory.cursor + 1 :]:
            if row[STATUS_COLUMN] == "todo":
                return row[inventory.name_column]
        return None

    def _use_next_free_name(self) -> None:
        name = self._next_free_name()
        if name is not None:
            self.conflict_option1_edit.setText(name)
            self.conflict_option1_edit.setFocus()
            self.conflict_option1_edit.selectAll()

    def _select_conflict_option(self, option: int) -> None:
        if option == 1:
            self.conflict_option1_edit.setFocus()
            self.conflict_option1_edit.selectAll()
        elif option == 2:
            self.conflict_replace_button.setFocus()
        elif option == 3:
            self.conflict_option3_edit.setFocus()
            self.conflict_option3_edit.selectAll()

    def _submit_conflict_option1(self) -> None:
        # See `_suppress_next_capture_key`'s own comment: `returnPressed`
        # leaves this same Return event unaccepted, and it would otherwise
        # reach `keyPressEvent` right after the panel closes and finalize
        # whatever image is current as a side effect.
        self._suppress_next_capture_key = True
        self._resolve_conflict(1, self.conflict_option1_edit.text().strip())

    def _submit_conflict_option3(self) -> None:
        self._suppress_next_capture_key = True
        self._resolve_conflict(3, self.conflict_option3_edit.text().strip())

    def _resolve_conflict(self, option: int, new_name: str | None = None) -> None:
        if self.session is None or self._pending_conflict is None:
            return
        if self._folder_out_of_reach():
            return  # the choice stays offered
        # Same reasoning as `finalize_current`/`reject_current_image`:
        # resolving the conflict can itself finalize whatever image is
        # still current (a new, till-now-conflicting file bumping it).
        self._flush_pending_edits()
        try:
            if self._conflict_is_rename:
                events = self.session.resolve_rename_conflict(
                    self._pending_conflict.name, option, alternate_name=new_name or None
                )
            else:
                events = self.session.resolve_conflict(option, new_name=new_name or None)
        except ValueError as exc:
            self._set_status(localized(exc))
            return
        resolved_rename = self._conflict_is_rename
        self._hide_conflict_panel()
        self._dispatch(events)
        self._refresh_banner()
        if resolved_rename and self.session.state.current_image is not None:
            # The image itself is unchanged, only its name — same as
            # `_submit_rename`'s own success path, the already-reviewed
            # frame is kept as-is rather than letting `_refresh_preview_
            # state()` treat this as a new image needing fresh detection.
            self._reload_renamed()
        else:
            self._refresh_preview_state()
