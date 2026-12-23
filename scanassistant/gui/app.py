"""GUI entry point."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from scanassistant.app_context import AppContext
from scanassistant.gui.action_trace import WindowOpenTrace
from scanassistant.gui.campaign_copy_worker import stop_running_copies
from scanassistant.gui.gc_guard import MainThreadGc
from scanassistant.gui.main_window import MainWindow
from scanassistant.gui.preview_worker import wait_for_running_workers
from scanassistant.gui.qt_language import apply_qt_language
from scanassistant.gui.recenter_worker import stop_running_recenters
from scanassistant.gui.theme import apply_theme
from scanassistant.i18n import apply_language

_WORKERS_QUIT_TIMEOUT_MS = 20000


def run_gui(context: AppContext | None = None) -> int:
    """Startup: global config → dark theme → home screen."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    assert isinstance(app, QApplication)
    garbage_collector = MainThreadGc(app)
    garbage_collector.start()
    app.aboutToQuit.connect(garbage_collector.stop)
    # Safety net when the window closes without `finish_shutdown`: a detection
    # thread destroyed while running aborts the process.
    app.aboutToQuit.connect(lambda: wait_for_running_workers(_WORKERS_QUIT_TIMEOUT_MS))
    app.aboutToQuit.connect(lambda: stop_running_recenters(_WORKERS_QUIT_TIMEOUT_MS))
    app.aboutToQuit.connect(lambda: stop_running_copies(_WORKERS_QUIT_TIMEOUT_MS))
    resolved_context = context or AppContext.bootstrap()
    # Once, before any widget is built: a change of language applies at the next start.
    apply_qt_language(app, apply_language(resolved_context.config.ui.language))
    apply_theme(app, resolved_context.config.ui.brightness)

    window = MainWindow(resolved_context)
    app.aboutToQuit.connect(
        lambda: window.positive_review_screen.wait_for_workers_before_exit(_WORKERS_QUIT_TIMEOUT_MS)
    )
    app.aboutToQuit.connect(window.wait_for_update_workers)
    app.installEventFilter(WindowOpenTrace(resolved_context.camera_trace, window))
    window.show()

    return app.exec()
