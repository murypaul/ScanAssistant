"""Recentering of the whole campaign off the main thread (`core.recenter`)."""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal

from scanassistant.core.recenter import RecenterRefused, recenter_campaign
from scanassistant.core.session import CaptureSession
from scanassistant.gui.kept_thread import KeptThread
from scanassistant.imaging.raw import RawDecoder
from scanassistant.journal.techlog import get_logger


class KeptWorker(KeptThread):
    """A thread asked to stop between two images: what is written is whole, and the next
    run picks up from there."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()


class RecenterWorker(KeptWorker):
    progressed = Signal(int, int, str)  # done, total, image name
    completed = Signal(object)  # RecenterReport
    refused = Signal(str)  # RecenterRefused.reason
    failed = Signal(str)

    def __init__(
        self,
        session: CaptureSession,
        decoder: RawDecoder,
        margin_pct: float,
        parent: QObject | None = None,
        *,
        recenter_corrected: bool = False,
    ) -> None:
        super().__init__(parent)
        self._recenter_corrected = recenter_corrected
        self._session = session
        self._decoder = decoder
        self._margin_pct = margin_pct

    def run(self) -> None:
        try:
            report = recenter_campaign(
                self._session,
                self._decoder,
                margin_pct=self._margin_pct,
                recenter_corrected=self._recenter_corrected,
                progress=self.progressed.emit,
                cancelled=self._cancelled.is_set,
            )
        except RecenterRefused as exc:
            self.refused.emit(exc.reason)
            return
        except Exception as exc:
            get_logger().exception("recentering failed")
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        self.completed.emit(report)
