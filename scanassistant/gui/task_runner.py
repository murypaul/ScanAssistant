"""Exécute une tâche longue hors du fil de l'interface et en transmet les événements.

Les événements de la tâche passent par une file bornée (`core.eventqueue`) et arrivent à
l'interface en lots, au plus `MAX_REFRESH_HZ` fois par seconde : l'interface se redessine une
fois par lot, jamais une fois par événement. La tâche ne touche jamais un objet Qt.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable, Hashable
from typing import Any

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from scanassistant.core.eventqueue import EventQueue
from scanassistant.core.longtask import Cancelled, CancelToken, TaskEvent
from scanassistant.journal.techlog import get_logger

MAX_REFRESH_HZ = 20

log = logging.getLogger(__name__)

# Un fil encore actif ne doit jamais être détruit avec son propriétaire (Qt abandonne alors le
# processus) : le registre le garde en vie jusqu'à sa fin.
_running: set[QThread] = set()

TaskFunction = Callable[[Callable[[TaskEvent], None], CancelToken], Any]


class _Thread(QThread):
    def __init__(self, runner: TaskRunner) -> None:
        super().__init__()
        self._runner = runner

    def run(self) -> None:
        runner = self._runner
        result: object = None
        error, cancelled = "", False
        try:
            result = runner._function(runner._put, runner.token)
        except Cancelled:
            cancelled = True
        except Exception as exc:  # noqa: BLE001 - rapportée par le signal, journalisée ici
            error = f"{type(exc).__name__}: {exc}"
            get_logger().exception("long task failed")
        with contextlib.suppress(RuntimeError):  # l'objet qui l'attendait n'existe plus
            runner._done.emit(result, error, cancelled)


class TaskRunner(QObject):
    """Une tâche à la fois. `events` : lot d'événements ; `finished` : résultat, erreur, annulée."""

    events = Signal(list)
    finished = Signal(object, str, bool)
    _wake = Signal()
    _done = Signal(object, str, bool)

    def __init__(
        self,
        function: TaskFunction,
        *,
        merge: Callable[[TaskEvent], Hashable | None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._function = function
        self._queue: EventQueue[TaskEvent] = EventQueue(merge=merge)
        self._thread: _Thread | None = None
        self.token = CancelToken()
        self._last_drain = 0.0
        self._stopped = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._drain)
        self._wake.connect(self._on_wake)
        self._done.connect(self._on_done)

    @property
    def is_running(self) -> bool:
        return self._thread is not None

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("a task is already running")
        self.token = CancelToken()
        self._queue.drain()
        thread = self._thread = _Thread(self)
        _running.add(thread)
        thread.finished.connect(lambda t=thread: _running.discard(t))
        self.destroyed.connect(self.token.cancel)
        thread.start()

    def cancel(self) -> None:
        self.token.cancel()

    def wait(self, timeout_ms: int = 15000) -> bool:
        thread = self._thread
        return True if thread is None else thread.wait(timeout_ms)

    def stop(self, timeout_ms: int = 15000) -> bool:
        """Fermeture : annule, attend le fil, n'émet plus rien. Faux si le fil tourne encore."""
        self._stopped = True
        self.token.cancel()
        self._timer.stop()
        thread = self._thread
        return True if thread is None else thread.wait(timeout_ms)

    # --- côté tâche (autre fil) --------------------------------------------------------------

    def _put(self, event: TaskEvent) -> None:
        if self._queue.put(event):
            self._wake.emit()

    # --- côté interface ----------------------------------------------------------------------

    def _on_wake(self) -> None:
        if self._stopped or self._timer.isActive():
            return
        wait_ms = int(1000 / MAX_REFRESH_HZ - (time.monotonic() - self._last_drain) * 1000)
        self._timer.start(max(wait_ms, 0))

    def _drain(self) -> None:
        self._last_drain = time.monotonic()
        batch = self._queue.drain()
        if batch:
            try:
                self.events.emit(batch)
            except Exception:  # noqa: BLE001 - un abonné ne doit pas casser la tâche
                get_logger().exception("task event consumer failed")

    def _on_done(self, result: object, error: str, cancelled: bool) -> None:
        if self._stopped:
            return
        self._timer.stop()
        self._drain()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.wait(5000)
            thread.deleteLater()
        if self._queue.dropped:
            log.warning("task event queue dropped %d events", self._queue.dropped)
        self.finished.emit(result, error, cancelled)
