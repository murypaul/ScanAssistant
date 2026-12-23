"""Modèles de transformation d'une vue vers l'image maître, mesures d'échelle et emprise.

Une vue est envoyée dans l'image maître par `H` (3 x 3) appliquée à ses points
**idéaux et centrés** (corrigés de la distorsion, origine au centre de la vue) :
la translation de `H` est donc la position du centre de la vue, et les termes
linéaires (échelle, rotation) ne sont pas mêlés à elle.

Quatre modèles, du plus simple au plus libre : translation, similitude, affine,
homographie. L'homographie n'entre jamais libre dans l'ajustement : ses deux
termes projectifs sont tirés vers zéro par un a priori (voir `adjust.py`).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import cv2
import numpy as np

from scanassistant.imaging import radial


class ModelKind(StrEnum):
    TRANSLATION = "translation"
    SIMILARITY = "similarity"
    AFFINE = "affine"
    HOMOGRAPHY = "homography"


@dataclass(frozen=True)
class ModelSpec:
    kind: ModelKind
    base: np.ndarray  # (3, 3) : H = base + sum params[k] * basis[k]
    basis: np.ndarray  # (m, 3, 3)
    identity: np.ndarray  # paramètres de l'identité, (m,)
    translation: tuple[int, int] = (0, 1)  # indices de tx et ty
    projective: tuple[int, ...] = ()  # indices des termes projectifs (a priori)

    @property
    def n_params(self) -> int:
        return len(self.basis)


def _unit(row: int, col: int, value: float = 1.0) -> np.ndarray:
    e = np.zeros((3, 3))
    e[row, col] = value
    return e


def _make_specs() -> dict[ModelKind, ModelSpec]:
    base = np.zeros((3, 3))
    base[2, 2] = 1.0
    translation = np.array([_unit(0, 2), _unit(1, 2)])
    similarity = np.array(
        [_unit(0, 0) + _unit(1, 1), _unit(0, 1, -1.0) + _unit(1, 0), *translation]
    )
    affine = np.array([_unit(r, c) for r in range(2) for c in range(3)])
    homography = np.array([*affine, _unit(2, 0), _unit(2, 1)])
    return {
        ModelKind.TRANSLATION: ModelSpec(
            ModelKind.TRANSLATION,
            np.eye(3),
            translation,
            np.zeros(2),
            (0, 1),
        ),
        ModelKind.SIMILARITY: ModelSpec(
            ModelKind.SIMILARITY, base, similarity, np.array([1.0, 0.0, 0.0, 0.0]), (2, 3)
        ),
        ModelKind.AFFINE: ModelSpec(
            ModelKind.AFFINE, base, affine, np.array([1.0, 0.0, 0.0, 0.0, 1.0, 0.0]), (2, 5)
        ),
        ModelKind.HOMOGRAPHY: ModelSpec(
            ModelKind.HOMOGRAPHY,
            base,
            homography,
            np.array([1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]),
            (2, 5),
            projective=(6, 7),
        ),
    }


SPECS = _make_specs()


def matrix(kind: ModelKind, params: np.ndarray) -> np.ndarray:
    spec = SPECS[kind]
    return spec.base + np.tensordot(params, spec.basis, axes=1)


def params_from_matrix(kind: ModelKind, h: np.ndarray) -> np.ndarray:
    """Paramètres du modèle `kind` les plus proches de `h` (projection)."""
    h = np.asarray(h, dtype=np.float64) / h[2, 2]
    if kind is ModelKind.TRANSLATION:
        return np.array([h[0, 2], h[1, 2]])
    if kind is ModelKind.SIMILARITY:
        return np.array([(h[0, 0] + h[1, 1]) / 2.0, (h[1, 0] - h[0, 1]) / 2.0, h[0, 2], h[1, 2]])
    if kind is ModelKind.AFFINE:
        return h[:2].ravel().copy()
    return np.concatenate([h[:2].ravel(), h[2, :2]])


def convert(params: np.ndarray, source: ModelKind, target: ModelKind) -> np.ndarray:
    return params_from_matrix(target, matrix(source, params))


def apply(h: np.ndarray, points: np.ndarray) -> np.ndarray:
    """`H` appliquée à des points `(N, 2)`."""
    q = points @ h[:2, :2].T + h[:2, 2]
    w = points @ h[2, :2] + h[2, 2]
    return q / w[:, None]


def jacobians(
    kind: ModelKind, params: np.ndarray, centered: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Image des points et ses dérivées : `(q (N,2), dq/dparams (N,2,m), dq/dpoint (N,2,2))`."""
    spec = SPECS[kind]
    h = matrix(kind, params)
    xh = np.column_stack([centered, np.ones(len(centered))])
    u = xh @ h.T
    w = u[:, 2]
    q = u[:, :2] / w[:, None]
    d = np.zeros((len(centered), 2, 3))
    d[:, 0, 0] = 1.0 / w
    d[:, 1, 1] = 1.0 / w
    d[:, 0, 2] = -q[:, 0] / w
    d[:, 1, 2] = -q[:, 1] / w
    exh = np.einsum("kab,nb->nka", spec.basis, xh)
    d_params = np.einsum("nca,nka->nck", d, exh)
    d_point = np.einsum("nca,ab->ncb", d, h[:, :2])
    return q, d_params, d_point


@dataclass(frozen=True)
class LinearPart:
    scale: float  # racine du déterminant
    rotation_deg: float
    anisotropy: float  # écart relatif des deux valeurs singulières


def linear_part(h: np.ndarray) -> LinearPart:
    """Échelle, rotation et anisotropie de `H` au centre de la vue (jacobien en 0)."""
    h = h / h[2, 2]
    jac = h[:2, :2] - np.outer(h[:2, 2], h[2, :2])
    s = np.linalg.svd(jac, compute_uv=False)
    det = float(np.linalg.det(jac))
    rotation = float(np.degrees(np.arctan2(jac[1, 0] - jac[0, 1], jac[0, 0] + jac[1, 1])))
    return LinearPart(
        scale=float(np.sqrt(abs(det))),
        rotation_deg=rotation,
        anisotropy=float((s[0] - s[1]) / s.mean()) if s.mean() > 0 else 0.0,
    )


# --- Emprise ---------------------------------------------------------------------------


def frame_outline(width: int, height: int, per_side: int = 24) -> np.ndarray:
    """Contour de l'image en pixels capturés, `(4 * per_side, 2)`, sens horaire."""
    t = np.linspace(0.0, 1.0, per_side, endpoint=False)
    w, h = width - 1.0, height - 1.0
    return np.concatenate(
        [
            np.column_stack([t * w, np.zeros_like(t)]),
            np.column_stack([np.full_like(t, w), t * h]),
            np.column_stack([w - t * w, np.full_like(t, h)]),
            np.column_stack([np.zeros_like(t), h - t * h]),
        ]
    )


def footprint(h: np.ndarray, width: int, height: int, b: float) -> np.ndarray:
    """Contour de la vue dans l'image maître : corrige la distorsion puis applique `H`."""
    cx, cy = radial.frame_center(width, height)
    rn = radial.normalisation_radius(width, height)
    outline = frame_outline(width, height)
    ideal, _ = radial.undistort_centered(outline - [cx, cy], rn, b)
    w = ideal @ h[2, :2] + h[2, 2]
    if np.any(w <= 0):
        raise ValueError("view footprint crosses the horizon of its transform (w <= 0)")
    return apply(h, ideal)


@dataclass(frozen=True)
class CoverageRect:
    x: float
    y: float
    width: float
    height: float


def coverage_mask(
    polygons: list[np.ndarray], *, cell_px: int, max_cells: int = 4_000_000
) -> tuple[tuple[float, float, float, float], np.ndarray, float]:
    """Emprise des contours et grille de cases couvertes : `((x0, y0, x1, y1), masque, côté)`.

    Le masque (uint8, 1 = couvert) a une case de marge vide tout autour ; la case `(r, c)` couvre
    `x0 + (c - 1) * côté` et `y0 + (r - 1) * côté`.
    """
    allpts = np.concatenate(polygons)
    x0, y0 = allpts.min(axis=0)
    x1, y1 = allpts.max(axis=0)
    cell = float(cell_px)
    while ((x1 - x0) / cell + 3) * ((y1 - y0) / cell + 3) > max_cells:
        cell *= 2.0
    nx, ny = int(np.ceil((x1 - x0) / cell)) + 2, int(np.ceil((y1 - y0) / cell)) + 2
    mask = np.zeros((ny, nx), np.uint8)
    for poly in polygons:
        pts = np.rint((poly - [x0, y0]) / cell + 1.0).astype(np.int32)
        cv2.fillPoly(mask, [pts], 1)
    return (float(x0), float(y0), float(x1), float(y1)), mask, cell


def coverage(
    polygons: list[np.ndarray], *, cell_px: int, max_cells: int = 4_000_000
) -> tuple[tuple[float, float, float, float], float, CoverageRect | None, int]:
    """Emprise des contours, part couverte, plus grand rectangle entièrement couvert.

    Renvoie `((x0, y0, x1, y1), part couverte de l'emprise, rectangle ou None, taille de case)`.
    Le rectangle est conservateur : un contour est tracé sur une grille de cases puis érodé
    d'une case, donc aucune case du rectangle n'est à moitié couverte.
    """
    box, mask, cell = coverage_mask(polygons, cell_px=cell_px, max_cells=max_cells)
    x0, y0, x1, y1 = box
    covered_share = float(mask.sum() * cell * cell / max((x1 - x0) * (y1 - y0), 1e-9))
    eroded = cv2.erode(
        mask, np.ones((3, 3), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0
    )
    rect = _largest_rectangle(eroded.astype(bool))
    best = None
    if rect is not None:
        r0, c0, hh, ww = rect
        best = CoverageRect(
            float(x0 + (c0 - 1) * cell), float(y0 + (r0 - 1) * cell), ww * cell, hh * cell
        )
    return box, min(covered_share, 1.0), best, int(cell)


def _largest_rectangle(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    """Plus grand rectangle de vrais d'un masque : `(ligne, colonne, hauteur, largeur)`."""
    n_cols = mask.shape[1]
    heights = np.zeros(n_cols, np.int64)
    best_area, best = 0, None
    for r in range(mask.shape[0]):
        heights = np.where(mask[r], heights + 1, 0)
        row = heights.tolist()
        stack: list[int] = []
        for c in range(n_cols + 1):
            h = row[c] if c < n_cols else 0
            while stack and row[stack[-1]] >= h:
                height = row[stack.pop()]
                left = stack[-1] + 1 if stack else 0
                area = height * (c - left)
                if area > best_area:
                    best_area, best = area, (r - height + 1, left, height, c - left)
            stack.append(c)
    return best


def captured_coordinates(
    h_inv: np.ndarray, width: int, height: int, b: float, x: np.ndarray, y: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Pixels maîtres `(x, y)` -> pixels capturés de la vue, en float64, terme à terme.

    `h_inv` est l'inverse de la matrice de la vue (idéal centré -> maître) ; le résultat de
    chaque point ne dépend que de ce point (pas de produit matriciel par lots), donc d'un
    découpage en blocs à l'autre il est identique au bit près.
    """
    d = h_inv[2, 0] * x + h_inv[2, 1] * y + h_inv[2, 2]
    ix = (h_inv[0, 0] * x + h_inv[0, 1] * y + h_inv[0, 2]) / d
    iy = (h_inv[1, 0] * x + h_inv[1, 1] * y + h_inv[1, 2]) / d
    rn = radial.normalisation_radius(width, height)
    cx, cy = radial.frame_center(width, height)
    factor = 1.0 - b + b * (ix * ix + iy * iy) / (rn * rn)
    return cx + ix * factor, cy + iy * factor
