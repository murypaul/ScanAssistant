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
from scanassistant.stitching.align_model import AlignmentResult
from scanassistant.stitching.model import (
    AnalysisResult,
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


@dataclass(frozen=True)
class PhotometryEstimated(TaskEvent):
    """Gains et vignetage estimés : `corner_pct` (par canal), écart restant aux paires (médiane,
    par paire, de la moyenne des |résidus|)."""

    n_views: int
    n_pairs: int
    corner_pct: tuple[float, ...]
    pair_median_pct: float
    pair_p95_pct: float
    field_view_used: bool | None = None


@dataclass(frozen=True)
class PreviewReady(TaskEvent):
    """Aperçu basse résolution de l'image maître, RVB 8 bits sRVB plus alpha `(h, w, 4)`."""

    image: np.ndarray
    scale: float  # taille de l'aperçu / taille de l'image maître


@dataclass(frozen=True)
class BandRendered(TaskEvent):
    """Une bande est écrite ; `thumbnail` est la bande réduite (RVB 8 bits sur gris, `(h, w, 3)`).

    `y0`, `y1` : lignes de la bande dans l'image maître ; `eta_s` : temps restant estimé.
    """

    index: int
    n_bands: int
    y0: int
    y1: int
    thumbnail: np.ndarray
    scale: float
    eta_s: float | None
    peak_memory_bytes: int | None = None


@dataclass(frozen=True)
class AnalysisFinished(TaskEvent):
    """L'analyse est terminée (ou reprise du dossier de travail) : grille, paires, réglages."""

    result: AnalysisResult


@dataclass(frozen=True)
class AlignmentFinished(TaskEvent):
    """L'ajustement est terminé : modèle, résidu, emprise, vues non placées."""

    result: AlignmentResult
