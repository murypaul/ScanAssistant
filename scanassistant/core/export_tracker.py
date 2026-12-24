"""Suivi des exports en vol : ce qui est attendu, prêt ou périmé pour chaque nom.

Ne connaît ni la file, ni le journal, ni les fichiers : la session interroge, puis agit.
Aucun verrou ici : la session qui le possède y accède sous le sien.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import Enum, auto

from scanassistant.core.queue import ExportTask


class Stale(Enum):
    """Pourquoi la fin d'une tâche n'est pas à prendre en compte."""

    SUPERSEDED = auto()  # redemandée : la nouvelle tâche réécrit le même fichier
    ORPHAN = auto()  # image rejetée ou renommée : son fichier n'appartient à personne


class ExportTracker:
    """État des exports par nom d'image.

    Une tâche périmée est désignée elle-même, pas décomptée : les fins de deux
    exécuteurs arrivent dans n'importe quel ordre.
    """

    def __init__(self) -> None:
        self._pending_kinds: dict[str, set[str]] = {}
        self._ready: set[str] = set()  # exportés, pas encore validés
        self._awaiting: set[str] = set()  # validés, exports pas encore finis
        # Par `id` : deux demandes identiques donnent des tâches égales. La tâche est
        # gardée avec, pour que son `id` ne soit pas réattribué.
        self._stale: dict[int, tuple[ExportTask, Stale]] = {}
        self._orphan_files: set[tuple[str, str]] = set()  # (nom, genre) pas encore récrit

    # --- demandes --------------------------------------------------------------

    def request(self, name: str, kinds: Iterable[str], *, running: Iterable[ExportTask]) -> None:
        """Nouvelle demande pour `name`. Des tâches `running`, seules celles des genres
        redemandés sont remplacées ; les autres restent attendues."""
        kinds = set(kinds)
        self._ready.discard(name)  # d'une demande plus ancienne
        for task in running:
            if task.kind in kinds:
                self._stale.setdefault(id(task), (task, Stale.SUPERSEDED))
        self._pending_kinds.setdefault(name, set()).update(kinds)

    def mark_ready(self, name: str) -> None:
        """`name` n'a plus rien à attendre avant sa validation."""
        self._ready.add(name)

    # --- fins de tâche ---------------------------------------------------------

    def take_stale(self, task: ExportTask) -> Stale | None:
        """À la fin de `task` : `None` si son résultat est à prendre en compte."""
        entry = self._stale.pop(id(task), None)
        return None if entry is None else entry[1]

    def orphan_landed(self, task: ExportTask, *, running: Iterable[ExportTask]) -> bool:
        """Un orphelin a écrit son fichier. Vrai s'il est à supprimer maintenant.

        Faux tant qu'une tâche `running` du même genre n'est pas orpheline : elle a pu
        déjà écrire au même endroit. Si elle échoue, `take_orphan_file` le dira.
        """
        key = (task.name, task.kind)
        if any(t.kind == task.kind and not self._is_orphan(t) for t in running):
            self._orphan_files.add(key)
            return False
        self._orphan_files.discard(key)
        return True

    def written(self, name: str, kind: str) -> None:
        """Le fichier a été récrit : ce n'est plus celui d'un orphelin."""
        self._orphan_files.discard((name, kind))

    def take_orphan_file(self, name: str, kind: str) -> bool:
        """Après un échec : vrai si le fichier en place est resté celui d'un orphelin."""
        if (name, kind) not in self._orphan_files:
            return False
        self._orphan_files.discard((name, kind))
        return True

    def _is_orphan(self, task: ExportTask) -> bool:
        entry = self._stale.get(id(task))
        return entry is not None and entry[1] is Stale.ORPHAN

    def completed(self, name: str, kind: str) -> bool:
        """Un export a réussi. Vrai s'il était le dernier attendu pour `name`."""
        remaining = self._pending_kinds.get(name)
        if remaining is None:
            return False
        remaining.discard(kind)
        if remaining:
            return False
        del self._pending_kinds[name]
        return True

    def settle(self, name: str) -> bool:
        """Tous les exports de `name` sont là. Vrai si la validation les attendait,
        sinon `name` reste prêt pour elle."""
        if name in self._awaiting:
            self._awaiting.discard(name)
            return True
        self._ready.add(name)
        return False

    def failed(self, name: str) -> None:
        """Un export de `name` a échoué : plus rien n'est attendu ni acquis."""
        self._pending_kinds.pop(name, None)
        self._ready.discard(name)
        self._awaiting.discard(name)

    # --- validation, abandon ---------------------------------------------------

    def validated(self, name: str) -> bool:
        """Vrai si les exports sont déjà prêts, sinon `name` passe en attente."""
        if self.take_ready(name):
            return True
        self._awaiting.add(name)
        return False

    def take_ready(self, name: str) -> bool:
        """Consomme l'état prêt de `name`, sans le mettre en attente."""
        if name not in self._ready:
            return False
        self._ready.discard(name)
        return True

    def forget(self, name: str, *, running: Iterable[ExportTask]) -> list[str]:
        """Abandonne `name` (rejet, renommage) : les tâches `running` deviennent orphelines.

        Rend les genres dont le fichier en place est peut-être celui d'un orphelin plus ancien.
        """
        for task in running:
            self._stale[id(task)] = (task, Stale.ORPHAN)
        left = sorted(kind for n, kind in self._orphan_files if n == name)
        self._orphan_files.difference_update((name, kind) for kind in left)
        self.failed(name)
        return left

    def release(self, name: str) -> None:
        """Oublie que `name` est prêt ou attendu, sans toucher aux tâches suivies."""
        self._ready.discard(name)
        self._awaiting.discard(name)

    # --- lecture ---------------------------------------------------------------

    def is_pending(self, name: str) -> bool:
        return name in self._pending_kinds

    def is_ready(self, name: str) -> bool:
        return name in self._ready

    def awaiting(self) -> frozenset[str]:
        return frozenset(self._awaiting)
