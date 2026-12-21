"""Distorsion radiale à un terme (convention PanoTools `b`), sur coordonnées centrées.

Modèle : `capturé = idéal * (1 - b + b * r_idéal²)`, `r` en unités du rayon de
normalisation `radius_norm` (la demi-petite dimension de l'image). Le rayon
`r = 1` est donc invariant : `b` n'agit pas sur l'échelle de l'image, seulement
sur sa courbure. La correction (capturé -> idéal) s'obtient par Newton.
"""

from __future__ import annotations

import numpy as np

NEWTON_ITERATIONS = 8


def normalisation_radius(width: int, height: int) -> float:
    """Rayon de normalisation : la demi-petite dimension."""
    return min(width, height) / 2.0


def frame_center(width: int, height: int) -> tuple[float, float]:
    """Centre optique supposé, en coordonnées de pixel (le centre du pixel central)."""
    return width / 2.0 - 0.5, height / 2.0 - 0.5


def undistort_centered(
    centered: np.ndarray, radius_norm: float, b: float
) -> tuple[np.ndarray, np.ndarray]:
    """Points capturés, centrés (pixels, `(N, 2)`) -> points idéaux centrés et leur rayon normé."""
    d = centered / radius_norm
    rs = np.hypot(d[:, 0], d[:, 1])
    if b == 0.0:
        return centered.copy(), rs
    ru = rs.copy()
    for _ in range(NEWTON_ITERATIONS):
        ru = ru - (ru * (1.0 - b + b * ru * ru) - rs) / (1.0 - b + 3.0 * b * ru * ru)
    ratio = np.divide(ru, rs, out=np.ones_like(rs), where=rs > 0)
    return d * ratio[:, None] * radius_norm, ru


def distort_centered(centered: np.ndarray, radius_norm: float, b: float) -> np.ndarray:
    """Points idéaux centrés -> points capturés centrés."""
    d = centered / radius_norm
    factor = 1.0 - b + b * np.einsum("ni,ni->n", d, d)
    return d * factor[:, None] * radius_norm


def undistortion_derivative(ideal: np.ndarray, ru: np.ndarray, b: float) -> np.ndarray:
    """`d(point idéal) / db` pour un point capturé fixe, `(N, 2)` (dérivation implicite)."""
    scale = (1.0 - ru * ru) / (1.0 - b + 3.0 * b * ru * ru)
    return ideal * scale[:, None]
