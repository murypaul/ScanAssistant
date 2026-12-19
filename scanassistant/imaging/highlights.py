"""Mesure des hautes lumières brûlées sur la mosaïque du capteur.

L'aperçu 8 bits développé ne dit rien de la saturation du capteur : avec la
balance des blancs du boîtier, le canal rouge atteint 255 vers la moitié de la
plage RAW. La part des photosites saturés se mesure donc sur la mosaïque brute,
sous-échantillonnée par blocs de 2 x 2 photosites tous les 8 (un photosite sur
quatre par axe, les quatre phases de la mosaïque toujours représentées). Ce
module n'importe ni PySide6 ni `rawpy` : il lit un objet qui porte les attributs
de `rawpy.RawPy`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

# A photosite counts as clipped from this share of the range between its
# channel's black level and the sensor's clipping level.
CLIP_RANGE_SHARE = 0.99

# Sampling period (photosites) and block side: 2 x 2 out of every 8 x 8.
_PERIOD = 8
_BLOCK = 2


@dataclass(frozen=True)
class HighlightStats:
    """Share of clipped photosites per color channel, each in [0;1].

    `green` pools both green photosites of the mosaic.
    """

    red: float
    green: float
    blue: float

    def over(self, threshold_pct: float) -> dict[str, float]:
        """Channels (`R`, `G`, `B`) whose clipped share exceeds `threshold_pct`
        (percent), with that share in percent."""
        shares = {"R": self.red, "G": self.green, "B": self.blue}
        return {name: share * 100 for name, share in shares.items() if share * 100 > threshold_pct}


def measure_highlights(raw: Any) -> HighlightStats:
    """Mesure sur un objet de type `rawpy.RawPy` (mosaïque `raw_image_visible`)."""
    image = np.asarray(raw.raw_image_visible)
    colors = np.asarray(raw.raw_colors_visible)
    sample = _sample(image)
    sample_colors = _sample(colors)

    white = float(raw.white_level)
    camera_white = getattr(raw, "camera_white_level_per_channel", None)
    black_levels = list(raw.black_level_per_channel)
    desc = raw.color_desc.decode("ascii") if isinstance(raw.color_desc, bytes) else raw.color_desc

    # One clipping level per mosaic color index; the camera's own maximum, when
    # reported and lower than the nominal white level, is the one that matters.
    levels = np.zeros(len(desc), dtype=np.float64)
    for index in range(len(desc)):
        black = float(black_levels[index] if index < len(black_levels) else black_levels[0])
        top = white
        if camera_white is not None and index < len(camera_white) and camera_white[index] > 0:
            top = min(top, float(camera_white[index]))
        levels[index] = black + CLIP_RANGE_SHARE * max(top - black, 1.0)

    clipped = sample >= levels[np.clip(sample_colors, 0, len(desc) - 1)]
    shares: dict[str, float] = {}
    for letter in ("R", "G", "B"):
        indices = [i for i, c in enumerate(desc) if c.upper() == letter]
        mask = np.isin(sample_colors, indices)
        total = int(mask.sum())
        shares[letter] = float(clipped[mask].sum()) / total if total else 0.0
    return HighlightStats(red=shares["R"], green=shares["G"], blue=shares["B"])


def _sample(array: np.ndarray) -> np.ndarray:
    """Blocs de 2 x 2 photosites tous les 8, aplatis en un tableau 1D."""
    height = array.shape[0] // _PERIOD * _PERIOD
    width = array.shape[1] // _PERIOD * _PERIOD
    if height == 0 or width == 0:
        return array.reshape(-1)
    blocks = array[:height, :width].reshape(height // _PERIOD, _PERIOD, width // _PERIOD, _PERIOD)
    return blocks[:, :_BLOCK, :, :_BLOCK].reshape(-1)
