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
    memory_target_gib: float = 8.0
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
