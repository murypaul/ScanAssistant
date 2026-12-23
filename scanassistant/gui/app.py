"""GUI entry point."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from scanassistant.app_context import AppContext
from scanassistant.gui.action_trace import WindowOpenTrace
from scanassistant.gui.gc_guard import MainThreadGc
from scanassistant.gui.kept_thread import stop_all
from scanassistant.gui.main_window import MainWindow
from scanassistant.gui.qt_language import apply_qt_language
from scanassistant.gui.theme import apply_theme
from scanassistant.i18n import apply_language

# Shared by all worker threads at exit (the commands of an update or of an install are
# waited for to their end, outside this bound).
_WORKERS_QUIT_TIMEOUT_MS = 80000


def run_gui(context: AppContext | None = None) -> int:
    """Startup: global config → dark theme → home screen."""
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    assert isinstance(app, QApplication)
    garbage_collector = MainThreadGc(app)
    garbage_collector.start()
    app.aboutToQuit.connect(garbage_collector.stop)
    # A thread destroyed while running aborts the process: wait for them all.
    app.aboutToQuit.connect(lambda: stop_all(_WORKERS_QUIT_TIMEOUT_MS))
    resolved_context = context or AppContext.bootstrap()
    # Once, before any widget is built: a change of language applies at the next start.
    apply_qt_language(app, apply_language(resolved_context.config.ui.language))
    apply_theme(app, resolved_context.config.ui.brightness)

    window = MainWindow(resolved_context)
    # After `stop_all`, connected above: only then is the lock of a closed window given back.
    app.aboutToQuit.connect(window.release_deferred_lock)
    app.installEventFilter(WindowOpenTrace(resolved_context.camera_trace, window))
    window.show()

    return app.exec()
