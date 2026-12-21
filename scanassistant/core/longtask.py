"""Tâche longue : annulation, avancement porteur de contenu, travail en parallèle borné.

Générique : le moteur d'assemblage s'en sert, de même que tout futur outil du
mode Post-traitement. Aucune dépendance à Qt : l'interface s'abonne par
rappel.

- `CancelToken` : vérifié entre deux unités de travail ; ce qui est déjà écrit
  reste réutilisable (les résultats se rangent dans un `WorkCache`).
- `ProgressChannel` : émet des événements typés ; un `Heartbeat` au moins
  toutes les `heartbeat_s` secondes même quand rien d'autre n'arrive.
- `parallel_map` : processus parallèles en nombre borné, fenêtre de tâches en
  vol limitée pour qu'une annulation soit rapide et la mémoire bornée,
  exception d'une unité rapportée sans arrêter les autres.
"""

from __future__ import annotations

import multiprocessing
import threading
import time
import traceback
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

T = TypeVar("T")
R = TypeVar("R")

HEARTBEAT_S = 1.0


class Cancelled(Exception):
    """Le traitement a été annulé entre deux unités de travail."""


class CancelToken:
    """Jeton d'annulation partagé entre l'appelant et la tâche."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise Cancelled()


@dataclass(frozen=True)
class TaskEvent:
    """Base des événements d'avancement."""


@dataclass(frozen=True)
class StageStarted(TaskEvent):
    stage: str
    total: int


@dataclass(frozen=True)
class StageFinished(TaskEvent):
    stage: str
    done: int
    seconds: float


@dataclass(frozen=True)
class Heartbeat(TaskEvent):
    """Avancement de l'étape en cours ; `eta_s` est `None` tant qu'il est incalculable."""

    stage: str
    done: int
    total: int
    elapsed_s: float
    eta_s: float | None


@dataclass(frozen=True)
class TaskError(TaskEvent):
    """Exception rattrapée : ce qui a échoué (`item`), le message, ce qui reste sûr."""

    stage: str
    item: str
    message: str
    fatal: bool = False


@dataclass(frozen=True)
class TaskCancelled(TaskEvent):
    """La tâche s'est arrêtée à la demande ; ce qui est déjà rangé reste réutilisable."""

    stage: str


class ProgressChannel:
    """Diffuse les événements aux abonnés ; un abonné qui lève ne casse jamais la tâche."""

    def __init__(
        self,
        callback: Callable[[TaskEvent], None] | None = None,
        *,
        heartbeat_s: float = HEARTBEAT_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._callback = callback
        self._heartbeat_s = heartbeat_s
        self._clock = clock
        self._lock = threading.Lock()
        self._stage = ""
        self._total = 0
        self._done = 0
        self._stage_start = clock()
        self._last_emit = clock()
        self.callback_errors: list[str] = []

    def emit(self, event: TaskEvent) -> None:
        self._last_emit = self._clock()
        if self._callback is None:
            return
        try:
            self._callback(event)
        except Exception as exc:  # noqa: BLE001 - un abonné ne doit pas casser la tâche
            self.callback_errors.append(f"{type(exc).__name__}: {exc}")

    @property
    def stage(self) -> str:
        return self._stage

    def start_stage(self, stage: str, total: int) -> None:
        with self._lock:
            self._stage, self._total, self._done = stage, total, 0
            self._stage_start = self._clock()
        self.emit(StageStarted(stage, total))

    def advance(self, n: int = 1) -> None:
        with self._lock:
            self._done += n

    def finish_stage(self) -> None:
        with self._lock:
            stage, done = self._stage, self._done
            seconds = self._clock() - self._stage_start
        self.emit(StageFinished(stage, done, seconds))

    def beat(self) -> None:
        """À appeler à chaque tour de boucle : émet un `Heartbeat` s'il est dû."""
        now = self._clock()
        if now - self._last_emit < self._heartbeat_s:
            return
        with self._lock:
            stage, done, total = self._stage, self._done, self._total
            elapsed = now - self._stage_start
        eta = elapsed * (total - done) / done if done and total >= done else None
        self.emit(Heartbeat(stage, done, total, elapsed, eta))


class _Guard(Generic[T, R]):
    """Enveloppe picklable : l'exception d'une unité devient un résultat."""

    def __init__(self, fn: Callable[[T], R]) -> None:
        self.fn = fn

    def __call__(self, item: T) -> tuple[bool, Any]:
        try:
            return True, self.fn(item)
        except Exception as exc:  # noqa: BLE001
            return False, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"


class PoolBrokenError(RuntimeError):
    """Un processus de travail est mort : l'étape ne peut pas continuer."""


def parallel_map(
    fn: Callable[[T], R],
    items: Iterable[T],
    *,
    workers: int,
    on_result: Callable[[T, R], None],
    on_error: Callable[[T, str], None],
    cancel: CancelToken | None = None,
    idle: Callable[[], None] | None = None,
    initializer: Callable[..., None] | None = None,
    initargs: tuple[Any, ...] = (),
    window: int | None = None,
) -> None:
    """Applique `fn` à chaque élément ; `on_result` / `on_error` s'exécutent dans le
    processus appelant. `fn` et les éléments doivent être picklables si `workers > 1`.

    `workers <= 1` : exécution directe dans le processus appelant (tests, petits lots).
    L'annulation est vérifiée avant chaque soumission et à chaque tour d'attente ;
    les tâches non commencées sont abandonnées puis `Cancelled` est levée.
    """
    cancel = cancel or CancelToken()
    pending_items = list(items)
    if workers <= 1:
        if initializer is not None:
            initializer(*initargs)
        for item in pending_items:
            cancel.raise_if_cancelled()
            ok, value = _Guard(fn)(item)
            (on_result if ok else on_error)(item, value)  # type: ignore[operator]
            if idle is not None:
                idle()
        return

    max_in_flight = window or workers * 2
    guard = _Guard(fn)
    executor = ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=initializer,
        initargs=initargs,
    )
    in_flight: dict[Future[Any], T] = {}
    queue = list(reversed(pending_items))
    try:
        while queue or in_flight:
            if cancel.is_cancelled:
                raise Cancelled()
            while queue and len(in_flight) < max_in_flight:
                item = queue.pop()
                in_flight[executor.submit(guard, item)] = item
            done, _ = wait(in_flight, timeout=0.25, return_when=FIRST_COMPLETED)
            for future in done:
                item = in_flight.pop(future)
                try:
                    ok, value = future.result()
                except Exception as exc:  # noqa: BLE001 - processus mort, résultat non picklable
                    raise PoolBrokenError(f"{type(exc).__name__}: {exc}") from exc
                (on_result if ok else on_error)(item, value)  # type: ignore[operator]
            if idle is not None:
                idle()
    except BaseException:
        executor.shutdown(wait=True, cancel_futures=True)
        raise
    executor.shutdown(wait=True)
