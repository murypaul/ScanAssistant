"""Exécute une tâche longue hors du fil de l'interface et en transmet les événements.

Les événements de la tâche passent par une file bornée (`core.eventqueue`) et arrivent à
l'interface en lots, au plus `MAX_REFRESH_HZ` fois par seconde : l'interface se redessine une
fois par lot, jamais une fois par événement. La tâche ne touche jamais un objet Qt.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import multiprocessing
import os
import time
from collections.abc import Callable, Hashable
from typing import Any

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from scanassistant.core.eventqueue import EventQueue
from scanassistant.core.longtask import Cancelled, CancelToken, TaskEvent
from scanassistant.journal.techlog import get_logger
from scanassistant.utils import exitcode

MAX_REFRESH_HZ = 20

log = logging.getLogger(__name__)

# Un fil encore actif ne doit jamais être détruit avec son propriétaire (Qt abandonne alors le
# processus) : le registre le garde en vie jusqu'à sa fin.
_running: set[QThread] = set()

EXIT_GRACE_MS = 2000
"""Dernier délai accordé à un fil encore actif à la sortie du processus."""


def _stop_children() -> None:
    """Arrête les processus enfants de `multiprocessing` encore vivants : `os._exit` saute leur
    nettoyage et ils resteraient orphelins jusqu'à la fin de leur travail."""
    children = multiprocessing.active_children()
    for child in children:
        with contextlib.suppress(Exception):
            child.terminate()
    for child in children:
        with contextlib.suppress(Exception):
            child.join(1.0)


def _exit_guard() -> None:
    """Garde-fou de sortie : un `QThread` détruit pendant qu'il tourne fait abandonner le
    processus (`QThread: Destroyed while thread is still running`, code 134). Si une tâche ignore
    encore l'annulation à la sortie, on lui laisse `EXIT_GRACE_MS`, puis le processus quitte tout
    de suite, avec le code de sortie que l'interpréteur allait rendre (`utils.exitcode`, 0 si
    personne ne l'a mémorisé) et les journaux vidés, sans détruire le fil : l'opérateur a fermé
    l'application, le travail rangé est celui des étapes finies. Les processus enfants d'un
    calcul sont arrêtés d'abord (`_stop_children`) : `os._exit` saute le nettoyage de
    `multiprocessing`."""
    stuck = [t for t in list(_running) if t.isRunning() and not t.wait(EXIT_GRACE_MS)]
    if stuck:
        get_logger().error(
            "exit with %d task thread(s) still running: exiting directly", len(stuck)
        )
        _stop_children()
        logging.shutdown()
        os._exit(exitcode.current())


atexit.register(_exit_guard)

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
        self._dropped_before = 0
        self._stopped = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._drain)
        self._wake.connect(self._on_wake)
        self._done.connect(self._on_done)

    @property
    def is_running(self) -> bool:
        return self._thread is not None

    @property
    def dropped(self) -> int:
        """Événements écartés faute de place pendant la tâche en cours ou la dernière."""
        return self._queue.dropped - self._dropped_before

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("a task is already running")
        self.token = CancelToken()
        self._queue.drain()
        self._dropped_before = self._queue.dropped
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
        """Fermeture : annule, attend le fil, n'émet plus rien. Faux si le fil tourne encore : le
        fil reste alors enregistré et `_exit_guard` évite qu'il soit détruit actif à la sortie."""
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
            # Un abonné qui lève ne fait pas lever `emit` : PySide6 rattrape l'exception à la
            # frontière du slot. Chaque abonné rattrape et journalise donc lui-même.
            self.events.emit(batch)

    def _on_done(self, result: object, error: str, cancelled: bool) -> None:
        """Fin de tâche : `finished` est toujours émis, même si le vidage final échoue."""
        if self._stopped:
            return
        try:
            self._timer.stop()
            self._drain()
            dropped = self.dropped
            if dropped:
                log.warning("task event queue dropped %d events", dropped)
        except Exception as exc:  # noqa: BLE001 - l'interface doit apprendre la fin quand même
            get_logger().exception("task end handling failed")
            if not error and not cancelled:
                error = f"{type(exc).__name__}: {exc}"
        finally:
            self._release_thread()
        self.finished.emit(result, error, cancelled)

    def _release_thread(self) -> None:
        thread, self._thread = self._thread, None
        if thread is None:
            return
        try:
            thread.wait(5000)
            thread.deleteLater()
        except Exception:  # noqa: BLE001 - jamais de blocage de `finished`
            get_logger().exception("task thread release failed")
