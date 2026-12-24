"""Fin du travail dans une campagne que l'on quitte, une autre étant déjà ouverte."""

from __future__ import annotations

import threading
from collections.abc import Sequence

from scanassistant.core.session import CaptureSession
from scanassistant.gui.kept_thread import KeptThread
from scanassistant.journal.techlog import get_logger
from scanassistant.project.lock import ProjectLock

_POLL_S = 0.1
_MAX_FAILURES = 50  # de suite : environ cinq secondes de disque refusé


class CampaignLeaver(KeptThread):
    """Attend les fils qui écrivent encore, relève leurs exports, puis rend le verrou.

    À la sortie de l'application (`cancel`), les exports restants ne sont plus attendus :
    ils sont dans la file enregistrée et repartent à la prochaine ouverture."""

    def __init__(
        self,
        workers: Sequence[KeptThread],
        session: CaptureSession | None,
        lock: ProjectLock | None,
    ) -> None:
        super().__init__()
        self._workers = list(workers)
        self._session = session
        self._lock = lock
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        try:
            for worker in self._workers:
                try:
                    worker.wait()
                except RuntimeError:  # objet Qt déjà détruit : le fil était fini
                    continue
            if self._session is not None:
                self._finish_exports(self._session)
        except Exception:  # le verrou est rendu quoi qu'il arrive
            get_logger().exception("campaign left: exports not all collected")
        finally:
            self._release()

    def _finish_exports(self, session: CaptureSession) -> None:
        # File vide : rien n'est enregistré, l'état peut porter les exports laissés par
        # la capture. File suspendue : elle attend la prochaine ouverture.
        failures = 0
        while len(session.export_queue) and not session.exports_suspended:
            try:
                session.collect_export_progress()
                failures = 0
            except Exception:  # un refus passager du disque : on réessaie
                failures += 1
                if failures == 1:
                    get_logger().exception("campaign left: exports not collected, trying again")
                if failures >= _MAX_FAILURES:
                    break
            if self._cancelled.wait(_POLL_S):
                return
        session.shutdown_executors()

    def _release(self) -> None:
        if self._lock is None:
            return
        try:
            self._lock.release()
        except OSError:
            # Un verrou laissé là est repris à la prochaine ouverture, avec reprise.
            get_logger().exception("campaign left: lock not released")
