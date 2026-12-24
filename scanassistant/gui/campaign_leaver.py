"""Fin du travail dans une campagne que l'on quitte, une autre étant déjà ouverte."""

from __future__ import annotations

from collections.abc import Sequence

from scanassistant.core.session import CaptureSession
from scanassistant.gui.kept_thread import KeptThread
from scanassistant.journal.techlog import get_logger
from scanassistant.project.lock import ProjectLock


class CampaignLeaver(KeptThread):
    """Attend les fils qui écrivent encore, relève leurs exports, puis rend le verrou."""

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

    def run(self) -> None:
        try:
            for worker in self._workers:
                try:
                    worker.wait()
                except RuntimeError:  # objet Qt déjà détruit : le fil était fini
                    continue
            if self._session is not None:
                self._session.wait_for_pending_exports()
                self._session.shutdown_executors()
        except Exception:  # le verrou est rendu quoi qu'il arrive
            get_logger().exception("campaign left: exports not all collected")
        finally:
            self._release()

    def _release(self) -> None:
        if self._lock is None:
            return
        try:
            self._lock.release()
        except OSError:
            # Un verrou laissé là est repris à la prochaine ouverture, avec reprise.
            get_logger().exception("campaign left: lock not released")
