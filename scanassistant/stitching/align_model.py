"""Résultat de l'ajustement global : figé, sérialisable (`alignment.json`), rejouable.

Convention de la transformation d'une vue vers l'image maître :
`maître = matrix * [idéal, 1]`, où `idéal` est le pixel capturé corrigé de la
distorsion (`imaging.radial.undistort_centered`, `distortion.b`, centre et
rayon de la vue) puis recentré. `matrix` (3 x 3, ligne par ligne) inclut le
décalage d'origine : l'image maître commence à (0, 0) en haut à gauche de
l'emprise. Les paires rapportées utilisent les mêmes pixels maîtres.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

ALIGN_SCHEMA_VERSION = 2


class AlignVerdict(StrEnum):
    GOOD = "good"
    TO_CHECK = "to_check"
    BAD = "bad"


class UnplacedReason(StrEnum):
    NO_HINT = "no_hint"  # aucune position de départ
    NO_OVERLAP = "no_overlap"  # aucune vue de la série ne la recouvre à la position estimée
    NO_CORRELATION = "no_correlation"  # recouvrement sans correspondance fiable
    NO_IMAGE = "no_image"  # image de corrélation introuvable
    NOT_REQUESTED = "not_requested"  # placement automatique désactivé, aucune position fournie


@dataclass(frozen=True)
class ViewTransform:
    view_id: str
    matrix: tuple[float, ...]  # 9 valeurs, ligne par ligne
    center: tuple[float, float]  # centre de la vue dans l'image maître
    scale: float
    rotation_deg: float
    anisotropy: float
    width: int
    height: int
    placement: str = "linked"  # "linked", "island" (placée par corrélation), "manual"


@dataclass(frozen=True)
class Distortion:
    b: float
    estimated: bool
    radius_norm_px: float | None = None


@dataclass(frozen=True)
class ModelFit:
    """Un modèle essayé : résidu, étendue des échelles, conditionnement, verdict du choix."""

    model: str
    n_params_per_view: int
    rms_px: float
    median_px: float
    scale_min: float
    scale_max: float
    anisotropy_max: float
    well_conditioned: bool
    gain_vs_previous: float | None  # gain relatif de RMS sur le modèle précédent
    chosen: bool = False
    extent_mpx: float | None = None
    iterations: int = 0
    converged: bool = True


@dataclass(frozen=True)
class Extent:
    width: int
    height: int
    megapixels: float
    covered_share: float  # part de l'emprise couverte par au moins une vue
    # plus grand rectangle entièrement couvert, en pixels maîtres (recadrage)
    full_rect: tuple[float, float, float, float] | None  # x, y, largeur, hauteur
    full_rect_mpx: float | None
    cell_px: int


@dataclass(frozen=True)
class PairResidual:
    view_a: str
    view_b: str
    n_points: int
    rms_px: float
    median_px: float
    max_px: float
    mean_dx: float  # biais moyen de la paire (maître : a moins b)
    mean_dy: float
    used: bool  # entrée dans l'ajustement
    source: str = "analysis"  # "analysis" ou "island"
    rejected_reason: str | None = None


@dataclass(frozen=True)
class ViewResidual:
    view_id: str
    n_pairs: int
    n_points: int
    rms_px: float
    max_px: float


@dataclass(frozen=True)
class Seam:
    """Couture à vérifier : paire au résidu élevé et sa zone dans l'image maître."""

    view_a: str
    view_b: str
    rms_px: float
    median_px: float
    max_px: float
    reason: str  # "median", "rms" ou "rejected"
    x0: float
    y0: float
    x1: float
    y1: float
    n_points: int


@dataclass(frozen=True)
class DisagreementCell:
    """Désaccord des correspondances dans une case de l'image maître (`x`, `y` : indices)."""

    x: int
    y: int
    n_points: int
    max_px: float
    rejected: int
    """Points de paires écartées de l'ajustement."""
    over: int
    """Points dont le résidu dépasse le seuil `over_px` de la carte."""


@dataclass(frozen=True)
class Disagreement:
    """Carte du désaccord local aux jointures, mesurée avant toute déformation locale (QA-09)."""

    cell_px: int
    over_px: float
    cells: tuple[DisagreementCell, ...]
    n_points: int = 0
    rejected_points: int = 0
    over_points: int = 0


@dataclass(frozen=True)
class Unplaced:
    view_id: str
    reason: UnplacedReason
    island: tuple[str, ...] = ()
    detail: str = ""


@dataclass(frozen=True)
class ScaleInfo:
    px_per_mm: float | None
    source: str  # "declared" ou "none" : jamais déduite d'une seule vue
    master_width_mm: float | None = None
    master_height_mm: float | None = None


@dataclass(frozen=True)
class AlignStats:
    seconds_by_stage: dict[str, float] = field(default_factory=dict)
    peak_memory_bytes: int | None = None
    n_points: int = 0
    n_points_thinned: int = 0
    iterations: int = 0
    solver: str = ""
    reused: bool = False


@dataclass(frozen=True)
class AlignmentResult:
    schema_version: int
    input_key: str  # clé de l'analyse et des paramètres : même clé, même résultat
    folder: str
    model: str
    reference_view: str
    frame_origin: tuple[float, float]  # origine maître : position dans le repère d'ajustement
    distortion: Distortion
    views: tuple[ViewTransform, ...]
    unplaced: tuple[Unplaced, ...]
    model_fits: tuple[ModelFit, ...]
    extent: Extent | None
    rms_px: float
    median_px: float
    max_px: float
    pairs: tuple[PairResidual, ...]
    view_residuals: tuple[ViewResidual, ...]
    seams: tuple[Seam, ...]
    verdict: AlignVerdict
    verdict_reasons: tuple[str, ...]
    scale: ScaleInfo
    stats: AlignStats = field(default_factory=AlignStats)
    errors: tuple[str, ...] = ()
    cancelled: bool = False
    manual_placements: dict[str, tuple[float, float]] = field(default_factory=dict)
    """Positions de centre données de l'extérieur, dans le repère d'ajustement (rejouables)."""
    disagreement: Disagreement | None = None
