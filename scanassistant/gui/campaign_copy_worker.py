"""Verified campaign copy off the main thread (`project.campaign_copy`)."""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.project.campaign_copy import CopyRefused, plan_copy, run_copy

# Kept alive until `finished`, whatever the widget that started it: Qt aborts the
# process when a QThread is destroyed while still running.
_running: set[CampaignCopyWorker] = set()


def stop_running_copies(timeout_ms: int) -> None:
    """Cancels the copies still going and waits for them under a global bound.

    A cancelled copy removes its partial file, and the next run resumes where it stopped.
    """
    deadline = time.monotonic() + timeout_ms / 1000
    for worker in list(_running):
        worker.cancel()
    for worker in list(_running):
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        if worker.wait(remaining_ms) or not worker.isRunning():
            _running.discard(worker)


class CampaignCopyWorker(QThread):
    progressed = Signal(object)  # CopyProgress
    completed = Signal(object)  # CopyReport
    refused = Signal(str, object)  # CopyRefused.reason, details
    failed = Signal(str)

    def __init__(
        self,
        source: Path,
        destination: Path,
        groups: Sequence[str],
        journal: Journal | None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._source = source
        self._destination = destination
        self._groups = tuple(groups)
        self._journal = journal
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def start(self, *args, **kwargs) -> None:
        _running.add(self)
        self.finished.connect(lambda: _running.discard(self))
        super().start(*args, **kwargs)

    def run(self) -> None:
        try:
            plan = plan_copy(self._source, self._destination, self._groups)
            report = run_copy(
                plan,
                journal=self._journal,
                progress=self.progressed.emit,
                cancelled=self._cancelled.is_set,
            )
        except CopyRefused as exc:
            self.refused.emit(exc.reason, exc.details)
            return
        except Exception as exc:
            get_logger().exception("campaign copy failed")
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        self.completed.emit(report)
