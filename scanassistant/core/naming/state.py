"""État des compteurs, sérialisable pour la reprise (compatible `utils/persistence.py`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scanassistant.utils.persistence import Persisted, Reader, to_plain

SCHEMA_VERSION = 1


@dataclass
class CounterState(Persisted):
    """Valeur suivante et dernière valeur du champ de remise à zéro, par compteur.

    Les clés sont l'indice du compteur dans la formule, en texte (clés JSON).
    Le moteur ne modifie jamais un état reçu : il en renvoie un nouveau.
    """

    schema_version: int = SCHEMA_VERSION
    next_values: dict[str, int] = field(default_factory=dict)
    reset_keys: dict[str, str] = field(default_factory=dict)

    def copy(self) -> CounterState:
        clone = CounterState(self.schema_version, dict(self.next_values), dict(self.reset_keys))
        clone.unknown_fields.update(self.unknown_fields)
        return clone

    def with_next(self, index: int, value: int) -> CounterState:
        """Copie où le compteur `index` rendra `value` au prochain nom (réglage manuel)."""
        clone = self.copy()
        clone.next_values[str(index)] = value
        return clone

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any], file: Path | str = "naming_state") -> CounterState:
        """Lecture tolérante : clé absente = défaut, clé inconnue conservée."""
        state = Reader(file).build(cls, data)
        state.next_values = {str(k): int(v) for k, v in state.next_values.items()}
        state.reset_keys = {str(k): str(v) for k, v in state.reset_keys.items()}
        return state
