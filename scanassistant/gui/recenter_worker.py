"""Recentering of the whole campaign off the main thread (`core.recenter`)."""

from __future__ import annotations

import threading
import time

from PySide6.QtCore import QObject, QThread, Signal

from scanassistant.core.recenter import RecenterRefused, recenter_campaign
from scanassistant.core.session import CaptureSession
from scanassistant.imaging.raw import RawDecoder
from scanassistant.journal.techlog import get_logger

# Kept alive until `finished`, whatever the widget that started it: Qt aborts the
# process when a QThread is destroyed while still running.
_running: set[RecenterWorker] = set()


def stop_running_recenters(timeout_ms: int) -> None:
    """Cancels the recentering runs still going and waits for them under a global bound.

    A run ends at the next image or number boundary: what is written is whole, and
    the next run picks up from there.
    """
    deadline = time.monotonic() + timeout_ms / 1000
    for worker in list(_running):
        worker.cancel()
    for worker in list(_running):
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        if worker.wait(remaining_ms) or not worker.isRunning():
            _running.discard(worker)


class RecenterWorker(QThread):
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
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._decoder = decoder
        self._margin_pct = margin_pct
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def start(self, *args, **kwargs) -> None:
        _running.add(self)
        self.finished.connect(lambda: _running.discard(self))
        super().start(*args, **kwargs)

    def run(self) -> None:
        try:
            report = recenter_campaign(
                self._session,
                self._decoder,
                margin_pct=self._margin_pct,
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
