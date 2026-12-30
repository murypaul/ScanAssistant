"""Main window.

Only one top-level screen visible at a time (home or project); classic
menu bar. Menu items not applicable to the current mode are shown
disabled rather than omitted.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import os
import sys
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QByteArray, QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QKeyEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDockWidget,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMenuBar,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from scanassistant import __version__
from scanassistant.app_context import AppContext
from scanassistant.config import save_config
from scanassistant.core.errors import IllegalTransitionError
from scanassistant.core.events import CriticalError
from scanassistant.core.export_runner import MasterExportRunner
from scanassistant.core.fs import RealFileSystem
from scanassistant.core.queue import ThreadedExportExecutor
from scanassistant.core.recenter import RecenterRefused, check_can_recenter
from scanassistant.core.session import CaptureSession
from scanassistant.core.session_factory import (
    SessionSettings,
    build_export_runner,
    build_positive_pool,
    build_session,
)
from scanassistant.gui.campaign_copy_worker import copies_running, stop_running_copies
from scanassistant.gui.campaign_leaver import CampaignLeaver
from scanassistant.gui.dialogs.preferences import PreferencesDialog
from scanassistant.gui.errors import format_business_error, format_critical
from scanassistant.gui.exclusions import Activity, Request, reason_key, refused_by
from scanassistant.gui.screens.campaign_copy import CampaignCopyScreen
from scanassistant.gui.screens.capture import CaptureScreen
from scanassistant.gui.screens.capture_book import BookCaptureScreen
from scanassistant.gui.screens.capture_simple import SimpleCaptureScreen
from scanassistant.gui.screens.check_frames import CheckFramesScreen
from scanassistant.gui.screens.home import HomeScreen
from scanassistant.gui.screens.positive_review import PositiveReviewScreen
from scanassistant.gui.screens.project import ProjectScreen, restored_notices
from scanassistant.gui.screens.statistics import StatisticsScreen
from scanassistant.gui.shortcuts import (
    CAPTURE,
    GLOBAL,
    matches,
    merge_with_defaults,
)
from scanassistant.gui.shortcuts_window import ShortcutsWindow, shortcut_columns
from scanassistant.gui.theme import apply_theme
from scanassistant.gui.update_worker import UpdateApplyWorker, UpdateCheckWorker
from scanassistant.gui.widgets.export_queue_panel import ExportQueuePanel
from scanassistant.gui.widgets.hint_menu import HintMenu, text_with_hint
from scanassistant.gui.widgets.history_panel import HistoryPanel
from scanassistant.gui.wizard.new_campaign import NewCampaignWizard
from scanassistant.i18n import check_frames_refusal, localized, t
from scanassistant.imaging.decoders import default_decoder
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.metadata.writer import ExifToolMetadataWriter
from scanassistant.metadata.writer import is_available as is_exiftool_available
from scanassistant.project.campaign import (
    MODE_BOOK,
    MODE_MASTER,
    MODE_SIMPLE,
    Campaign,
    open_campaign,
    resume_inventory,
)
from scanassistant.project.errors import ScanAssistantError
from scanassistant.project.inventory import Inventory
from scanassistant.project.layout import CampaignPaths
from scanassistant.project.lock import ProjectLock, acquire_lock, log_foreign_lock
from scanassistant.project.state import save_state
from scanassistant.updater import UpdateApplyResult, UpdateCheckResult, list_local_changes

if TYPE_CHECKING:
    from scanassistant.gui.postprocessing import PostProcessingScreen


# A cancelled copy stops within one chunk; the bound only covers a stalled disk.
_COPY_STOP_TIMEOUT_MS = 10000
_EXIT_LOCK_POLL_MS = 100  # watch of the threads a closed window left at work


class _ShutdownPanel(QWidget):
    """The transient "exports still finishing" progress panel
    (`MainWindow._show_shutdown_panel`) — never dismissable via its own
    close button/Alt+F4/window-manager close. Doing so used to leave
    `MainWindow._shutdown_panel` pointing at an already-destroyed widget
    (nothing else ever reset it to `None`), which meant the main window's
    own `closeEvent` guard (`if self._shutdown_panel is not None:
    event.ignore()`) could never be satisfied again — the whole app became
    impossible to close from then on. The only way out of this panel is
    the explicit "Quit without waiting" button."""

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()


class AppMode(Enum):
    """Mode de l'application : jamais mémorisé, toujours Capture au démarrage."""

    CAPTURE = "capture"
    POSTPROCESSING = "postprocessing"


def _leaf_actions(menu: QMenu) -> list[QAction]:
    """Actions d'un menu et de ses sous-menus, séparateurs exclus."""
    found: list[QAction] = []
    for action in menu.actions():
        submenu = action.menu()
        if submenu is not None:
            found.extend(_leaf_actions(submenu))
        elif not action.isSeparator():
            found.append(action)
    return found


class MainWindow(QMainWindow):
    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self.context = context
        self._shortcuts = merge_with_defaults(context.config.shortcuts)
        self._lock: ProjectLock | None = None
        self._lock_was_stale = False
        self._journal: Journal | None = None
        self._shortcuts_window: ShortcutsWindow | None = None
        self._update_check_worker: UpdateCheckWorker | None = None
        self._update_apply_worker: UpdateApplyWorker | None = None
        self._shutdown_panel: QWidget | None = None
        self._shutdown_label: QLabel | None = None
        self._shutdown_timer: QTimer | None = None
        self._exit_lock_timer: QTimer | None = None  # lock kept for threads still at work
        self._exit_idle_polls = 0
        # Set only while `closeEvent` is draining `_offline_session` (no
        # active capture) through the shared shutdown panel — `_poll_shutdown`/
        # `_finish_shutdown` branch on it instead of always assuming
        # `capture_screen.session`, the only session either of them used to
        # know about.
        self._shutdown_offline_session: CaptureSession | None = None
        self._shutdown_frames = False  # the panel waits for corrected frames' files
        self._shutdown_recentering = False  # ... or for the recentering's image under way
        # `_build_offline_session`'s own cache: it now spins up a real
        # background thread pool (`positive_finalize_executor`), so it must
        # not be rebuilt from scratch on every Statistics/Positive review
        # open — that would leak one pool's worth of idle daemon threads per
        # visit for the life of the process.
        self._offline_session: CaptureSession | None = None
        self._idno_actions_connected = False  # menu actions of an idno capture
        self._offline_session_journal: Journal | None = None
        # Export queue / Session history / Positive settings only make sense
        # during capture — remembers what was open so leaving and returning
        # to the capture screen restores it exactly (`_set_capture_docks_available`).
        self._capture_docks_were_visible: dict[QDockWidget, bool] = {}
        self._capture_docks_available = True  # sentinel: forces the first
        # `_set_capture_docks_available(False)` call to actually run instead
        # of no-op'ing as "already false"
        self._app_mode = AppMode.CAPTURE
        # Both stay None unless `ui.show_postprocessing` is set: nothing of the
        # mode then exists on screen or in memory.
        self.postprocessing_screen: PostProcessingScreen | None = None
        self.mode_menu: QMenu | None = None
        # Mode Post-processing : ce qu'il faut remettre au retour en Capture.
        self._screen_before_postprocessing: QWidget | None = None
        self._docks_available_before_postprocessing = False
        self._menus_enabled_before_postprocessing: dict[QMenu, bool] = {}
        self._actions_enabled_before_postprocessing: dict[QAction, bool] = {}

        self.setWindowTitle(t("home.title"))
        self.setMinimumSize(1280, 720)

        self.home_screen = HomeScreen()
        self.home_screen.new_campaign_requested.connect(self._on_new_campaign)
        self.home_screen.open_campaign_requested.connect(self._on_open_campaign)
        self.home_screen.recent_campaign_chosen.connect(lambda p: self._open_project(Path(p)))
        self.home_screen.set_recent_projects(context.config.general.recent_projects)

        self.project_screen = ProjectScreen()
        self.project_screen.cursor_change_requested.connect(self._on_cursor_change_requested)
        self.project_screen.redo_requested.connect(self._on_redo_requested)
        self.project_screen.start_capture_requested.connect(self._on_start_capture)

        # Real background thread for exports: without it, regenerating a
        # slow export synchronously (manual crop confirm, rotation...)
        # freezes the whole window. Two screens,
        # built once and kept for the app's lifetime like everything else
        # here — which one `self.capture_screen` points to is decided per
        # campaign (`_on_start_capture`, on `campaign.mode`), not per class:
        # every other reference in this file keeps addressing plain
        # `self.capture_screen`, unaware there even are two.
        #
        # A *factory* (the class itself, called fresh in `start()`), not a
        # pre-built instance: a `ThreadedExportExecutor` built once here and
        # reused across every subsequent `start()` kept accepting
        # tiff/jpeg_master tasks into a worker thread that a prior
        # `stop_capture()` (`drain_on_exit`) had already shut down for good
        # — silently, with no error anywhere, only a slowly growing export
        # queue (confirmed in real use, 2026-08-13).
        self._full_capture_screen = CaptureScreen(
            export_executor_factory=ThreadedExportExecutor,
            shortcuts=self._shortcuts,
            camera_config=context.config.camera,
            persist_camera_config=lambda: save_config(context.config),
            camera_trace=context.camera_trace,
            positive_finalize_workers=context.config.processing.positive_finalize_workers,
            highlight_clip_pct=context.config.thresholds.highlight_clip_pct,
            veil_until_framed=context.config.ui.veil_until_framed,
        )
        self._simple_capture_screen = SimpleCaptureScreen(
            export_executor_factory=ThreadedExportExecutor,
            shortcuts=self._shortcuts,
            camera_config=context.config.camera,
            persist_camera_config=lambda: save_config(context.config),
            camera_trace=context.camera_trace,
            camera_active=False,  # takes the camera when a `simple` capture starts
            highlight_clip_pct=context.config.thresholds.highlight_clip_pct,
        )
        self._book_capture_screen = BookCaptureScreen(
            export_executor_factory=ThreadedExportExecutor,
            shortcuts=self._shortcuts,
            camera_config=context.config.camera,
            persist_camera_config=lambda: save_config(context.config),
            camera_trace=context.camera_trace,
            camera_active=False,  # takes the camera when a book capture starts
            highlight_clip_pct=context.config.thresholds.highlight_clip_pct,
            brightness=context.config.ui.brightness,
        )
        self._capture_screens = (
            self._full_capture_screen,
            self._simple_capture_screen,
            self._book_capture_screen,
        )
        for screen in self._capture_screens:
            screen.stopped.connect(self._on_capture_stopped)
            screen.card_notice.connect(self._on_card_notice)
            screen.queue_changed.connect(self._refresh_export_queue_panel)
            screen.queue_changed.connect(self._refresh_history_panel)
        self.capture_screen = self._full_capture_screen

        self.statistics_screen = StatisticsScreen()
        self.campaign_copy_screen = CampaignCopyScreen()
        self.campaign_copy_screen.settings_changed.connect(self._save_copy_choices)
        self.positive_review_screen = PositiveReviewScreen()
        self.positive_review_screen.closed.connect(self._show_project)
        self.check_frames_screen = CheckFramesScreen(self._shortcuts)
        self.check_frames_screen.closed.connect(self._show_project)
        self.statistics_screen.busy_reason = self._refusal
        self.check_frames_screen.write_refusal = lambda: self._refusal(Request.FRAME_WRITE)

        self._stack = QStackedWidget()
        self._stack.currentChanged.connect(self._trace_screen)
        self._stack.addWidget(self.home_screen)
        self._stack.addWidget(self.project_screen)
        self._stack.addWidget(self._full_capture_screen)
        self._stack.addWidget(self._simple_capture_screen)
        self._stack.addWidget(self._book_capture_screen)
        self._stack.addWidget(self.positive_review_screen)
        self._stack.addWidget(self.check_frames_screen)
        if self._postprocessing_enabled():
            self._build_postprocessing_screen()
        self.setCentralWidget(self._stack)

        # `setVisible(False)`, not the `QDockWidget` default of visible: a
        # throwaway construction-time value would otherwise still get
        # captured as the "restore to visible" baseline the first time
        # `_set_capture_docks_available(False)` runs (`_show_home()`, still
        # inside `__init__`, before `_restore_dock_layout()`'s own
        # `restoreState()` — if there even is a saved layout — has a chance
        # to set a real one) — every dock defaulted to visible the very
        # first time capture mode was entered, restored layout or not.
        self.export_queue_panel = ExportQueuePanel()
        self.export_queue_dock = QDockWidget(t("export_queue.title"), self)
        self.export_queue_dock.setObjectName("exportQueueDock")
        self.export_queue_dock.setWidget(self.export_queue_panel)
        self.export_queue_dock.setVisible(False)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.export_queue_dock)

        # Keeps the Project screen's own "Export queue" tab live while an
        # offline background regenerate drains with no capture session
        # active (`queue_changed` alone only fires from the capture
        # screen's own pump loop) — always running, negligible cost
        # (`pending_tasks()` is just a list read).
        self._export_queue_poll_timer = QTimer(self)
        self._export_queue_poll_timer.setInterval(1000)
        self._export_queue_poll_timer.timeout.connect(self._refresh_export_queue_panel)
        self._export_queue_poll_timer.start()

        self.history_panel = HistoryPanel()
        self.history_panel.image_activated.connect(self._on_history_image_activated)
        self.history_dock = QDockWidget(t("history.title"), self)
        self.history_dock.setObjectName("historyDock")
        self.history_dock.setWidget(self.history_panel)
        self.history_dock.setVisible(False)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.history_dock)
        for panel, dock in (
            (self.export_queue_panel, self.export_queue_dock),
            (self.history_panel, self.history_dock),
        ):
            panel.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # a click must not take the shutter key
            dock.installEventFilter(self)

        self._build_menus()
        if self.postprocessing_screen is not None:
            self._build_status_bar()
        self._restore_dock_layout()
        self._show_home()
        self._reopen_last_project_if_enabled()

        if self.context.config.updates.check_enabled:
            self._start_update_check(manual=False)

    # --- menus -----------------------------------------------------------------

    def _build_menus(self) -> None:
        menu_bar = self.menuBar()

        g = self._shortcuts[GLOBAL]
        self.file_menu = self._add_menu(menu_bar, t("menu.file"))
        self.action_new_campaign = self._add_action(
            self.file_menu, t("menu.file_new"), g["new_campaign"], self._on_new_campaign
        )
        self.action_open_campaign = self._add_action(
            self.file_menu, t("menu.file_open"), g["open_campaign"], self._on_open_campaign
        )
        self.recent_menu = self.file_menu.addMenu(t("menu.file_recent"))
        self._rebuild_recent_menu()
        self.file_menu.addSeparator()
        self.action_preferences = self._add_action(
            self.file_menu, t("menu.file_preferences"), None, self._show_preferences
        )
        self.file_menu.addSeparator()
        self.action_quit = self._add_action(
            self.file_menu, t("menu.file_quit"), g["quit"], self.close
        )

        self.project_menu = self._add_menu(menu_bar, t("menu.project"))
        self.action_campaign_settings = self._add_action(
            self.project_menu, t("menu.project_settings"), None, self._on_campaign_settings
        )
        csv_menu = self._add_menu(self.project_menu, t("menu.project_csv"))
        self.action_search_csv = self._add_action(
            csv_menu,
            t("menu.project_csv_view"),
            g["search_csv"],
            self.project_screen.focus_csv_search,
        )
        self._add_action(
            csv_menu, t("menu.project_csv_reload"), None, self.project_screen.reload_csv
        )
        self._add_action(csv_menu, t("menu.project_csv_export"), None, self._on_csv_export)
        self.action_statistics = self._add_action(
            self.project_menu, t("menu.project_statistics"), None, self._on_open_statistics
        )
        self.action_check_frames = self._add_action(
            self.project_menu,
            t("menu.project_check_frames"),
            None,
            self._on_open_check_frames,
        )
        self.action_positive_review = self._add_action(
            self.project_menu,
            t("menu.project_positive_review"),
            None,
            self._on_open_positive_review,
        )
        self.action_copy_campaign = self._add_action(
            self.project_menu, t("menu.project_copy"), None, self._on_copy_campaign
        )
        self._add_action(
            self.project_menu,
            t("menu.project_open_folder"),
            None,
            self.project_screen.open_campaign_folder,
        )
        self._add_action(
            self.project_menu, t("menu.project_today_log"), None, self.project_screen.show_log_tab
        )
        self.project_menu.setEnabled(False)

        # Only "Start capture" carries a shortcut here (preparation context):
        # the others reuse CAPTURE-context gestures (Esc/Space/Return/R/G),
        # already handled in a single place, `CaptureScreen.keyPressEvent` —
        # giving them a menu shortcut too would double-trigger them. Their key is
        # only shown, as text (`_apply_menu_hints`).
        self.capture_menu = self._add_menu(menu_bar, t("menu.capture"))
        self.action_start_capture = self._add_action(
            self.capture_menu, t("menu.capture_start"), g["start_capture"], self._on_start_capture
        )
        self.action_start_capture.setEnabled(False)
        self.action_stop_capture = self._add_action(
            self.capture_menu, t("menu.capture_stop"), None, None
        )
        self.action_pause_resume = self._add_action(
            self.capture_menu, t("menu.capture_pause_resume"), None, None
        )
        self.action_finalize = self._add_action(
            self.capture_menu, t("menu.capture_finalize"), None, None
        )
        self.action_reject = self._add_action(
            self.capture_menu, t("menu.capture_reject"), None, None
        )
        self.action_rename = self._add_action(
            self.capture_menu, t("menu.capture_rename"), None, None
        )
        self.action_go_to_name = self._add_action(
            self.capture_menu, t("menu.capture_go_to_name"), None, None
        )
        # Idno campaigns only (enabled by `_wire_capture_actions`).
        self.action_mark_chart = self._add_action(
            self.capture_menu, t("menu.capture_mark_chart"), None, None
        )
        self.action_restart_series = self._add_action(
            self.capture_menu, t("naming.restart_menu"), None, None
        )
        self.capture_menu.addSeparator()
        self.action_release_camera = self._add_action(
            self.capture_menu, t("menu.capture_release_camera"), None, None
        )
        for action in (
            self.action_stop_capture,
            self.action_pause_resume,
            self.action_finalize,
            self.action_reject,
            self.action_rename,
            self.action_go_to_name,
            self.action_mark_chart,
            self.action_restart_series,
            self.action_release_camera,
        ):
            action.setEnabled(False)

        # As with the Capture menu above, no shortcut is attached here:
        # C/V/T are already handled by `CaptureScreen.keyPressEvent`, a
        # `QAction.setShortcut` would double-trigger on every keypress.
        self.processing_menu = self._add_menu(menu_bar, t("menu.processing"))
        self.action_recompute_frame = self._add_action(
            self.processing_menu, t("menu.processing_recompute_frame"), None, None
        )
        self.action_rotate_image = self._add_action(
            self.processing_menu, t("menu.processing_rotate"), None, None
        )
        self.action_master_preview = self._add_action(
            self.processing_menu, t("menu.processing_master_preview"), None, None
        )
        self.action_regenerate = self._add_action(
            self.processing_menu, t("menu.processing_regenerate"), None, None
        )
        for action in (
            self.action_recompute_frame,
            self.action_rotate_image,
            self.action_master_preview,
            self.action_regenerate,
        ):
            action.setEnabled(False)

        self.metadata_menu = menu_bar.addMenu(t("menu.metadata"))
        self._add_action(
            self.metadata_menu, t("menu.metadata_campaign_iptc"), None, self._on_campaign_settings
        )
        self._add_action(
            self.metadata_menu,
            t("menu.metadata_check_exiftool"),
            None,
            self._on_check_exiftool,
        )

        self.view_menu = self._add_menu(menu_bar, t("menu.view"))
        self.action_fullscreen = self._add_action(
            self.view_menu, t("menu.view_fullscreen"), g["fullscreen"], self._toggle_fullscreen
        )
        self.action_fullscreen.setCheckable(True)

        brightness_menu = self.view_menu.addMenu(t("menu.view_brightness"))
        brightness_group = QActionGroup(self)
        brightness_group.setExclusive(True)
        for value, label in (
            ("normal", t("menu.view_brightness_normal")),
            ("dimmed", t("menu.view_brightness_dimmed")),
            ("minimal", t("menu.view_brightness_minimal")),
        ):
            action = brightness_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(self.context.config.ui.brightness == value)
            action.triggered.connect(lambda _checked=False, v=value: self._set_brightness(v))
            brightness_group.addAction(action)

        self.action_export_queue = self._add_action(
            self.view_menu, t("menu.view_export_queue"), None, self._toggle_export_queue_panel
        )
        self.action_export_queue.setCheckable(True)
        self.export_queue_dock.visibilityChanged.connect(self.action_export_queue.setChecked)

        self.action_history = self._add_action(
            self.view_menu, t("menu.view_history"), None, self._toggle_history_panel
        )
        self.action_history.setCheckable(True)
        self.history_dock.visibilityChanged.connect(self.action_history.setChecked)

        # Not a dock widget (it's an absolutely-positioned overlay on the
        # preview, not something Qt's dock system knows about), so unlike
        # the panels above there's no `visibilityChanged` to sync a
        # checkmark against — same reasoning as `action_release_camera`
        # just below: wired live in `_wire_capture_actions`, only while a
        # camera-enabled capture session is actually running.
        self.action_live_view_panel = self._add_action(
            self.view_menu, t("menu.view_live_view"), None, None
        )
        self.action_live_view_panel.setEnabled(False)

        if self.postprocessing_screen is not None:
            self._build_mode_menu(menu_bar)

        self.help_menu = self._add_menu(menu_bar, t("menu.help"))
        self.action_shortcuts_help = self._add_action(
            self.help_menu, t("menu.help_shortcuts"), g["shortcuts_help"], self._show_shortcuts
        )
        self.action_check_updates = self._add_action(
            self.help_menu, t("menu.help_check_updates"), None, self._check_for_updates
        )
        self._add_action(self.help_menu, t("menu.help_about"), None, self._show_about)
        self._apply_menu_hints()

    def _add_menu(self, parent: QMenuBar | QMenu, title: str) -> QMenu:
        menu = HintMenu(title, self)
        parent.addMenu(menu)
        return menu

    def _apply_menu_hints(self) -> None:
        """Shows, on the entries whose key is handled by the capture screen, the key
        that acts in the campaign's capture mode. Nothing is bound here."""
        capture = self._shortcuts[CAPTURE]
        campaign = self.project_screen.campaign
        simple = campaign is not None and campaign.mode == MODE_SIMPLE
        book = campaign is not None and campaign.mode == MODE_BOOK
        processing = not (simple or book)
        by_idno = campaign is not None and campaign.naming.source == "idno"
        # Simple mode renames on a key and has no processing; full mode the reverse.
        # A book campaign has neither: its names follow the pages.
        entries = (
            (self.action_stop_capture, "menu.capture_stop", "stop_capture", True),
            (self.action_pause_resume, "menu.capture_pause_resume", "pause_resume", True),
            (self.action_finalize, "menu.capture_finalize", "finalize", True),
            (self.action_reject, "menu.capture_reject", "reject", True),
            (self.action_rename, "menu.capture_rename", "rename_current", simple),
            (self.action_go_to_name, "menu.capture_go_to_name", "go_to_name", not by_idno),
            (self.action_mark_chart, "menu.capture_mark_chart", "mark_chart", by_idno and not book),
            (
                self.action_recompute_frame,
                "menu.processing_recompute_frame",
                "recompute_frame",
                processing,
            ),
            (self.action_rotate_image, "menu.processing_rotate", "rotate", processing),
            (
                self.action_master_preview,
                "menu.processing_master_preview",
                "master_preview",
                processing,
            ),
            (self.action_live_view_panel, "menu.view_live_view", "toggle_live_view_panel", True),
        )
        for action, label, name, acts in entries:
            action.setText(text_with_hint(t(label), capture[name] if acts else ""))

    def _build_mode_menu(self, menu_bar: QMenuBar) -> None:
        # No shortcut: the capture gestures stay the only keyboard bindings.
        self.mode_menu = menu_bar.addMenu(t("menu.mode"))
        mode_group = QActionGroup(self)
        mode_group.setExclusive(True)
        self.action_mode_capture = self._add_mode_action(
            mode_group, t("menu.mode_capture"), AppMode.CAPTURE
        )
        self.action_mode_postprocessing = self._add_mode_action(
            mode_group, t("menu.mode_postprocessing"), AppMode.POSTPROCESSING
        )
        self.action_mode_capture.setChecked(True)

    def _add_mode_action(self, group: QActionGroup, label: str, mode: AppMode) -> QAction:
        action = self.mode_menu.addAction(label)
        action.setCheckable(True)
        action.triggered.connect(lambda _checked=False, m=mode: self._on_mode_chosen(m))
        group.addAction(action)
        return action

    def _build_status_bar(self) -> None:
        """Barre d'état réservée au Post-processing : masquée en Capture, pour
        que la mise en page de la capture ne change pas."""
        self._mode_label = QLabel(t("menu.mode_postprocessing"))
        self._mode_label.setProperty("role", "mode-indicator")
        bar = self.statusBar()
        bar.addWidget(self._mode_label)
        bar.setVisible(False)

    def _add_action(self, menu: QMenu, label: str, shortcut: str | None, slot: object) -> QAction:
        action = QAction(label, self)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        if slot is not None:
            action.triggered.connect(slot)
        menu.addAction(action)
        return action

    def _rebuild_recent_menu(self) -> None:
        self.recent_menu.clear()
        recent = self.context.config.general.recent_projects
        if not recent:
            empty = self.recent_menu.addAction(t("home.recent_empty"))
            empty.setEnabled(False)
            return
        for path_str in recent:
            action = self.recent_menu.addAction(path_str)
            action.triggered.connect(lambda _checked=False, p=path_str: self._open_project(Path(p)))

    # --- screen navigation ---------------------------------------------------

    def _show_home(self) -> None:
        self._stack.setCurrentWidget(self.home_screen)
        self.project_menu.setEnabled(False)
        self.action_start_capture.setEnabled(False)
        self.action_check_updates.setEnabled(True)
        self.action_preferences.setEnabled(True)
        self._set_capture_docks_available(False)

    def _show_project(self) -> None:
        self._stack.setCurrentWidget(self.project_screen)
        self.project_screen.set_naming_locked(False)
        self.project_menu.setEnabled(True)
        self._refresh_shortcuts_window()  # the open campaign may have changed
        self._apply_menu_hints()
        # `master` and `book` campaigns have no positive to review.
        campaign = self.project_screen.campaign
        self.action_positive_review.setEnabled(
            campaign is None or campaign.mode not in (MODE_MASTER, MODE_BOOK)
        )
        self.action_check_frames.setEnabled(campaign is not None and campaign.mode == MODE_MASTER)
        self.action_start_capture.setEnabled(True)
        self.action_check_updates.setEnabled(True)
        self.action_preferences.setEnabled(True)
        self._set_capture_docks_available(False)

    def _show_capture(self) -> None:
        self._stack.setCurrentWidget(self.capture_screen)
        self.project_screen.set_naming_locked(True)  # capture and pause alike
        self.project_menu.setEnabled(False)
        # No blocking popup during capture: the update check result
        # is a `QMessageBox`, out of place here even on manual request.
        self.action_check_updates.setEnabled(False)
        self.action_preferences.setEnabled(False)
        # Export queue / history / positive settings only mean anything in
        # full mode — simple mode never queues an export or produces a
        # positive to adjust.
        self._set_capture_docks_available(self.capture_screen is self._full_capture_screen)
        self.capture_screen.setFocus()

    def _show_positive_review(self) -> None:
        self._stack.setCurrentWidget(self.positive_review_screen)
        self.project_menu.setEnabled(False)
        self.action_start_capture.setEnabled(False)
        self.action_check_updates.setEnabled(False)
        self.action_preferences.setEnabled(False)
        self._set_capture_docks_available(False)
        self.positive_review_screen.setFocus()

    def _show_check_frames(self) -> None:
        self._stack.setCurrentWidget(self.check_frames_screen)
        self.project_menu.setEnabled(False)
        self.action_start_capture.setEnabled(False)
        self.action_check_updates.setEnabled(False)
        self.action_preferences.setEnabled(False)
        self._set_capture_docks_available(False)

    def _set_capture_docks_available(self, available: bool) -> None:
        """Export queue / Session history / Positive settings only belong on
        the capture screen. Elsewhere they're hidden and their View menu
        entries disabled (shown-disabled, not omitted — same convention as
        every other mode-specific menu item), remembering whatever was open
        so it comes back exactly as left.

        No-ops if already in the requested state: `_show_home()` then
        `_show_project()` both run back-to-back at startup when reopening
        the last project, and a second "not available" call would otherwise
        re-capture the docks' (already hidden) visibility, overwriting the
        real value the first call had just saved.
        """
        if available == self._capture_docks_available:
            return
        self._capture_docks_available = available
        docks = (self.export_queue_dock, self.history_dock)
        actions = (self.action_export_queue, self.action_history)
        if available:
            for dock in docks:
                dock.setVisible(self._capture_docks_were_visible.get(dock, False))
        else:
            for dock in docks:
                # Not `dock.isVisible()`: before the main window's first
                # `show()` (startup, right after `_restore_dock_layout()`),
                # every widget reports not-visible regardless of its own
                # explicit state, since `isVisible()` also depends on its
                # ancestors actually being shown — which would silently
                # discard whatever was just restored from the last session.
                self._capture_docks_were_visible[dock] = not dock.testAttribute(
                    Qt.WidgetAttribute.WA_WState_Hidden
                )
                dock.setVisible(False)
        for action in actions:
            action.setEnabled(available)

    # --- application modes (Capture / Post-processing) -------------------------

    def _postprocessing_enabled(self) -> bool:
        return self.context.config.ui.show_postprocessing is True

    def _build_postprocessing_screen(self) -> None:
        # Imported here: the stitching modules are not loaded while the mode is hidden.
        from scanassistant.gui.postprocessing import (
            PostProcessingScreen,
            StepSettings,
            default_registry,
        )

        self.postprocessing_screen = PostProcessingScreen(
            default_registry(
                StepSettings(
                    rotate_key=self._shortcuts[CAPTURE]["rotate"],
                    guides_key=self._shortcuts[CAPTURE]["toggle_guides"],
                    equal_margins=self.context.config.ui.equal_margins,
                    on_equal_margins=self._set_equal_margins,
                    views_folder=self.context.config.ui.stitching_views_folder,
                    on_views_folder=self._set_views_folder,
                )
            )
        )
        self.postprocessing_screen.status_message.connect(
            lambda text: self.statusBar().showMessage(text, 10000)
        )
        self._stack.addWidget(self.postprocessing_screen)

    def _on_mode_chosen(self, mode: AppMode) -> None:
        if mode is self._app_mode:
            return
        if mode is AppMode.POSTPROCESSING:
            self._enter_postprocessing()
        else:
            self._leave_postprocessing()

    def _enter_postprocessing(self) -> None:
        if self.capture_screen.session is not None:
            self.capture_screen.show_status_message(t("mode.switch_refused"))
            self.action_mode_capture.setChecked(True)
            return
        self._screen_before_postprocessing = self._stack.currentWidget()
        self._docks_available_before_postprocessing = self._capture_docks_available
        self._set_capture_docks_available(False)
        self._set_capture_bound_menus_enabled(False)
        self._stack.setCurrentWidget(self.postprocessing_screen)
        self._set_app_mode(AppMode.POSTPROCESSING)

    def _leave_postprocessing(self) -> None:
        if self._app_mode is not AppMode.POSTPROCESSING:
            return
        previous = self._screen_before_postprocessing
        self._screen_before_postprocessing = None
        if previous is not None:
            self._stack.setCurrentWidget(previous)
        self._set_capture_bound_menus_enabled(True)
        self._set_capture_docks_available(self._docks_available_before_postprocessing)
        self._set_app_mode(AppMode.CAPTURE)
        if previous is not None:
            previous.setFocus()

    def _set_app_mode(self, mode: AppMode) -> None:
        self._app_mode = mode
        postprocessing = mode is AppMode.POSTPROCESSING
        self.statusBar().setVisible(postprocessing)
        self.action_mode_capture.setChecked(not postprocessing)
        self.action_mode_postprocessing.setChecked(postprocessing)

    def _set_capture_bound_menus_enabled(self, enabled: bool) -> None:
        """Désactive les entrées propres à la capture et au projet, puis remet
        chacune dans l'état où elle était, sans le recalculer."""
        menus = (self.project_menu, self.capture_menu, self.processing_menu, self.metadata_menu)
        if enabled:
            for menu, was_enabled in self._menus_enabled_before_postprocessing.items():
                menu.setEnabled(was_enabled)
            for action, was_enabled in self._actions_enabled_before_postprocessing.items():
                action.setEnabled(was_enabled)
            self._menus_enabled_before_postprocessing = {}
            self._actions_enabled_before_postprocessing = {}
            return
        # Les actions une à une aussi : un raccourci de menu désactivé ne se
        # désactive pas toujours avec son menu.
        actions = [a for menu in menus for a in _leaf_actions(menu)]
        actions += [
            self.action_new_campaign,
            self.action_open_campaign,
            self.recent_menu.menuAction(),
        ]
        self._menus_enabled_before_postprocessing = {m: m.isEnabled() for m in menus}
        self._actions_enabled_before_postprocessing = {a: a.isEnabled() for a in actions}
        for menu in menus:
            menu.setEnabled(False)
        for action in actions:
            action.setEnabled(False)

    # --- reopen last project on startup -----------------------------------

    def _reopen_last_project_if_enabled(self) -> None:
        general = self.context.config.general
        if not general.reopen_last or not general.recent_projects:
            return
        root = Path(general.recent_projects[0])
        if not CampaignPaths(root).campaign_json.exists():
            return  # gone/moved since last time — not an error worth a startup dialog
        self._open_project(root)

    # --- preferences -------------------------------------------------------

    def _show_preferences(self) -> None:
        dialog = PreferencesDialog(
            self.context,
            app_dir=self._app_dir(),
            check_updates=self._check_for_updates,
            parent=self,
        )
        dialog.exec()
        # Freed with the window otherwise; kept while the camera dependency install
        # still runs, whose thread and result slot belong to the dialog.
        if not dialog.camera_install_running():
            dialog.deleteLater()
        self._apply_shortcuts()
        self._full_capture_screen.set_veil_until_framed(self.context.config.ui.veil_until_framed)

    def _apply_shortcuts(self) -> None:
        """Reloads `context.config.shortcuts` and re-applies every binding.

        Called once the Preferences dialog closes: cheap enough (a dozen
        `QAction.setShortcut` calls plus refreshing `CaptureScreen`'s map)
        to just always redo, rather than track which ones actually changed.
        """
        self._shortcuts = merge_with_defaults(self.context.config.shortcuts)
        g = self._shortcuts[GLOBAL]
        self.action_new_campaign.setShortcut(QKeySequence(g["new_campaign"]))
        self.action_open_campaign.setShortcut(QKeySequence(g["open_campaign"]))
        self.action_quit.setShortcut(QKeySequence(g["quit"]))
        self.action_search_csv.setShortcut(QKeySequence(g["search_csv"]))
        self.action_start_capture.setShortcut(QKeySequence(g["start_capture"]))
        self.action_shortcuts_help.setShortcut(QKeySequence(g["shortcuts_help"]))
        self.action_fullscreen.setShortcut(QKeySequence(g["fullscreen"]))
        self.capture_screen.set_shortcuts(self._shortcuts)
        self.check_frames_screen.set_shortcuts(self._shortcuts)
        self._apply_menu_hints()
        self._refresh_shortcuts_window()

    # --- campaign creation / opening --------------------------------------------

    def _on_new_campaign(self) -> None:
        wizard = NewCampaignWizard(self, max_name_length=self.context.config.csv.max_name_length)
        if wizard.exec() == QDialog.DialogCode.Accepted and wizard.result_campaign:
            self._open_project(wizard.result_campaign.paths.root)
        wizard.deleteLater()

    def _on_open_campaign(self) -> None:
        path = QFileDialog.getExistingDirectory(self, t("home.open_campaign"))
        if path:
            self._open_project(Path(path))

    def _trace_screen(self, _index: int) -> None:
        screen = self._stack.currentWidget()
        self.context.camera_trace.action(f"screen opened {type(screen).__name__}")

    def _is_open_campaign(self, root: Path) -> bool:
        if self._lock is None:
            return False
        return os.path.realpath(self._lock.path.parent) == os.path.realpath(root)

    def _open_project(self, root: Path) -> None:
        # The campaign already open: nothing to reload, and above all no capture to stop.
        if self._is_open_campaign(root):
            if self.capture_screen.session is None:
                self._show_project()
            return
        # Opening another campaign releases the lock of this one.
        if reason := self._refusal(Request.OPEN_PROJECT):
            QMessageBox.warning(self, t("home.open_failed_title"), reason)
            return
        if self.capture_screen.session is not None:
            # Switching projects (new/open/recent) while a capture is
            # running would otherwise leave the old campaign's watcher and
            # export queue running in the background against a project
            # whose lock is about to be released below.
            self.capture_screen.stop_capture()
        # Files of corrected frames are written under the current campaign's lock.
        self.check_frames_screen.flush()
        if reason := self._refusal(Request.OPEN_PROJECT):
            QMessageBox.warning(self, t("home.open_failed_title"), reason)
            return

        try:
            opened = open_campaign(root)
        except ScanAssistantError as exc:
            QMessageBox.critical(self, t("home.open_failed_title"), format_business_error(exc))
            return
        except OSError as exc:
            self._warn_open_failed(root, exc)
            return
        except Exception as exc:  # never a silent click: Qt would swallow it
            get_logger().exception("opening the campaign %s failed", root)
            message = t("project.open_failed", folder=root, error=f"{type(exc).__name__}: {exc}")
            QMessageBox.critical(self, t("home.open_failed_title"), message)
            return
        try:
            lock = acquire_lock(opened.paths.lock_file)
        except ScanAssistantError as exc:
            QMessageBox.critical(self, t("home.open_failed_title"), format_business_error(exc))
            return
        except OSError as exc:
            self._warn_open_failed(root, exc)
            return

        self.statistics_screen.close()  # its session is the campaign left behind
        self._leave_campaign()
        self._lock = lock
        self._lock_was_stale = lock.was_stale  # consumed once by `_on_start_capture`
        journal = Journal(opened.paths.logs_dir)
        journal.log("PROJECT", "opened", details={"name": opened.campaign.name})
        log_foreign_lock(journal, lock)
        self._journal = journal

        restored = resume_inventory(opened.campaign, opened.inventory, opened.state, opened.paths)
        notices = []
        if opened.state_rebuilt:
            notices.append(t("project.state_rebuilt", name=opened.state_rebuilt))
        if lock.foreign_lock is not None:
            notices.append(t("project.foreign_lock", host=lock.foreign_lock.host))
        if opened.name_column_fallback is not None:
            column = opened.name_column_fallback
            notices.append(t("project.name_column_fallback", column=column))
        notices.extend(restored_notices(restored))
        self.project_screen.load(
            campaign=opened.campaign,
            state=opened.state,
            inventory=opened.inventory,
            paths=opened.paths,
            journal=journal,
            notice="\n".join(notices),
        )
        self._remember_recent(str(root))
        self._show_project()

    def _warn_open_failed(self, root: Path, exc: OSError) -> None:
        message = t("project.open_unwritable", folder=root, error=exc.strerror or exc)
        QMessageBox.critical(self, t("home.open_failed_title"), message)

    def _remember_recent(self, path: str) -> None:
        self.context.config.general = self.context.config.general.with_recent_project(path)
        save_config(self.context.config)
        self.home_screen.set_recent_projects(self.context.config.general.recent_projects)
        self._rebuild_recent_menu()

    def _leave_campaign(self) -> None:
        """Quitte la campagne ouverte. Son verrou n'est rendu qu'une fois finis les fils
        qui peuvent encore y écrire, attendus en arrière-plan : l'ouverture de la suivante
        ne bloque pas."""
        workers = self.positive_review_screen.leave_campaign()
        session, self._offline_session = self._offline_session, None
        self._offline_session_journal = None
        lock, self._lock = self._lock, None
        if session is None and not workers:
            if lock is not None:
                lock.release()
            return
        CampaignLeaver(workers, session, lock).start()

    def _release_lock_at_exit(self) -> None:
        """Rend le verrou à la sortie. Un fil de l'écran des positifs encore au travail
        peut écrire dans la campagne : le verrou est alors gardé jusqu'à sa fin, sans
        retarder la fermeture de la fenêtre."""
        self.positive_review_screen.stop_export_poll()
        if not self.positive_review_screen.has_pending_workers():
            self._release_lock_or_log()
        elif self._exit_lock_timer is None:
            self._exit_idle_polls = 0
            self._exit_lock_timer = QTimer(self)
            self._exit_lock_timer.timeout.connect(self._poll_exit_lock)
            self._exit_lock_timer.start(_EXIT_LOCK_POLL_MS)

    def _poll_exit_lock(self) -> None:
        # Deux passages au repos de suite : le résultat d'un fil fini, encore en file
        # d'attente, peut en lancer un autre.
        busy = self.positive_review_screen.has_running_workers()
        self._exit_idle_polls = 0 if busy else self._exit_idle_polls + 1
        if self._exit_idle_polls >= 2:
            self._release_lock_or_log()

    def release_deferred_lock(self) -> None:
        """Rend le verrou gardé à la fermeture, s'il y en a un : à appeler après la
        dernière attente des fils, même si l'un d'eux a dépassé la borne."""
        if self._exit_lock_timer is not None:
            self._release_lock_or_log()

    def _release_lock_or_log(self) -> None:
        try:
            self._release_lock()
        except Exception as exc:  # noqa: BLE001 - the window closes all the same
            # The lock left behind is taken over at the next opening, with recovery.
            get_logger().exception("exit: campaign lock not released")
            if self._journal is not None:
                with contextlib.suppress(Exception):
                    self._journal.log(
                        "SYSTEM",
                        "error",
                        level="error",
                        details={
                            "action": "release_lock_at_exit",
                            "error": f"{type(exc).__name__}: {exc}",
                        },
                        result="error",
                    )

    def _release_lock(self) -> None:
        if self._exit_lock_timer is not None:
            self._exit_lock_timer.stop()
            self._exit_lock_timer = None
        if self._lock is not None:
            self._lock.release()
            self._lock = None

    # --- Project menu actions ---------------------------------------------------

    def _on_campaign_settings(self) -> None:
        self.project_screen.show_settings_tab()

    def _on_csv_export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, t("menu.project_csv_export"), "", "CSV (*.csv)")
        if path:
            self.project_screen.export_csv(Path(path))

    # --- verified campaign copy --------------------------------------------------

    def _on_copy_campaign(self) -> None:
        paths = self.project_screen.paths
        if paths is None or self.capture_screen.session is not None:
            return
        choices = self.context.config.campaign_copy
        screen = self.campaign_copy_screen
        screen.load(
            paths.root,
            self.project_screen.journal,
            choices.destination,
            choices.groups,
            self._copy_blocked_reason,
        )
        screen.show()
        screen.raise_()
        screen.activateWindow()

    def _copy_blocked_reason(self) -> str | None:
        return self._refusal(Request.COPY) or None

    def _save_copy_choices(self, destination: str, groups: list[str]) -> None:
        self.context.config.campaign_copy.destination = destination
        self.context.config.campaign_copy.groups = list(groups)
        try:
            save_config(self.context.config)
        except (OSError, ValueError):
            # Only the next proposal is lost: the copy goes ahead.
            get_logger().exception("copy choices not saved")

    # --- statistics and completeness --------------------------------------------

    def _on_open_statistics(self) -> None:
        # Reuses the current capture session if there is one (up-to-date
        # counters, including `error_images`); otherwise builds an offline
        # one, never started (`initial_scan`/`pump` never called) — Statistics
        # is also accessible outside of capture.
        session = self.capture_screen.session or self._build_offline_session()
        if session is None:
            QMessageBox.information(self, t("statistics.title"), t("statistics.unavailable"))
            return
        self.statistics_screen.load(session)
        self.statistics_screen.show()
        self.statistics_screen.raise_()
        self.statistics_screen.activateWindow()

    # --- check frames (master) ------------------------------------------------

    def _activities(self) -> set[Activity]:
        """What is going on with the open campaign's files (`gui.exclusions`)."""
        screen = self._stack.currentWidget()
        offline = self._offline_session
        if offline is not None and len(offline.export_queue):
            try:
                offline.collect_export_progress()
            except Exception:  # noqa: BLE001 - counted as still going on, collected next time
                get_logger().exception("exports outside of a capture not collected")
        ongoing = {
            Activity.CAPTURE: self.capture_screen.session is not None,
            Activity.RECENTERING: self.statistics_screen.is_recentering(),
            Activity.FRAME_WRITING: self.check_frames_screen.is_regenerating(),
            Activity.FRAME_CHECK: screen is self.check_frames_screen,
            Activity.COPY: self.campaign_copy_screen.is_copying(),
            # A queue held by a critical fault writes nothing: it must not hold
            # the operator (it stays in state.json and resumes with the capture).
            Activity.REGENERATION: offline is not None
            and len(offline.export_queue) > 0
            and not offline.exports_suspended,
            Activity.POSITIVE_REVIEW: screen is self.positive_review_screen,
        }
        return {activity for activity, on in ongoing.items() if on}

    def _refusal(self, request: Request) -> str:
        """Why `request` may not start now, `""` when it may."""
        activity = refused_by(request, self._activities())
        return "" if activity is None else t(reason_key(request, activity))

    def _on_open_check_frames(self) -> None:
        session = self.capture_screen.session or self._build_offline_session()
        if session is None:
            return
        if reason := self._refusal(Request.CHECK_FRAMES):
            QMessageBox.warning(self, t("check_frames.title"), reason)
            return
        reason = ""
        if not self.check_frames_screen.is_regenerating():
            session.collect_export_progress()
            try:
                check_can_recenter(session)
            except RecenterRefused as exc:
                reason = exc.reason
        if reason:
            QMessageBox.warning(self, t("check_frames.title"), check_frames_refusal(reason))
            return
        # Its own runner: files are redone on a thread the export queue does not know.
        runner = build_export_runner(
            campaign=session.campaign,
            paths=session.paths,
            journal=session.journal,
            decoder=default_decoder(),
            exiftool_executable=self.context.config.paths.exiftool,
            runner_class=MasterExportRunner,
            writer_class=ExifToolMetadataWriter,
        )
        try:
            self.check_frames_screen.load(session, runner, default_decoder())
        except Exception as exc:
            get_logger().exception("opening the frame check failed")
            QMessageBox.warning(self, t("check_frames.title"), localized(exc))
            return
        self._show_check_frames()

    # --- positive crop review -----------------------------------------------

    def _on_open_positive_review(self) -> None:
        # Same reasoning as `_on_open_statistics`: also usable outside of
        # capture, and from a campaign shared over a NAS/SMB mount opened
        # from a different machine than the one that captured it.
        session = self.capture_screen.session or self._build_offline_session()
        if session is None:
            QMessageBox.information(
                self, t("positive_review.title"), t("positive_review.unavailable")
            )
            return
        if reason := self._refusal(Request.POSITIVE_REVIEW):
            QMessageBox.warning(self, t("positive_review.title"), reason)
            return
        self.positive_review_screen.load(session)
        self._show_positive_review()

    def _build_offline_session(self) -> CaptureSession | None:
        campaign = self.project_screen.campaign
        state = self.project_screen.state
        inventory = self.project_screen.inventory
        paths = self.project_screen.paths
        journal = self.project_screen.journal
        if (
            campaign is None
            or state is None
            or inventory is None
            or paths is None
            or journal is None
        ):
            return None
        # Keyed on `journal` identity, not just `paths.root`: `_open_project`
        # builds a brand new `state`/`inventory`/`journal` from disk on
        # every open, including a re-open of the exact same campaign — a
        # root-only key would hand out a session still bound to the stale
        # objects from the previous time this same campaign was open,
        # risking reads/writes against a `state.json` nobody else is
        # looking at anymore.
        if self._offline_session is not None and self._offline_session_journal is journal:
            return self._offline_session
        settings = SessionSettings.from_config(self.context.config)
        # Same dedicated jpeg_positive pool as the live-capture session: without it,
        # "Confirm and next" on the calibration screen blocks on the full render.
        self._offline_session = build_session(
            campaign=campaign,
            state=state,
            inventory=inventory,
            paths=paths,
            journal=journal,
            watched_folder=Path(campaign.capture.watched_folder or paths.root),
            export_runner=build_export_runner(
                campaign=campaign,
                paths=paths,
                journal=journal,
                decoder=default_decoder(),
                exiftool_executable=settings.exiftool_executable,
                runner_class=MasterExportRunner,
                writer_class=ExifToolMetadataWriter,
            ),
            export_executor=ThreadedExportExecutor(),
            positive_finalize=build_positive_pool(
                campaign=campaign,
                paths=paths,
                journal=journal,
                decoder=default_decoder(),
                workers=self.context.config.processing.positive_finalize_workers,
                exiftool_executable=settings.exiftool_executable,
                writer_class=ExifToolMetadataWriter,
            ),
            settings=settings,
        )
        self._offline_session_journal = journal
        return self._offline_session

    # --- dock layout (Export queue / Session history / Positive settings) ------

    def _restore_dock_layout(self) -> None:
        """Reapplies each panel's visibility, dock area, and floating position/size
        from the last time the app was closed. Silently keeps the default (visible,
        docked where `addDockWidget` put it) if nothing was saved yet or the saved
        state doesn't apply (corrupted value, incompatible after an upgrade)."""
        encoded = self.context.config.ui.dock_layout
        if not encoded:
            return
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            return
        self.restoreState(QByteArray(raw))

    def _save_dock_layout(self) -> None:
        state = bytes(self.saveState())
        self.context.config.ui.dock_layout = base64.b64encode(state).decode("ascii")
        save_config(self.context.config)

    # --- "Export queue" panel ---------------------------------------------------

    def _toggle_export_queue_panel(self) -> None:
        self.export_queue_dock.setVisible(not self.export_queue_dock.isVisible())
        self._refresh_export_queue_panel()

    def _refresh_export_queue_panel(self) -> None:
        # `_offline_session` too, not just the live capture session: the
        # Project screen's own "Export queue" tab is reachable while a
        # background regenerate (Statistics screen) is still draining,
        # with no capture session active at all.
        session = self.capture_screen.session or self._offline_session
        tasks = session.export_queue.pending_tasks() if session is not None else []
        self.export_queue_panel.refresh(tasks)
        self.project_screen.export_queue_panel.refresh(tasks)

    # --- "Session history" panel ------------------------------------------------

    def _toggle_history_panel(self) -> None:
        self.history_dock.setVisible(not self.history_dock.isVisible())
        self._refresh_history_panel()

    def _refresh_history_panel(self) -> None:
        session = self.capture_screen.session
        if session is None:
            self.history_panel.clear_history()
            return
        self.history_panel.refresh(
            session.session_history(),
            session.paths,
            session.campaign.exports.jpeg_positive.suffix,
            unseen=self.capture_screen.unseen_frames(),
        )

    def _on_history_image_activated(self, name: str) -> None:
        self.capture_screen.reopen_image_for_correction(name)
        # The click just handed keyboard focus to `history_panel` (a
        # separate dock widget, not a `capture_screen` descendant) — every
        # capture shortcut (V/Shift+V, R, arrows...) lives in
        # `CaptureScreen.keyPressEvent` alone, so without this the operator
        # has to click back into the preview before any of them respond
        # again, even though the reopened image is already showing there.
        self.capture_screen.setFocus()

    # --- metadata ----------------------------------------------------------

    def _on_check_exiftool(self) -> None:
        available = is_exiftool_available(self.context.config.paths.exiftool)
        message = (
            t("metadata.exiftool_available") if available else t("metadata.exiftool_unavailable")
        )
        QMessageBox.information(self, t("menu.metadata_check_exiftool"), message)

    def _naming_by_idno(self) -> bool:
        campaign = self.project_screen.campaign
        return campaign is not None and campaign.naming.source == "idno"

    def _on_cursor_change_requested(self, name: str) -> None:
        if self._naming_by_idno():  # no cursor without a list
            return
        inventory = self.project_screen.inventory
        state = self.project_screen.state
        paths = self.project_screen.paths
        journal = self.project_screen.journal
        if inventory is None or state is None or paths is None or journal is None:
            return
        before = inventory.cursor
        try:
            inventory.go_to_name(name)
        except ValueError as exc:
            QMessageBox.warning(self, t("project.invalid_setting_title"), localized(exc))
            return
        state.csv_cursor = inventory.cursor
        state.cursor_row = inventory.cursor_context(state.csv_cursor)
        try:
            save_state(state, paths.state_json)
        except OSError as exc:
            get_logger().warning("cursor not saved", exc_info=True)
            try:
                journal.log(
                    "CSV",
                    "cursor_not_saved",
                    level="warn",
                    details={"error": str(exc)},
                    result="error",
                )
            except OSError:
                get_logger().warning("cursor: failure not journaled", exc_info=True)
        journal.log(
            "CSV",
            "cursor",
            details={"before": before, "after": inventory.cursor, "cause": "manual"},
        )
        self.project_screen.refresh_csv_view()

    def _on_redo_requested(self, name: str) -> None:
        """CSV viewer, "Redo this image" on a `done` row (Project screen only —
        never reachable while `capture_screen` owns the stack, so this always
        runs through the never-started offline session, same as Statistics/
        Positive review outside of capture)."""
        if self._naming_by_idno():  # a redo would leave a `todo` row nobody follows
            return
        session = self.capture_screen.session or self._build_offline_session()
        if session is None:
            return
        if reason := self._refusal(Request.REDO):
            QMessageBox.warning(self, t("project.redo_image_title"), reason)
            return
        try:
            events = session.redo_image(name)
        except IllegalTransitionError:
            QMessageBox.warning(
                self, t("project.redo_image_title"), t("project.redo_unavailable_while_capturing")
            )
            return
        except ValueError as exc:
            QMessageBox.warning(self, t("project.invalid_setting_title"), localized(exc))
            return
        for event in events:
            if isinstance(event, CriticalError):
                QMessageBox.warning(
                    self, t("project.redo_image_title"), format_critical(event.code, event.details)
                )
        self.project_screen.refresh_csv_view()

    # --- capture mode --------------------------------------------------------

    _CAPTURE_ACTION_SLOTS = (
        "action_stop_capture",
        "action_pause_resume",
        "action_finalize",
        "action_reject",
        "action_rename",
        "action_go_to_name",
    )

    # Regenerate stays disabled permanently: it would duplicate Statistics ▸
    # Regenerate selection. C/V/T are already functional via keyboard and
    # wired here to the Processing menu.
    _PROCESSING_ACTION_SLOTS = (
        "action_recompute_frame",
        "action_rotate_image",
        "action_master_preview",
    )

    def _on_start_capture(self) -> None:
        # Same path as the other entry conditions: no capture is running yet.
        if reason := self._refusal(Request.CAPTURE):
            QMessageBox.warning(self, t("capture.cannot_start_title"), reason)
            return
        campaign = self.project_screen.campaign
        state = self.project_screen.state
        inventory = self.project_screen.inventory
        paths = self.project_screen.paths
        journal = self.project_screen.journal
        if (
            campaign is None
            or state is None
            or inventory is None
            or paths is None
            or journal is None
        ):
            return

        error = self._check_capture_entry_conditions(campaign, inventory)
        if error:
            QMessageBox.warning(self, t("capture.cannot_start_title"), error)
            return

        self.capture_screen = {
            MODE_SIMPLE: self._simple_capture_screen,
            MODE_BOOK: self._book_capture_screen,
        }.get(campaign.mode, self._full_capture_screen)  # `master` uses the full screen too
        for screen in self._capture_screens:
            if screen is not self.capture_screen:
                screen.set_camera_active(False)
        self.capture_screen.set_camera_active(True)
        self.capture_screen.start(
            campaign=campaign,
            state=state,
            inventory=inventory,
            paths=paths,
            journal=journal,
            fs=RealFileSystem(),
            exiftool_executable=self.context.config.paths.exiftool,
            was_stale=self._lock_was_stale,
            disk_warn_gb=self.context.config.thresholds.disk_warn_gb,
            disk_critical_gb=self.context.config.thresholds.disk_critical_gb,
            max_name_length=self.context.config.csv.max_name_length,
            export_queue_warn_threshold=self.context.config.thresholds.export_queue_warn,
        )
        self._lock_was_stale = False  # consumed: no double recovery
        self._wire_capture_actions()
        self._show_capture()

    def _check_capture_entry_conditions(
        self, campaign: Campaign, inventory: Inventory
    ) -> str | None:
        """Simplified subset of the conditions required to enter capture mode.

        Free disk space and write access to project folders (beyond the
        watched folder) are handled by the full monitoring loop once
        capture has started; only conditions checkable without extra
        dependencies are verified here.
        """
        # An idno campaign starts with an empty inventory: it grows one row per image.
        if campaign.naming.source != "idno" and inventory.is_exhausted():
            return t("capture.error_csv_exhausted")

        watched_text = campaign.capture.watched_folder
        watched_folder = Path(watched_text) if watched_text else None
        if watched_folder is None or not watched_folder.is_dir():
            return t("capture.error_watched_folder_missing")

        try:
            RealFileSystem().touch_and_remove(watched_folder / ".scanassistant_probe")
        except OSError as exc:
            return t("capture.error_watched_folder_inaccessible", error=str(exc))

        return None

    def _wire_capture_actions(self) -> None:
        self.action_start_capture.setEnabled(False)
        self.action_copy_campaign.setEnabled(False)
        for action_name, slot in zip(
            self._CAPTURE_ACTION_SLOTS,
            (
                self.capture_screen.stop_capture,
                self.capture_screen.toggle_pause,
                self.capture_screen.finalize_current,
                self.capture_screen.reject_current_image,
                self.capture_screen.rename_current_image,
                self.capture_screen.open_go_to_name,
            ),
            strict=True,
        ):
            action: QAction = getattr(self, action_name)
            action.setEnabled(True)
            action.triggered.connect(slot)

        # Naming by idno: no list to jump in, but a chart photo and a series restart.
        by_idno = self.capture_screen.naming_by_idno
        # A book campaign: names follow the pages (no rename, chart or series) and
        # nothing is processed (no frame, rotation or preview version).
        campaign = self.project_screen.campaign
        book = campaign is not None and campaign.mode == MODE_BOOK
        series = by_idno and not book
        self.action_rename.setEnabled(not book)
        self.action_go_to_name.setEnabled(not by_idno)
        self.action_mark_chart.setEnabled(series)
        self.action_restart_series.setEnabled(series)
        self._idno_actions_connected = series
        if series:
            self.action_mark_chart.triggered.connect(self.capture_screen.toggle_chart)
            self.action_restart_series.triggered.connect(self.capture_screen.request_series_reset)

        # Camera-specific: only meaningful (and only enabled) when tethered
        # capture is actually on for this campaign — unlike the actions
        # above, which apply to every capture session.
        self.action_release_camera.setEnabled(self.capture_screen.has_camera())
        if self.capture_screen.has_camera():
            self.action_release_camera.triggered.connect(
                self.capture_screen.release_camera_from_file_manager
            )

        self.action_live_view_panel.setEnabled(self.capture_screen.has_camera())
        if self.capture_screen.has_camera():
            self.action_live_view_panel.triggered.connect(
                self.capture_screen.toggle_live_view_panel_visibility
            )

        for action_name, slot in zip(
            self._PROCESSING_ACTION_SLOTS,
            (
                self.capture_screen.recompute_frame,
                self.capture_screen.rotate_image_action,
                self.capture_screen.toggle_master_preview,
            ),
            strict=True,
        ):
            action = getattr(self, action_name)
            action.setEnabled(not book)
            action.triggered.connect(slot)

    def _unwire_capture_actions(self) -> None:
        self.action_copy_campaign.setEnabled(True)
        for action_name, slot in zip(
            self._CAPTURE_ACTION_SLOTS,
            (
                self.capture_screen.stop_capture,
                self.capture_screen.toggle_pause,
                self.capture_screen.finalize_current,
                self.capture_screen.reject_current_image,
                self.capture_screen.rename_current_image,
                self.capture_screen.open_go_to_name,
            ),
            strict=True,
        ):
            action: QAction = getattr(self, action_name)
            with contextlib.suppress(TypeError, RuntimeError):
                action.triggered.disconnect(slot)
            action.setEnabled(False)

        for action, slot in (
            (self.action_mark_chart, self.capture_screen.toggle_chart),
            (self.action_restart_series, self.capture_screen.request_series_reset),
        ):
            if self._idno_actions_connected:
                with contextlib.suppress(TypeError, RuntimeError):
                    action.triggered.disconnect(slot)
            action.setEnabled(False)
        self._idno_actions_connected = False

        with contextlib.suppress(TypeError, RuntimeError):
            self.action_release_camera.triggered.disconnect(
                self.capture_screen.release_camera_from_file_manager
            )
        self.action_release_camera.setEnabled(False)

        with contextlib.suppress(TypeError, RuntimeError):
            self.action_live_view_panel.triggered.disconnect(
                self.capture_screen.toggle_live_view_panel_visibility
            )
        self.action_live_view_panel.setEnabled(False)

        for action_name, slot in zip(
            self._PROCESSING_ACTION_SLOTS,
            (
                self.capture_screen.recompute_frame,
                self.capture_screen.rotate_image_action,
                self.capture_screen.toggle_master_preview,
            ),
            strict=True,
        ):
            action = getattr(self, action_name)
            with contextlib.suppress(TypeError, RuntimeError):
                action.triggered.disconnect(slot)
            action.setEnabled(False)

    def _on_capture_stopped(self) -> None:
        self._unwire_capture_actions()
        self._refresh_history_panel()
        self.project_screen.refresh()
        notices = (
            self.capture_screen.take_stop_notice(),
            self.capture_screen.take_storage_notice(),
        )
        self.project_screen.show_capture_notice("\n".join(n for n in notices if n))
        self._show_project()

    def _on_card_notice(self, message: str) -> None:
        self.project_screen.add_capture_notice(message)

    # --- full screen -------------------------------------------------------

    def _toggle_fullscreen(self, checked: bool) -> None:
        if checked:
            self.showFullScreen()
            self.menuBar().setVisible(False)
        else:
            self.showNormal()
            self.menuBar().setVisible(True)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """A click in a dock keeps the focus there: a barcode reading typed from it goes to
        the idno field all the same, from a floating dock too."""
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and self._stack.currentWidget() is self.capture_screen
            and self.capture_screen.take_idno_key(event)
        ):
            self.activateWindow()
            return True
        # The shutter key typed in a floating panel still photographs.
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and watched in (self.export_queue_dock, self.history_dock)
            and self._stack.currentWidget() is self.capture_screen
            and matches(event, self.capture_screen.shutter_key)
        ):
            QApplication.sendEvent(self.capture_screen, event)
            return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self.isFullScreen() and event.key() == Qt.Key.Key_Alt:
            self.menuBar().setVisible(True)
        super().keyPressEvent(event)

    def _set_equal_margins(self, enabled: bool) -> None:
        """Retient l'option « Equal margins » de l'étape Image d'une session à l'autre."""
        self.context.config.ui.equal_margins = enabled
        save_config(self.context.config)

    def _set_views_folder(self, folder: str) -> None:
        """Retient le dernier dossier de vues de l'outil Stitching d'une session à l'autre."""
        self.context.config.ui.stitching_views_folder = folder
        save_config(self.context.config)

    # --- interface brightness ---------------------------------------------------

    def _set_brightness(self, value: str) -> None:
        """Persists and applies `ui.brightness` (dims text/surfaces)."""
        self.context.config.ui.brightness = value
        save_config(self.context.config)
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, value)

    # --- help ----------------------------------------------------------------

    def _show_shortcuts(self) -> None:
        # No parent: it is its own top-level window, not a child of the main one.
        if self._shortcuts_window is None:
            self._shortcuts_window = ShortcutsWindow()
        self._refresh_shortcuts_window()
        self._shortcuts_window.show()
        self._shortcuts_window.raise_()
        self._shortcuts_window.activateWindow()

    def _refresh_shortcuts_window(self) -> None:
        if self._shortcuts_window is None:
            return
        campaign = self.project_screen.campaign
        self._shortcuts_window.show_columns(
            shortcut_columns(
                self._shortcuts,
                mode=campaign.mode if campaign is not None else "",
                by_idno=campaign.naming.source == "idno" if campaign is not None else None,
                camera=self.context.config.camera.enabled,
                stitching=self.postprocessing_screen is not None,
            )
        )

    def _show_about(self) -> None:
        QMessageBox.about(self, t("menu.help_about"), t("app.version_line", version=__version__))

    # --- updates (manual click or opt-in startup check only, never periodic) ---

    def _app_dir(self) -> Path:
        """The current installation's own directory — never a different one."""
        return Path(__file__).resolve().parents[2]

    def _check_for_updates(self) -> None:
        self._start_update_check(manual=True)

    def _start_update_check(self, *, manual: bool) -> None:
        worker = UpdateCheckWorker(self._app_dir())
        worker.finished_check.connect(lambda result: self._on_update_check_finished(result, manual))
        self._update_check_worker = worker
        worker.start()

    def _on_update_check_finished(self, result: UpdateCheckResult, manual: bool) -> None:
        self._update_check_worker = None
        if result.error is not None:
            if manual:
                message = (
                    t("update.not_git")
                    if result.error == "Not a git installation."
                    else t("update.check_failed", error=result.error)
                )
                QMessageBox.warning(self, t("update.check_title"), message)
            # Automatic (opt-in) check: fails silently — a missing network
            # is an entirely normal condition for this offline-first app,
            # not something to nag the operator about at every startup.
            return

        if not result.available:
            if manual:
                QMessageBox.information(self, t("update.check_title"), t("update.up_to_date"))
            return

        if manual:
            answer = QMessageBox.question(
                self,
                t("update.check_title"),
                t(
                    "update.available_question",
                    local=result.local_commit,
                    remote=result.remote_commit,
                ),
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._apply_update()
        else:
            self.home_screen.show_update_available(
                t("home.update_available", local=result.local_commit, remote=result.remote_commit)
            )

    def _apply_update(self, *, discard_local_changes: bool = False) -> None:
        self.action_check_updates.setEnabled(False)
        worker = UpdateApplyWorker(
            self._app_dir(), sys.executable, discard_local_changes=discard_local_changes
        )
        worker.finished_apply.connect(self._on_update_apply_finished)
        self._update_apply_worker = worker
        worker.start()

    def _on_update_apply_finished(self, result: UpdateApplyResult) -> None:
        self._update_apply_worker = None
        self.action_check_updates.setEnabled(True)
        if result.success:
            QMessageBox.information(self, t("update.check_title"), t("update.apply_success"))
            return

        # A blocked `--ff-only` pull because of the operator's own
        # uncommitted local changes is common enough (a stray edit, a file
        # this same installation wrote outside the app's own data dirs) to
        # deserve its own recovery path — offered only when that's actually
        # what's blocking it, never for a network/disk/other failure, and
        # always naming the exact files that would be discarded so the
        # operator isn't agreeing to lose something unnamed.
        changed_files = list_local_changes(self._app_dir())
        if changed_files:
            shown = changed_files[:10]
            listing = "\n".join(f"  {name}" for name in shown)
            if len(changed_files) > len(shown):
                listing += "\n" + t("update.more_files", count=len(changed_files) - len(shown))
            answer = QMessageBox.warning(
                self,
                t("update.check_title"),
                t("update.local_changes_blocking", error=result.error, files=listing),
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Discard:
                self._apply_update(discard_local_changes=True)
            return

        QMessageBox.warning(
            self, t("update.check_title"), t("update.apply_failed", error=result.error)
        )

    # --- clean shutdown (processing.drain_on_exit) -----------------------------

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._shutdown_panel is not None:
            # Already finalizing from a previous close attempt (e.g. a second
            # click on the window's close button): keep waiting, don't
            # restart the finalize/submit step a second time.
            event.ignore()
            return

        if self.campaign_copy_screen.is_copying():
            answer = QMessageBox.question(self, t("copy.title"), t("copy.quit_question"))
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        stop_running_copies(_COPY_STOP_TIMEOUT_MS)
        if copies_running():
            # Stuck on a slow disk: destroying a running thread would abort the process.
            QMessageBox.warning(self, t("copy.title"), t("copy.still_stopping"))
            event.ignore()
            return
        self.campaign_copy_screen.close()
        # A window of its own: left open it would go on writing once the lock is gone.
        self.statistics_screen.close()

        # Only here: a refused close above leaves a running task alone.
        if self.postprocessing_screen is not None:
            self.postprocessing_screen.shutdown()
            # Docks hidden in Post-processing: put back before their layout is saved.
            self._leave_postprocessing()
        self._save_dock_layout()

        # A recentering writes on its own thread: it stops after the image under way,
        # and the lock is kept until then.
        if self.statistics_screen.is_recentering():
            event.ignore()
            self.statistics_screen.stop_recentering()
            self._shutdown_recentering = True
            self._show_shutdown_panel(0)
            return

        # Corrections exist nowhere but here until their files are redone: wait for
        # them, whatever `drain_on_exit` says; the panel offers to give them up.
        self.check_frames_screen.flush()
        self.check_frames_screen.stop_loading()
        if self.check_frames_screen.is_regenerating():
            event.ignore()
            self._shutdown_frames = True
            self._show_shutdown_panel(self.check_frames_screen.pending_count())
            return

        # Qt closes no child widget with the window: a positive setting still
        # waiting is saved here, before its export is counted below.
        self.positive_review_screen.save_pending_before_quit()

        if self.capture_screen.session is None:
            if self._offline_session is None:
                self._release_lock_at_exit()
                super().closeEvent(event)
                return
            pending = len(self._offline_session.export_queue)
            if pending == 0:
                self._offline_session.shutdown_executors()
                self._release_lock_at_exit()
                super().closeEvent(event)
                return
            if not self.context.config.processing.drain_on_exit:
                # Abandon whatever's still in flight rather than block
                # quitting on it — the pool's own worker threads are
                # daemons, so they die with the process either way.
                self._release_lock_at_exit()
                super().closeEvent(event)
                return
            event.ignore()
            self._shutdown_offline_session = self._offline_session
            self._show_shutdown_panel(pending)
            return

        pending = self.capture_screen.begin_shutdown()
        if pending == 0:
            # Nothing left to wait for: shut the executor thread down cleanly.
            self.capture_screen.finish_shutdown(wait_for_exports=True)
            self._release_lock_at_exit()
            super().closeEvent(event)
            return
        if not self.context.config.processing.drain_on_exit:
            self.capture_screen.finish_shutdown(wait_for_exports=False)
            self._release_lock_at_exit()
            super().closeEvent(event)
            return

        event.ignore()
        self._show_shutdown_panel(pending)

    def _show_shutdown_panel(self, pending: int) -> None:
        panel = _ShutdownPanel()
        panel.setWindowTitle(t("shutdown.title"))
        panel.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        key = "shutdown.frames_pending" if self._shutdown_frames else "shutdown.pending"
        if self._shutdown_recentering:
            key = "shutdown.recentering"
        label = QLabel(t(key, count=pending))
        button = QPushButton(t("shutdown.quit_without_waiting"))
        button.clicked.connect(self._force_quit_without_waiting)
        button.setVisible(not self._shutdown_recentering)  # already stopping
        row = QHBoxLayout()
        row.addWidget(label, stretch=1)
        row.addWidget(button)
        QVBoxLayout(panel).addLayout(row)
        panel.resize(420, 80)
        self._shutdown_panel = panel
        self._shutdown_label = label
        panel.show()
        panel.raise_()

        timer = QTimer(self)
        timer.timeout.connect(self._poll_shutdown)
        timer.start(300)
        self._shutdown_timer = timer

    def _poll_shutdown(self) -> None:
        if self._shutdown_recentering:
            if not self.statistics_screen.is_recentering():
                self._shutdown_recentering = False
                self._finish_frames_shutdown()
            return
        if self._shutdown_frames:
            if not self.check_frames_screen.is_regenerating():
                self._finish_frames_shutdown()
            else:
                count = self.check_frames_screen.pending_count()
                self._shutdown_label.setText(t("shutdown.frames_pending", count=count))
            return
        if self._shutdown_offline_session is not None:
            self._shutdown_offline_session.collect_export_progress()
            pending = len(self._shutdown_offline_session.export_queue)
        else:
            pending = self.capture_screen.poll_export_progress()
        if pending == 0:
            self._finish_shutdown(wait_for_exports=True)
            return
        self._shutdown_label.setText(t("shutdown.pending", count=pending))

    def _force_quit_without_waiting(self) -> None:
        if self._shutdown_recentering:
            return
        if self._shutdown_frames:
            # The image under way is finished, so no file is left half done.
            self.check_frames_screen.drop_pending()
            return
        self._finish_shutdown(wait_for_exports=False)

    def _finish_frames_shutdown(self) -> None:
        """Files written: closes the panel and takes the normal way out."""
        if self._shutdown_timer is not None:
            self._shutdown_timer.stop()
            self._shutdown_timer = None
        if self._shutdown_panel is not None:
            self._shutdown_panel.close()
            self._shutdown_panel = None
        self._shutdown_frames = False
        self.close()

    def _finish_shutdown(self, *, wait_for_exports: bool) -> None:
        if self._shutdown_timer is not None:
            self._shutdown_timer.stop()
            self._shutdown_timer = None
        if self._shutdown_panel is not None:
            self._shutdown_panel.close()
            self._shutdown_panel = None
        if self._shutdown_offline_session is not None:
            if wait_for_exports:
                self._shutdown_offline_session.shutdown_executors()
            # `close()` below would otherwise count its exports, those given up or asked
            # for since, and wait again.
            self._offline_session = None
            self._shutdown_offline_session = None
        else:
            self.capture_screen.finish_shutdown(wait_for_exports=wait_for_exports)
        self._release_lock_at_exit()
        self.close()
