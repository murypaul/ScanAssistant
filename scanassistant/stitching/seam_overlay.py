"""Calque des coutures : contours entre les régions de la carte des jointures.

La carte des jointures (TIFF tuilé non pyramidal, un indice de vue par pixel) est lue en niveaux
virtuels de même géométrie que l'image maître. Les niveaux 0 à 2 se tirent de la carte pleine
résolution ; au-delà, un seul passage sur la carte construit une version au huitième, dont les
niveaux suivants sont extraits. Les tuiles rendues sont RGBA : le contour est opaque, le reste
transparent. Implémente le protocole `TileSource` de la visionneuse.
"""

from __future__ import annotations

import threading

import numpy as np

from scanassistant.imaging.tiled_tiff import LevelInfo, TiledTiffReader, level_sizes

DIRECT_LEVELS = 3  # niveaux lus directement dans la carte pleine résolution
_COARSE_STRIDE = 1 << DIRECT_LEVELS


class SeamOverlaySource:
    channels = 4

    def __init__(
        self, joints: TiledTiffReader, *, color: tuple[int, int, int, int] = (236, 231, 223, 210)
    ) -> None:
        self._reader = joints
        self._color = np.array(color, np.uint8)
        base = joints.levels[0]
        self.tile_size = joints.tile_size
        th, tw = self.tile_size
        sizes = level_sizes(base.width, base.height, max(th, tw))
        self.levels = [
            LevelInfo(k, w, h, -(-w // tw), -(-h // th)) for k, (w, h) in enumerate(sizes)
        ]
        self._coarse: np.ndarray | None = None
        self._lock = threading.Lock()

    def _coarse_map(self) -> np.ndarray:
        """Carte au huitième (échantillonnage au plus proche), construite au premier besoin."""
        with self._lock:
            if self._coarse is None:
                base = self._reader.levels[0]
                s = _COARSE_STRIDE
                out = np.zeros((-(-base.height // s), -(-base.width // s)), np.uint16)
                th, tw = self.tile_size
                for ty in range(self._reader.levels[0].tiles_y):
                    for tx in range(self._reader.levels[0].tiles_x):
                        tile = self._reader.read_tile(0, tx, ty)[..., 0]
                        y0, x0 = ty * th, tx * tw
                        iy, ix = (-y0) % s, (-x0) % s
                        sub = tile[iy::s, ix::s]
                        oy, ox = (y0 + iy) // s, (x0 + ix) // s
                        out[oy : oy + sub.shape[0], ox : ox + sub.shape[1]] = sub
                self._coarse = out
            return self._coarse

    def _labels(self, level: int, tx: int, ty: int) -> np.ndarray:
        """Indices de la tuile plus une ligne et une colonne de voisins (pour les contours)."""
        th, tw = self.tile_size
        lk = self.levels[level]
        if level < DIRECT_LEVELS:
            s = 1 << level
            region = self._reader.read_region(
                0, tx * tw * s, ty * th * s, (tw + 1) * s, (th + 1) * s
            )[..., 0]
            sub = region[::s, ::s]
        else:
            coarse = self._coarse_map()
            s = 1 << (level - DIRECT_LEVELS)
            sub = coarse[::s, ::s][ty * th : (ty + 1) * th + 1, tx * tw : (tx + 1) * tw + 1]
        h, w = min(th, lk.height - ty * th), min(tw, lk.width - tx * tw)
        valid_h, valid_w = min(h + 1, lk.height - ty * th), min(w + 1, lk.width - tx * tw)
        # Au bord de l'image, le voisin absent répète le dernier pixel : pas de contour de bord.
        return np.pad(
            sub[:valid_h, :valid_w], ((0, h + 1 - valid_h), (0, w + 1 - valid_w)), mode="edge"
        )

    def read_tile(self, level: int, tx: int, ty: int) -> np.ndarray:
        labels = self._labels(level, tx, ty)
        h, w = labels.shape[0] - 1, labels.shape[1] - 1
        core = labels[:h, :w]
        edge = (core != labels[:h, 1 : w + 1]) | (core != labels[1 : h + 1, :w])
        tile = np.zeros((h, w, 4), np.uint8)
        tile[edge] = self._color
        return tile
