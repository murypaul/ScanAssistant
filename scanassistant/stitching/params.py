"""Paramètres nommés de l'analyse, avec leur provenance.

Les valeurs de départ viennent de la série réelle 2024_4_3 (plaque de verre,
D750 + 105 mm macro, 88 vues). Chaque étape ne dépend que de son sous-ensemble :
`digest` donne la clé de cache, donc un changement de seuil de liaison ne
refait ni la lecture ni l'appariement.
"""

from __future__ import annotations

from dataclasses import dataclass, fields

from scanassistant.utils.workcache import content_key


@dataclass(frozen=True)
class AnalysisParams:
    # --- Lecture et détection -------------------------------------------------
    detect_scale: float = 0.5
    """Réduction de l'image sur laquelle les points sont cherchés (SIFT a peu à gagner au-delà)."""
    max_features: int = 8000
    """Points SIFT gardés par vue ; plafonne les descripteurs (1 Mio par vue en octets)."""
    detect_gain: float = 4.0
    """Gain appliqué à la lumière linéaire avant l'encodage de détection : une plaque sombre
    donne sinon 1864 points en médiane. Une vue normalement exposée peut en demander moins."""
    saturation_cut: float = 0.95
    """Niveau encodé au-dessus duquel un pixel est saturé (exclu de l'étirement et du compte)."""
    stretch_percentiles: tuple[float, float] = (1.0, 99.0)
    """Étirement du contraste de détection, sur les pixels non saturés."""
    thumb_scale: float = 0.125
    """Réduction des vignettes de présélection (754 x 504 pour 6032 x 4032)."""
    thumb_features: int = 500
    # --- Mise de côté des vues ------------------------------------------------
    min_features: int = 100
    """Sous ce nombre de points, la vue est sans texture exploitable."""
    saturated_share: float = 0.9
    """Part de pixels (ou de photosites) saturés à partir de laquelle la vue est de table.

    La table lumineuse seule est saturée à 100 %. Les vues de bord de plaque, qui montrent la table
    sur une part de leur surface, atteignent 70 % au gain de détection de 4 et restent utilisables.
    """
    # --- Présélection sur vignettes -------------------------------------------
    preselect_ratio: float = 0.8
    preselect_ransac_px: float = 2.0
    preselect_min_inliers: int = 6
    """Rappel 99,1 % des paires retenues en pleine résolution pour 706 paires sur 3828."""
    # --- Appariement ----------------------------------------------------------
    match_ratio: float = 0.75
    """Test du rapport de Lowe."""
    min_ratio_matches: int = 20
    ransac_px: float = 3.0
    ransac_iterations: int = 10000
    link_min_inliers: int = 10
    """Correspondances retenues sous lesquelles une paire ne lie pas deux vues. Le CCTP dit 25 ;
    10 avec la plausibilité stricte ci-dessous retrouve 214 paires au lieu de 169 sur 2024_4_3."""
    strong_inliers: int = 25
    """À partir de là, plausibilité large."""
    warn_inliers: int = 100
    """Une paire plus faible est comptée « fragile » au rapport."""
    scale_range: tuple[float, float] = (0.9, 1.1)
    """Échelle locale (racine du déterminant au centre) plausible, 25 correspondances et plus."""
    scale_range_weak: tuple[float, float] = (0.95, 1.05)
    """Échelle plausible pour une paire de 10 à 24 correspondances."""
    max_perspective: float = 1e-4
    max_perspective_weak: float = 3e-5
    """Termes de perspective de l'homographie (1/px), grands et faibles liens."""
    refine: bool = True
    refine_half_window: int = 32
    refine_min_response: float = 0.15
    refine_max_shift_px: float = 3.0
    refine_max_points: int = 400
    refine_min_points: int = 8
    """Affinage sous-pixel par corrélation de phase de fenêtres de 64 px à pleine résolution."""
    # --- Graphe, doublons, grille ---------------------------------------------
    duplicate_shift_share: float = 0.05
    """Deux vues dont les centres sont plus proches que cette part de la largeur : même position."""
    # --- Exécution ------------------------------------------------------------
    workers: int | None = None
    """`None` : borné par la mémoire disponible et les coeurs."""
    memory_target_gib: float | None = None
    """Plafond facultatif de mémoire (Gio) pour brider volontairement ; `None` : toute la mémoire
    disponible moins la réserve."""
    memory_reserve_gib: float = 3.0
    recursive: bool = True

    def digest(self, *names: str) -> str:
        """Clé de cache des seuls paramètres nommés."""
        valid = {f.name for f in fields(self)}
        unknown = [n for n in names if n not in valid]
        if unknown:
            raise KeyError(f"unknown parameters: {unknown}")
        return content_key({n: getattr(self, n) for n in sorted(names)})


# Sous-ensembles de paramètres dont dépend chaque étape.
READ_FIELDS = (
    "refine",
    "detect_scale",
    "max_features",
    "detect_gain",
    "saturation_cut",
    "stretch_percentiles",
    "thumb_scale",
    "thumb_features",
)
PRESELECT_FIELDS = ("preselect_ratio", "preselect_ransac_px", "preselect_min_inliers")
MATCH_FIELDS = (
    "match_ratio",
    "min_ratio_matches",
    "ransac_px",
    "ransac_iterations",
    "link_min_inliers",
    "strong_inliers",
    "scale_range",
    "scale_range_weak",
    "max_perspective",
    "max_perspective_weak",
    "refine",
    "refine_half_window",
    "refine_min_response",
    "refine_max_shift_px",
    "refine_max_points",
    "refine_min_points",
)


def parameters_as_dict(params: AnalysisParams) -> dict[str, object]:
    return {f.name: getattr(params, f.name) for f in fields(params)}


PROJECTIVE_SIGMA_MAX = 1e-6
"""Plafond de `AlignParams.projective_sigma` (5 fois la valeur de départ) : au-delà, l'homographie
est libre et dérive (échelles de 0,82 à 1,61 sur la série réelle)."""


@dataclass(frozen=True)
class AlignParams:
    """Paramètres de l'ajustement global (valeurs de départ : série réelle 2024_4_3)."""

    # --- Modèle ---------------------------------------------------------------
    model: str = "auto"
    """`similarity`, `affine`, `homography` (régularisée) ou `auto` : le plus simple dont le
    suivant ne gagne pas `model_gain_min`. Essai réel 2 : similitude 1,34 px RMS, affine 1,13
    (gain 16 %), homographie 1,09 (gain 3,5 %) : affine."""
    model_gain_min: float = 0.10
    """Gain relatif de RMS qu'un modèle plus libre doit apporter pour être retenu."""
    scale_plausible: tuple[float, float] = (0.95, 1.05)
    """Échelle d'une vue hors de cette plage : modèle mal conditionné, écarté (homographies
    libres sur la série réelle 2024_4_3 : 0,82 à 1,61)."""
    anisotropy_max: float = 0.05
    estimate_distortion: bool = True
    distortion_limit: float = 0.3
    projective_sigma: float = 2e-7
    """Écart type a priori des termes projectifs (1/px, vue en pixels centrés) : un équerrage
    de 0,04 degré donne environ 4e-8 pour un 105 mm ; l'homographie libre de la série réelle
    atteignait 5e-5. Plafonné à `PROJECTIVE_SIGMA_MAX` : l'homographie libre reste impossible."""
    noise_px: float = 1.0
    """Bruit de pointé supposé, pour pondérer l'a priori projectif contre les résidus."""
    # --- Optimisation ---------------------------------------------------------
    loss: str = "huber"
    """`huber` ou `cauchy`."""
    loss_px: float = 2.0
    max_iterations: int = 40
    ftol: float = 1e-8
    dense_max_dim: int = 2400
    """Au-delà de ce nombre d'inconnues, gradient conjugué préconditionné au lieu de Cholesky."""
    pcg_rtol: float = 1e-6
    pcg_max_iter: int = 400
    max_points: int = 4_000_000
    """Plafond de correspondances gardées en mémoire (80 octets chacune environ, avec leur
    version corrigée) ; au-delà, chaque paire est éclaircie à pas régulier."""
    prune_px: float = 4.0
    """Une paire dont le résidu médian dépasse cela est écartée de l'ajustement (rapportée),
    tant que le graphe reste connexe. Essai réel 2 : 5,5 et 3,4 px, 9 et 10 correspondances."""
    prune_px_final: float = 3.0
    prune_max_share: float = 0.10
    # --- Îles -----------------------------------------------------------------
    place_islands: bool = True
    island_min_overlap: float = 0.12
    """Part de la vue qu'une vue voisine doit recouvrir pour entrer dans la corrélation."""
    island_coarse_scale: int = 4
    island_coarse_passes: int = 3
    island_min_response: float = 0.05
    island_fine_step_px: int = 200
    island_fine_margin_px: int = 150
    island_min_points: int = 8
    island_max_shift_px: float = 6.0
    island_fine_response: float = 0.15
    island_coherence_px: float = 2.5
    island_coherence_share: float = 0.6
    """Les correspondances fines d'une paire doivent s'accorder sur un décalage commun : une
    corrélation de textures sans rapport donne des décalages épars."""
    # --- Rapport et verdict ---------------------------------------------------
    good_rms_px: float = 1.0
    """Résidu RMS au plus 1 px pour « good » (tolérance visée par le cahier des charges)."""
    check_rms_px: float = 3.0
    """Au-delà : « bad » (3 px au maximum visé)."""
    seam_median_px: float = 2.0
    seam_rms_px: float = 4.0
    max_seams: int = 40
    coverage_cell_px: int = 32
    px_per_mm: float | None = None
    """Échelle déclarée par l'opérateur ; sans elle l'image maître est « sans échelle »."""
    progress_interval_s: float = 0.5

    def __post_init__(self) -> None:
        if self.projective_sigma > PROJECTIVE_SIGMA_MAX:
            object.__setattr__(self, "projective_sigma", PROJECTIVE_SIGMA_MAX)

    def digest(self, *names: str) -> str:
        valid = {f.name for f in fields(self)}
        unknown = [n for n in names if n not in valid]
        if unknown:
            raise KeyError(f"unknown parameters: {unknown}")
        return content_key({n: getattr(self, n) for n in sorted(names)})

    def full_digest(self) -> str:
        return self.digest(*(f.name for f in fields(self) if f.name != "progress_interval_s"))


# --- Rendu : photométrie, coutures, sorties ---------------------------------------------------

SEAM_FEATHER_PX = 300.0
"""Rampe de bord : le poids d'une vue croît comme (distance au bord / 300 px) au carré."""
SEAM_EDGE_PX = 4.0
"""Bande de bord de la vue jamais utilisée (interpolation et bord de capteur)."""
SEAM_KAPPA = 2.0
"""Poids de netteté : 10 ** (SEAM_KAPPA * min(S - S_max, 0)), S en log10 d'énergie de bande."""
SEAM_SATURATED_WEIGHT = 1e-3
"""Facteur sur le poids d'un pixel saturé : une vue non saturée prend la place si elle existe."""
SEAM_SHARPNESS_FLOOR = 1e-6
"""Plancher du facteur de netteté (ordre de grandeur numérique, jamais atteint en pratique)."""
SEAM_BLOCK_MARGIN_PX = 192
"""Marge de chaque bloc de rendu : la carte de netteté dépend de pixels jusqu'à 156 px de distance ;
multiple de 64 pour l'alignement des fenêtres."""


@dataclass(frozen=True)
class RenderParams:
    """Photométrie, coutures, rendu par bandes et sorties de l'image maître."""

    # --- Coutures -----------------------------------------------------------------------
    feather_px: float = SEAM_FEATHER_PX
    edge_px: float = SEAM_EDGE_PX
    sharp_kappa: float = SEAM_KAPPA
    saturated_weight: float = SEAM_SATURATED_WEIGHT
    block_margin_px: int = SEAM_BLOCK_MARGIN_PX
    clip_level: float = 0.98
    """Un pixel de vue au-dessus de ce niveau (lumière linéaire, 1 = blanc) est saturé."""
    # --- Photométrie (AS-04, AS-09) -----------------------------------------------------------
    photo_step_px: int = 96
    """Pas de la grille de points d'échantillonnage dans l'image maître."""
    photo_margin_px: int = 60
    """Distance minimale d'un point au bord de chacune des vues qui le portent."""
    photo_dark_min: float = 0.01
    photo_sat_max: float = 0.9
    photo_flat_max: float = 0.06
    """Contraste relatif maximal (écart type / moyenne sur 5 x 5 au quart) d'un point retenu."""
    photo_huber: float = 0.01
    """Seuil du Huber (log) : un résidu plus grand pèse moins. Série réelle, 3 termes, écart aux
    coutures (18 paires) : 0,04 -> 0,69 %, 0,02 -> 0,58 %, 0,01 -> 0,51 %, 0,005 -> idem."""
    photo_vignetting_terms: int = 3
    """Termes du vignetage radial par canal : `exp(v2 r² + v4 r⁴ + v6 r⁶ [+ v8 r⁸])`, 2 à 4. Série
    réelle (84 vues), écart aux coutures : 2 termes 1,00 %, 3 termes 0,58 %, 4 termes 0,54 %.
    Série synthétique de 7 vues : 4 termes extrapolent mal le coin (4,8 points d'écart sur la
    chute du coin, coutures huit fois plus mauvaises) : 3 par défaut."""
    field_view: str | None = None
    """Identifiant d'une vue de champ (surface uniforme, même objectif et ouverture)."""
    field_mode: str = "check"
    """`check` : contrôle du vignetage estimé ; `apply` : le vignetage de la vue de champ remplace
    l'estimation."""
    field_saturated_max: float = 0.01
    """Une vue de champ dont une plus grande part de pixels est saturée est écartée."""
    # --- Rendu ---------------------------------------------------------------------------------
    band_px: int | None = None
    """Hauteur de bloc et de bande ; `None` : choisie d'après la mémoire (multiple de 4)."""
    workers: int | None = None
    cache_views: int | None = None
    memory_target_gib: float | None = None
    """Plafond facultatif ; `None` : mémoire disponible moins la réserve."""
    memory_reserve_gib: float = 3.0
    # --- Sorties --------------------------------------------------------------------------------
    tile_px: int = 512
    compression: str = "zlib"
    preview_long_edge_px: int = 6000
    preview_quality: int = 90
    early_preview_px: int = 1200
    # --- Contrôles (QA-10) ---------------------------------------------------------------------
    seam_flat_max: float = 0.03
    """Contraste relatif maximal d'une bande de couture mesurée (contenu plat)."""
    seam_segment_px: int = 64
    progress_interval_s: float = 1.0

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "photo_vignetting_terms", min(max(self.photo_vignetting_terms, 2), 4)
        )

    def digest(self, *names: str) -> str:
        valid = {f.name for f in fields(self)}
        unknown = [n for n in names if n not in valid]
        if unknown:
            raise KeyError(f"unknown parameters: {unknown}")
        return content_key({n: getattr(self, n) for n in sorted(names)})

    def output_digest(self) -> str:
        """Clé de ce qui change l'image écrite (ni mémoire, ni fils, ni taille de bande)."""
        skip = {
            "band_px",
            "workers",
            "cache_views",
            "memory_target_gib",
            "memory_reserve_gib",
            "progress_interval_s",
        }
        return self.digest(*(f.name for f in fields(self) if f.name not in skip))
