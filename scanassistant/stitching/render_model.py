"""Résultat du rendu de l'image maître : figé, sérialisable (`render.json`)."""

from __future__ import annotations

from dataclasses import dataclass, field

RENDER_SCHEMA_VERSION = 1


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
    vignetting: tuple[tuple[float, float], ...]  # (v2, v4) par canal, `exp(v2 r² + v4 r⁴)`
    corner_pct: tuple[float, ...]
    before_median_pct: float
    after_median_pct: float
    pair_median_pct: float
    pair_p95_pct: float
    pair_max_pct: float
    pairs_over_half_pct: int
    pair_count: int
    reference_view: str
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


@dataclass(frozen=True)
class RenderStats:
    seconds_by_stage: dict[str, float] = field(default_factory=dict)
    peak_memory_bytes: int | None = None
    peak_memory_by_stage: dict[str, int] = field(default_factory=dict)
    workers: int = 1
    band_px: int = 0
    cache_views: int = 0
    plan_source: str = ""
    planned_bytes: int = 0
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
