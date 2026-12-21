"""File d'événements bornée entre un fil de travail et un consommateur lent.

Générique, sans dépendance à Qt. Le producteur appelle `put` depuis son fil ; le consommateur
appelle `drain` à son rythme. Un événement dont `merge` donne une clé remplace le précédent de
même clé encore en attente (seul le dernier compte : avancement, positions provisoires) ; les
autres gardent leur ordre. Au-delà de `maxlen`, les plus anciens sont écartés et comptés.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Hashable
from typing import Any, Generic, TypeVar

T = TypeVar("T")

DEFAULT_MAXLEN = 20000
_DEAD: Any = object()


class EventQueue(Generic[T]):
    def __init__(
        self,
        *,
        maxlen: int = DEFAULT_MAXLEN,
        merge: Callable[[T], Hashable | None] | None = None,
    ) -> None:
        self._maxlen = maxlen
        self._merge = merge
        self._lock = threading.Lock()
        self._items: deque[list[T]] = deque()
        self._live = 0
        self._latest: dict[Hashable, list[T]] = {}
        self.dropped = 0
        """Événements écartés faute de place ; seul un consommateur à l'arrêt en voit."""

    def put(self, event: T) -> bool:
        """Range l'événement ; vrai si la file était vide (le consommateur doit être réveillé).

        Un événement fusionné passe en fin de file : il reste le plus récent de ce qui est en
        attente, donc jamais livré avant un événement qui l'a précédé.
        """
        key = self._merge(event) if self._merge is not None else None
        with self._lock:
            was_empty = self._live == 0
            old = self._latest.get(key) if key is not None else None
            if old is not None and old[0] is not _DEAD:
                old[0] = _DEAD
                self._live -= 1
            slot = [event]
            if key is not None:
                self._latest[key] = slot
            self._items.append(slot)
            self._live += 1
            if len(self._items) > 4 * self._live + 1000:
                self._items = deque(s for s in self._items if s[0] is not _DEAD)
            while self._live > self._maxlen:
                oldest = self._items.popleft()
                if oldest[0] is _DEAD:
                    continue
                oldest[0] = _DEAD
                self._live -= 1
                self.dropped += 1
            return was_empty

    def drain(self) -> list[T]:
        with self._lock:
            events = [slot[0] for slot in self._items if slot[0] is not _DEAD]
            self._items.clear()
            self._latest.clear()
            self._live = 0
        return events

    def __len__(self) -> int:
        with self._lock:
            return self._live
