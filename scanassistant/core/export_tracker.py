"""Suivi des exports en vol : ce qui est attendu, prêt ou périmé pour chaque nom.

Ne connaît ni la file, ni le journal, ni les fichiers : la session interroge, puis agit.
Aucun verrou : l'objet suit la discipline de fil de la session qui le possède.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class StaleCompletion:
    """Fin d'un export remplacé ou abandonné alors qu'il tournait déjà."""

    orphan: bool  # ce qu'il vient d'écrire n'appartient plus à aucune image
    last: bool  # plus aucune fin périmée attendue pour ce nom


class ExportTracker:
    """État des exports par nom d'image.

    Les fins périmées sont décomptées par nom : les premières à arriver après une
    nouvelle demande sont tenues pour celles de l'ancienne.
    """

    def __init__(self) -> None:
        self._pending_kinds: dict[str, set[str]] = {}
        self._ready: set[str] = set()  # exportés, pas encore validés
        self._awaiting: set[str] = set()  # validés, exports pas encore finis
        self._stale: dict[str, int] = {}
        self._stale_orphans: set[str] = set()  # fins périmées dont le fichier est à supprimer

    # --- demandes --------------------------------------------------------------

    def request(self, name: str, kinds: Iterable[str], *, in_flight: int) -> None:
        """Nouvelle demande pour `name`, qui remplace les `in_flight` tâches déjà lancées.

        `in_flight` compte aussi les tâches déjà périmées et pas encore finies : le
        décompte est porté à cette valeur, jamais additionné.
        """
        if in_flight > self._stale.get(name, 0):
            self._stale[name] = in_flight
        self._pending_kinds[name] = set(kinds)

    def mark_ready(self, name: str) -> None:
        """`name` n'a plus rien à attendre avant sa validation."""
        self._ready.add(name)

    # --- fins de tâche ---------------------------------------------------------

    def take_stale(self, name: str) -> StaleCompletion | None:
        """Décompte une fin périmée de `name` ; `None` si la fin est à prendre en compte."""
        count = self._stale.get(name)
        if not count:
            return None
        remaining = count - 1
        if remaining > 0:
            self._stale[name] = remaining
        else:
            del self._stale[name]
        return StaleCompletion(orphan=name in self._stale_orphans, last=remaining == 0)

    def end_cleanup(self, name: str) -> None:
        """Le dernier orphelin de `name` est supprimé : les exports suivants sont gardés."""
        self._stale_orphans.discard(name)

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

    def forget(self, name: str, *, in_flight: int) -> None:
        """Abandonne `name` (rejet, renommage) : les `in_flight` tâches encore lancées
        deviennent périmées et leurs fichiers orphelins."""
        if in_flight:
            self._stale[name] = max(self._stale.get(name, 0), in_flight)
            self._stale_orphans.add(name)
        self.failed(name)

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
