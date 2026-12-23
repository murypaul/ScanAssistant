"""Registre des fils de travail de l'interface.

Détruire un `QThread` encore actif fait abandonner le processus par Qt, sans exception
rattrapable. Chaque fil reste donc enregistré jusqu'à sa fin, quel que soit l'objet qui l'a
lancé, et l'application les attend tous avant de se terminer (`stop_all`).
"""

from __future__ import annotations

import time
from typing import TypeVar

from PySide6.QtCore import QThread

from scanassistant.journal.techlog import get_logger

_kept: set[KeptThread] = set()


class KeptThread(QThread):
    """Un fil qui survit à l'objet qui l'a lancé, jusqu'à sa fin."""

    never_cut = False
    """Vrai : attendu sans borne à la sortie, pour une commande qui ne doit pas être coupée."""

    def cancel(self) -> None:
        """Demande l'arrêt au prochain point sûr ; sans effet par défaut."""

    def start(self, *args, **kwargs) -> None:
        _kept.add(self)
        self.finished.connect(lambda: _kept.discard(self))
        super().start(*args, **kwargs)


_Kind = TypeVar("_Kind", bound=KeptThread)


def kept(kind: type[_Kind] = KeptThread) -> list[_Kind]:
    """Les fils de ce type pas encore libérés.

    Sur une copie : un fil qui se termine se retire du registre à tout moment.
    """
    return [thread for thread in list(_kept) if isinstance(thread, kind)]


def _is_running(thread: KeptThread) -> bool:
    try:
        return thread.isRunning()
    except RuntimeError:  # objet Qt détruit avec son propriétaire : le fil était fini
        return False


def running(kind: type[KeptThread]) -> bool:
    """Vrai tant qu'un fil de ce type travaille."""
    return any(_is_running(thread) for thread in kept(kind))


def wait_for(kind: type[KeptThread], timeout_ms: int) -> None:
    """Attend les fils de ce type, `timeout_ms` au plus en tout.

    Les fils terminés sont retirés du registre sans attendre la file d'événements Qt.
    """
    deadline = time.monotonic() + timeout_ms / 1000
    for thread in kept(kind):
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        if not _is_running(thread) or thread.wait(remaining_ms):
            _kept.discard(thread)


def stop(kind: type[KeptThread], timeout_ms: int) -> None:
    """Annule les fils de ce type puis les attend, `timeout_ms` au plus en tout."""
    for thread in kept(kind):
        thread.cancel()
    wait_for(kind, timeout_ms)


def stop_all(timeout_ms: int) -> None:
    """Sortie de l'application : annule tous les fils puis les attend.

    `timeout_ms` borne l'attente en tout, sauf pour les fils `never_cut`, attendus jusqu'à
    leur fin.
    """
    threads = kept()
    for thread in threads:
        thread.cancel()
    deadline = time.monotonic() + timeout_ms / 1000
    for thread in sorted(threads, key=lambda t: t.never_cut):
        if not _is_running(thread):
            _kept.discard(thread)
            continue
        if thread.never_cut:
            thread.wait()
        else:
            thread.wait(max(0, int((deadline - time.monotonic()) * 1000)))
        if _is_running(thread):
            get_logger().error("exit: %s still running", type(thread).__name__)
        else:
            _kept.discard(thread)
