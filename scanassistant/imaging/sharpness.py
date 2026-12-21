"""Énergie de bande locale : netteté mesurée sur place, sans modèle.

Pour une image de luminance linéaire : différence de gaussiennes (0,8 et 1,6 px, la bande où vit le
grain et le détail fin), élevée au carré, lissée sur une grande échelle puis normalisée par le
carré du niveau moyen local ; le résultat est en log10. Deux images du même sujet se comparent
point à point : la plus nette a l'énergie la plus haute. Ce n'est ni un rapport au bruit (le flou
abaisse le bruit plus vite que le grain, donc un rapport monte quand l'image se floute), ni un
plan ajusté.

Le lissage se fait sur une grille réduite d'un facteur `reduction` (aire exacte) avec un noyau
gaussien explicite tronqué à 3 sigma : la valeur d'un point ne dépend que des pixels à moins de
`support_px` de lui, quel que soit le découpage de l'image en blocs. Les blocs alignés sur
`reduction` donnent donc exactement les mêmes valeurs.

Générique : numpy et OpenCV seulement.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

DOG_SIGMAS = (0.8, 1.6)
SMOOTH_PX = 48.0
REDUCTION = 4
FLOOR_LOG = -9.0
"""Valeur de `log10` en un point sans pixel valide."""


@dataclass(frozen=True)
class BandEnergy:
    """Cartes à la résolution réduite d'un facteur `reduction`."""

    log_energy: np.ndarray  # log10 de l'énergie normalisée ; `FLOOR_LOG` hors zone valide
    valid_share: np.ndarray  # part de pixels valides de chaque case
    mean_level: np.ndarray  # niveau moyen de chaque case (valide seulement), non lissé


def support_px(smooth_px: float = SMOOTH_PX, reduction: int = REDUCTION) -> int:
    """Rayon (pleine résolution) dont dépend la valeur d'un point : marge de bloc minimale."""
    sigma = smooth_px / reduction
    return int(np.ceil(3.0 * sigma)) * reduction + 8 + reduction


def _gaussian_kernel(sigma: float) -> np.ndarray:
    radius = max(int(np.ceil(3.0 * sigma)), 1)
    x = np.arange(-radius, radius + 1, dtype=np.float64)
    k = np.exp(-0.5 * (x / sigma) ** 2)
    return (k / k.sum()).astype(np.float32)


def smooth(image: np.ndarray, sigma_px: float) -> np.ndarray:
    """Lissage gaussien séparable à noyau explicite (tronqué à 3 sigma), bords à zéro."""
    k = _gaussian_kernel(sigma_px)
    return cv2.sepFilter2D(
        np.ascontiguousarray(image, dtype=np.float32), -1, k, k, borderType=cv2.BORDER_CONSTANT
    )


def _masked_blur(g: np.ndarray, ok: np.ndarray, sigma: float) -> np.ndarray:
    num = cv2.GaussianBlur(g, (0, 0), sigma)
    den = cv2.GaussianBlur(ok, (0, 0), sigma)
    return num / np.maximum(den, 1e-3)


def band_energy(
    gray: np.ndarray,
    valid: np.ndarray,
    *,
    sigmas: tuple[float, float] = DOG_SIGMAS,
    smooth_px: float = SMOOTH_PX,
    reduction: int = REDUCTION,
) -> BandEnergy:
    """Énergie de bande de `gray` (float32, 2D) sur les pixels `valid`.

    Les deux dimensions doivent être des multiples de `reduction`. Les pixels non valides sont
    exclus du lissage (moyennes pondérées par la part valide) : une marge vide n'abaisse pas
    l'énergie voisine.
    """
    h, w = gray.shape
    if h % reduction or w % reduction:
        raise ValueError("gray dimensions must be multiples of the reduction")
    ok = valid.astype(np.float32)
    g = np.ascontiguousarray(gray, dtype=np.float32) * ok
    # Filtres normalisés par la part valide : aucun saut artificiel au bord de la zone valide, et
    # le résultat d'un pixel valide ne dépend pas de ce qui l'entoure hors de la zone valide.
    dog = _masked_blur(g, ok, sigmas[0]) - _masked_blur(g, ok, sigmas[1])
    size = (w // reduction, h // reduction)
    e_q = cv2.resize(dog * dog * ok, size, interpolation=cv2.INTER_AREA)
    g_q = cv2.resize(g * ok, size, interpolation=cv2.INTER_AREA)
    v_q = cv2.resize(ok, size, interpolation=cv2.INTER_AREA)
    sigma_q = smooth_px / reduction
    e_s, g_s, v_s = smooth(e_q, sigma_q), smooth(g_q, sigma_q), smooth(v_q, sigma_q)
    den = np.maximum(v_s, 1e-3)
    mean = np.maximum(g_s / den, 1e-3)
    log_e = np.log10(np.maximum(e_s / den / mean**2, 1e-9))
    log_e = np.where(v_q > 0, log_e, FLOOR_LOG).astype(np.float32)
    level = np.where(v_q > 0, g_q / np.maximum(v_q, 1e-6), 0.0).astype(np.float32)
    return BandEnergy(log_e, v_q, level)


def band_energy_log(gray: np.ndarray, valid: np.ndarray | None = None) -> float:
    """Énergie de bande moyenne d'une zone entière (un nombre, log10) : mesure de contrôle.

    `gray` : luminance linéaire, 2D. Moyenne des cases valides de `band_energy`, après recadrage
    aux multiples de la réduction.
    """
    h = gray.shape[0] // REDUCTION * REDUCTION
    w = gray.shape[1] // REDUCTION * REDUCTION
    g = gray[:h, :w]
    ok = np.ones(g.shape, bool) if valid is None else valid[:h, :w]
    be = band_energy(g, ok)
    m = be.valid_share > 0.5
    return float(be.log_energy[m].mean()) if m.any() else FLOOR_LOG
