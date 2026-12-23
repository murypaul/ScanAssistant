"""Résultat du rendu de l'image maître : figé, sérialisable (`render.json`)."""

from __future__ import annotations

from dataclasses import dataclass, field

RENDER_SCHEMA_VERSION = 3


@dataclass(frozen=True)
class ViewPhotometry:
    view_id: str
    gains: tuple[float, float, float]  # R, V, B, 1 = vue de référence
    n_samples: int


@dataclass(frozen=True)
class FieldViewInfo:
    view_id: str
    used: bool
    reason: str
    saturated_share: float
    corner_pct: tuple[float, ...] = ()
    mean_difference_pct: float | None = None


@dataclass(frozen=True)
class PhotometrySummary:
    views: tuple[ViewPhotometry, ...]
    vignetting: tuple[tuple[float, ...], ...]  # (v2, v4, v6) par canal, `exp(v2 r² + v4 r⁴ + ...)`
    corner_pct: tuple[float, ...]
    before_median_pct: float
    after_median_pct: float
    pair_median_pct: float
    """Médiane, par paire de vues, de la moyenne des |résidus| (estimation avant rendu)."""
    pair_p95_pct: float
    pair_max_pct: float
    pairs_over_half_pct: int
    pair_count: int
    reference_view: str
    pair_end_median_pct: float = 0.0
    """Médiane, par paire, de l'écart à l'extrémité du recouvrement la plus écartée."""
    pair_end_p95_pct: float = 0.0
    pair_signed_median_pct: float = 0.0
    """Ancienne mesure (|moyenne signée| par paire), gardée pour comparaison : les signes s'y
    annulent."""
    field_view: FieldViewInfo | None = None
    vignetting_source: str = "estimated"  # ou "field_view"
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class SeamReport:
    """Écarts aux coutures sur contenu plat (QA-10) et marche de netteté entre les deux côtés."""

    segments: int
    pairs: int
    flat_share: float
    segment_median_pct: float
    segment_p95_pct: float
    pair_median_pct: float
    pair_p95_pct: float
    pair_max_pct: float
    pairs_over_half_pct: int
    sharpness_step_median: float
    sharpness_step_p95: float
    worst_pairs: tuple[tuple[str, str, float], ...] = ()
    pairs_over: tuple[tuple[str, str, float], ...] = ()
    """Toutes les paires dont l'écart moyen dépasse 0,5 %, les pires d'abord (carte de QA-10)."""


@dataclass(frozen=True)
class ViewSharpness:
    """Retard de netteté d'une vue sur la plus nette des vues qui la recouvrent (décades de S)."""

    view_id: str
    softness: float | None
    """Moyenne sur les zones mesurées, pondérée par le nombre de cases ; `None` si non mesurée."""
    relative: float | None
    """`softness` moins la médiane de la série : positif, la vue est plus floue que la série."""
    cells: int
    zones: tuple[float | None, ...] = ()
    """Retard par zone 3 x 3 de la vue (haut gauche, haut, haut droite, gauche, ...) ; `None` : trop
    peu de cases communes pour mesurer."""


@dataclass(frozen=True)
class SharpnessReport:
    """Netteté relative de la série (CT-03, QA-07) : informative, jamais un refus."""

    views: tuple[ViewSharpness, ...]
    series_median: float | None
    zone_median: tuple[float | None, ...]
    """Médiane sur les vues du retard de chaque zone 3 x 3 : motif répété d'une vue à l'autre."""
    corner_gap: float | None
    """Plus grand écart entre coins opposés de `zone_median` (décades)."""
    softer_corner: str | None
    """Coin le plus flou du motif (`top left`, `top right`, `bottom left`, `bottom right`)."""
    cells: int = 0


@dataclass(frozen=True)
class RenderStats:
    seconds_by_stage: dict[str, float] = field(default_factory=dict)
    peak_memory_bytes: int | None = None
    """Pointe de mémoire privée (pages anonymes et partagées), celle que le plan borne."""
    peak_rss_bytes: int | None = None
    """Pointe de mémoire résidente totale, fichiers mappés compris (pour le rapport)."""
    peak_file_bytes: int | None = None
    """Pointe de la part des fichiers mappés (vues développées, fichiers de travail)."""
    peak_memory_by_stage: dict[str, int] = field(default_factory=dict)
    workers: int = 1
    band_px: int = 0
    cache_views: int = 0
    plan_source: str = ""
    planned_bytes: int = 0
    """Mémoire privée prévue par le plan."""
    planned_mapped_bytes: int = 0
    """Fichiers mappés prévus (cache de vues, niveau 1 de la pyramide, carte des jointures)."""
    n_blocks: int = 0
    mean_views_per_block: float = 0.0
    megapixels_per_second: float = 0.0
    reused: bool = False


@dataclass(frozen=True)
class RenderResult:
    schema_version: int
    input_key: str
    out_path: str
    joints_path: str | None
    preview_path: str | None
    width: int
    height: int
    megapixels: float
    file_bytes: int
    levels: tuple[tuple[int, int], ...]
    views_rendered: tuple[str, ...]
    joints_labels: dict[str, str]  # valeur de l'étiquette (texte) -> identifiant de vue
    full_rect: tuple[float, float, float, float] | None  # plus grand rectangle couvert (P2)
    covered_share: float
    photometry: PhotometrySummary | None
    seams: SeamReport | None
    white_balance: tuple[float, ...] | None
    stats: RenderStats = field(default_factory=RenderStats)
    errors: tuple[str, ...] = ()
    cancelled: bool = False
    sharpness: SharpnessReport | None = None
    pixels_sha256: str = ""
    """SHA-256 des pixels du niveau 0 : RVBA, 16 bits petit-boutiste, lignes de haut en bas, sans
    en-tête ni compression. Même valeur quel que soit le découpage en bandes."""
