"""Modèles de données de l'analyse : figés, sérialisables en JSON.

`to_plain` / `from_plain` (`utils.persistence`) font l'aller-retour ; les
résultats des étapes suivantes (ajustement global, rendu, projet rejouable)
s'ajoutent à `AnalysisResult` sans changer ce qui est ici.
Les coordonnées sont en pixels pleine résolution de chaque vue.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from scanassistant.metadata.exif_reader import CaptureSettings

SCHEMA_VERSION = 1


class SetAsideReason(StrEnum):
    """Pourquoi une vue ne figure pas dans la grille."""

    UNREADABLE = "unreadable"
    FEATURELESS = "featureless"
    SATURATED = "saturated"
    DUPLICATE = "duplicate"
    NO_NEIGHBOUR = "no_neighbour"


class PairVerdict(StrEnum):
    LINKED = "linked"
    TOO_FEW = "too_few"
    NO_MODEL = "no_model"
    IMPLAUSIBLE = "implausible"


@dataclass(frozen=True)
class ViewSource:
    """Une vue du dossier : fichier, empreinte, dimensions, réglages lus."""

    view_id: str
    path: str  # relatif au dossier des vues
    kind: str  # "raw" ou "raster"
    width: int
    height: int
    size_bytes: int
    mtime_ns: int
    fingerprint: str
    settings: CaptureSettings = field(default_factory=CaptureSettings)
    camera_wb: tuple[float, ...] | None = None


@dataclass(frozen=True)
class ViewStats:
    """Ce que la lecture d'une vue a mesuré."""

    view_id: str
    n_points: int
    n_thumb_points: int
    saturated_share: float
    median_luma: float
    sensor_clipped_share: float | None = None


@dataclass(frozen=True)
class SetAside:
    view_id: str
    reason: SetAsideReason
    detail: str = ""
    duplicate_of: str | None = None


@dataclass(frozen=True)
class PairMatch:
    """Résultat de l'appariement de deux vues.

    `homography` envoie les pixels de `view_b` dans ceux de `view_a`. Les
    correspondances retenues (affinées si `refined`) sont dans le dossier de travail :
    `matching.load_correspondences`.
    """

    view_a: str
    view_b: str
    ratio_matches: int
    inliers: int
    verdict: PairVerdict
    homography: tuple[float, ...] | None = None
    scale: float | None = None
    perspective: float | None = None
    shift_px: float | None = None
    refined: bool = False
    n_points: int = 0
    residual_median_px: float | None = None
    points_key: str | None = None  # clé des correspondances dans le dossier de travail

    @property
    def linked(self) -> bool:
        return self.verdict is PairVerdict.LINKED


@dataclass(frozen=True)
class Link:
    """Arête du graphe de voisinage."""

    view_a: str
    view_b: str
    inliers: int
    fragile: bool  # sous le seuil d'avertissement


@dataclass(frozen=True)
class Island:
    """Groupe de vues relié entre lui mais pas au reste de la série."""

    views: tuple[str, ...]
    best_outside_inliers: int  # meilleure paire vers l'extérieur (refusée ou plausible)


@dataclass(frozen=True)
class NeighbourGraph:
    views: tuple[str, ...]
    links: tuple[Link, ...]
    components: tuple[tuple[str, ...], ...]  # la plus grande d'abord
    islands: tuple[Island, ...]  # composantes de 2 vues ou plus, hors la principale


@dataclass(frozen=True)
class ProvisionalPosition:
    """Position d'une vue (son centre) dans le repère de la planche, translation seule."""

    view_id: str
    component: int
    x: float
    y: float


@dataclass(frozen=True)
class GridCell:
    view_id: str
    row: int
    col: int


@dataclass(frozen=True)
class GridLayout:
    """Grille retrouvée dans le graphe de voisinage."""

    rows: int
    cols: int
    cells: tuple[GridCell, ...]
    empty_cells: int
    orientation_deg: float
    col_step_px: float
    row_step_px: float
    step_spread: float  # écart type relatif des pas
    collisions: tuple[tuple[str, ...], ...]  # vues tombées dans une même case
    pattern: str  # "rows", "serpentine_rows", "columns", "serpentine_columns", "free"
    pattern_score: float
    adjacent_pct: float
    shooting_order: tuple[str, ...]


@dataclass(frozen=True)
class SettingGroup:
    value: str
    views: tuple[str, ...]


@dataclass(frozen=True)
class SettingsGap:
    """Un réglage qui n'est pas le même pour toutes les vues."""

    name: str
    groups: tuple[SettingGroup, ...]  # le groupe le plus nombreux d'abord


@dataclass(frozen=True)
class AnalysisStats:
    seconds_by_stage: dict[str, float] = field(default_factory=dict)
    peak_memory_bytes: int | None = None
    workers: int = 1
    pairs_candidate: int = 0
    pairs_total: int = 0
    reused_from_cache: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class AnalysisResult:
    """Tout ce que l'analyse a trouvé ; point de départ de l'ajustement global."""

    schema_version: int
    folder: str
    white_balance: tuple[float, ...] | None
    views: tuple[ViewSource, ...]
    view_stats: tuple[ViewStats, ...]
    kept: tuple[str, ...]
    set_aside: tuple[SetAside, ...]
    pairs: tuple[PairMatch, ...]
    graph: NeighbourGraph
    positions: tuple[ProvisionalPosition, ...]
    grid: GridLayout | None
    settings_gaps: tuple[SettingsGap, ...]
    stats: AnalysisStats = field(default_factory=AnalysisStats)
    errors: tuple[str, ...] = ()
    cancelled: bool = False
    view_keys: dict[str, str] = field(default_factory=dict)
    """Clé de lecture de chaque vue dans le dossier de travail (image de corrélation `gray`)."""
