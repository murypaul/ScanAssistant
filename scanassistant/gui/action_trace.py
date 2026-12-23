"""Records which windows and menus get opened, in the camera trace: when the
camera link fails, the log then shows what was being done in the application.

Only class names and menu titles from the catalog are kept, never window
titles, which may quote a path or a name.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QDialog, QMenu

from scanassistant.camera.trace import CameraTrace
from scanassistant.i18n import source_text
from scanassistant.journal.techlog import get_logger


class WindowOpenTrace(QObject):
    """Application-wide event filter; watches, never consumes."""

    def __init__(self, trace: CameraTrace, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._trace = trace

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        try:
            if event.type() == QEvent.Type.Show:
                if isinstance(watched, QMenu):
                    title = source_text(watched.title()).replace("&", "")
                    self._trace.action(f"menu opened {title}".rstrip())
                elif isinstance(watched, QDialog):
                    self._trace.action(f"window opened {type(watched).__name__}")
        except Exception:  # a trace fault must not disturb the interface
            get_logger().debug("window trace failed", exc_info=True)
        return False
