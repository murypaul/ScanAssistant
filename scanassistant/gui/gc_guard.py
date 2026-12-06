"""Cyclic garbage collection driven from the main thread.

Python's collector runs in whichever thread triggers an allocation threshold,
including the decoding, export and finalization worker threads. When a
collected cycle holds Qt wrappers (a closed dialog, for example), Shiboken
defers their destruction to the main thread, where it can crash the process
natively. Automatic collection is therefore disabled and a main-thread timer
collects instead: young generations often, a full pass rarely.
"""

from __future__ import annotations

import gc

from PySide6.QtCore import QObject, QTimer

from scanassistant.journal import techlog

# A young-generation pass costs well under 1 ms and a full pass about 10 ms
# with a campaign open (about 60 000 tracked objects), so a 2 s tick is
# invisible to the operator.
DEFAULT_INTERVAL_MS = 2000
DEFAULT_FULL_EVERY = 15  # one full pass every 30 s
_LOG_EVERY = 100  # failures logged: the first, then one in this many


class MainThreadGc(QObject):
    """Disables automatic collection and runs it from a timer of the Qt thread."""

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        interval_ms: int = DEFAULT_INTERVAL_MS,
        full_every: int = DEFAULT_FULL_EVERY,
    ) -> None:
        super().__init__(parent)
        self._full_every = max(1, full_every)
        self._ticks = 0
        self._failures = 0
        self._was_enabled = False
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self._tick)

    @property
    def active(self) -> bool:
        return self._timer.isActive()

    def start(self) -> None:
        if self._timer.isActive():
            return
        self._was_enabled = self._was_enabled or gc.isenabled()
        gc.disable()
        self._timer.start()

    def stop(self, *, restore: bool = False) -> None:
        """Stops the timer. Automatic collection stays disabled unless `restore`:
        at exit the interpreter runs its own final pass in the main thread."""
        self._timer.stop()
        if restore and self._was_enabled:
            gc.enable()

    def _tick(self) -> None:
        self._ticks += 1
        generation = 2 if self._ticks % self._full_every == 0 else 1
        try:
            gc.collect(generation)
        except Exception:  # noqa: BLE001 - a failed pass must never stop the timer
            self._failures += 1
            if self._failures == 1 or self._failures % _LOG_EVERY == 0:
                techlog.get_logger().critical(
                    "garbage collection pass failed (%d failure(s)); capture is unaffected, "
                    "memory may grow until it succeeds",
                    self._failures,
                    exc_info=True,
                )
