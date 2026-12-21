"""Événements d'avancement propres à l'assemblage.

S'ajoutent aux événements génériques de `core.longtask` (`StageStarted`,
`Heartbeat`, `TaskError`...). Chacun porte du contenu que l'écran peut montrer
tout de suite : la vignette d'une vue lue, une paire trouvée, des positions
provisoires.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from scanassistant.core.longtask import TaskEvent
from scanassistant.stitching.model import (
    PairMatch,
    ProvisionalPosition,
    SetAside,
    ViewSource,
)


@dataclass(frozen=True)
class ViewInspected(TaskEvent):
    """Un fichier a été inventorié ; `thumbnail` est un RVB 8 bits réduit, ou `None`."""

    view: ViewSource
    thumbnail: np.ndarray | None
    cached: bool = False


@dataclass(frozen=True)
class FeaturesFound(TaskEvent):
    view_id: str
    n_points: int
    cached: bool = False


@dataclass(frozen=True)
class PairEvaluated(TaskEvent):
    pair: PairMatch
    cached: bool = False


@dataclass(frozen=True)
class ViewSetAside(TaskEvent):
    entry: SetAside


@dataclass(frozen=True)
class PositionsProvisional(TaskEvent):
    positions: tuple[ProvisionalPosition, ...]
    n_islands: int


@dataclass(frozen=True)
class AdjustIteration(TaskEvent):
    """Une itération acceptée de l'ajustement global."""

    model: str
    iteration: int
    cost: float


@dataclass(frozen=True)
class IslandPlaced(TaskEvent):
    views: tuple[str, ...]
    placed: bool
    reason: str = ""
