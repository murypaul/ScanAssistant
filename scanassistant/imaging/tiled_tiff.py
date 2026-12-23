"""BigTIFF tuilé avec pyramide en SubIFD : écriture par bandes, lecture par tuiles.

Module générique : seulement numpy, OpenCV et tifffile, aucune dépendance au reste de
ScanAssistant, pour servir aussi bien le rendu de l'assemblage que sa visionneuse ou un outil
séparé.

Écriture : `write_pyramid_tiff` consomme des bandes de lignes consécutives (`(h, largeur, canaux)`),
les découpe en tuiles écrites en flux, et construit la pyramide sans jamais tenir l'image entière en
mémoire : le niveau 1 (réduction 2 x 2 par `INTER_AREA`) est rempli bande par bande dans un fichier
temporaire mappé, les niveaux suivants en sont tirés ensuite. Un canal alpha non associé est réduit
sur des couleurs prémultipliées.

Lecture : `TiledTiffReader` expose les niveaux (`levels`), une tuile (`read_tile`) ou une région
(`read_region`) d'un niveau, sans décoder le reste. Les lectures sont protégées par un verrou : un
lecteur sert plusieurs fils.

Contrat de la pyramide : niveau 0 = page principale ; niveau k = SubIFD k, de taille
`ceil(taille / 2**k)` ; on s'arrête quand le côté long ne dépasse plus la tuile.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import tifffile

from scanassistant.i18n import msg


def level_sizes(
    width: int, height: int, tile: int, *, pyramid: bool = True
) -> list[tuple[int, int]]:
    """Tailles `(largeur, hauteur)` des niveaux : 0, puis moitiés (arrondies au-dessus)."""
    sizes = [(width, height)]
    while pyramid and max(sizes[-1]) > tile:
        w, h = sizes[-1]
        sizes.append(((w + 1) // 2, (h + 1) // 2))
    return sizes


def reduce_half(image: np.ndarray, alpha_channel: int | None = None) -> np.ndarray:
    """Réduction 2 x 2 (moyenne de surface) d'un tableau `(h, w, c)` entier ; dernier rang ou
    colonne impair est doublé. `alpha_channel` : canal alpha non associé (prémultiplié)."""
    if image.shape[0] % 2:
        image = np.vstack([image, image[-1:]])
    if image.shape[1] % 2:
        image = np.hstack([image, image[:, -1:]])
    maxval = float(np.iinfo(image.dtype).max)
    f = image.astype(np.float32)
    if alpha_channel is not None:
        al = f[..., alpha_channel : alpha_channel + 1] / maxval
        color = [c for c in range(f.shape[2]) if c != alpha_channel]
        pm = f.copy()
        pm[..., color] = f[..., color] * al
        small = cv2.resize(pm, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
        a_small = small[..., alpha_channel : alpha_channel + 1] / maxval
        out = small.copy()
        out[..., color] = np.where(a_small > 0, small[..., color] / np.maximum(a_small, 1e-6), 0.0)
    else:
        out = cv2.resize(f, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    if out.ndim == 2:
        out = out[..., None]
    return np.clip(np.rint(out), 0, maxval).astype(image.dtype)


def _tiles(
    image_rows: Callable[[int, int], np.ndarray],
    width: int,
    height: int,
    tile: int,
    squeeze: bool = False,
) -> Iterator[np.ndarray]:
    """Tuiles de `tile x tile` en ordre ligne par ligne ; les bords sont complétés de zéros."""
    for ty in range(0, height, tile):
        strip = image_rows(ty, min(ty + tile, height))
        for tx in range(0, width, tile):
            t = strip[:, tx : tx + tile]
            pad_h, pad_w = tile - t.shape[0], tile - t.shape[1]
            if pad_h or pad_w:
                t = np.pad(t, ((0, pad_h), (0, pad_w), (0, 0)))
            yield t[..., 0] if squeeze else t


@dataclass(frozen=True)
class PyramidInfo:
    levels: tuple[tuple[int, int], ...]
    bytes_written: int


def write_pyramid_tiff(
    path: Path,
    shape: tuple[int, int, int],
    bands: Iterable[np.ndarray],
    *,
    tile: int = 512,
    dtype: type = np.uint16,
    compression: str | None = "zlib",
    predictor: bool = True,
    pyramid: bool = True,
    alpha_channel: int | None = None,
    photometric: str = "rgb",
    icc: bytes | None = None,
    resolution_px_per_mm: float | None = None,
    description: str | None = None,
    scratch: Path | None = None,
    workers: int | None = None,
) -> PyramidInfo:
    """Écrit `path` de façon atomique (fichier temporaire voisin puis renommage).

    `shape` = `(hauteur, largeur, canaux)`. `bands` : tableaux consécutifs `(h, largeur, canaux)`
    couvrant exactement `hauteur` lignes ; leur hauteur doit être paire (sauf la dernière) pour
    que le niveau 1 s'en déduise bande par bande. `scratch` : dossier des niveaux temporaires
    (supprimés ensuite). Une exception de `bands` (annulation comprise) est relevée après
    suppression du fichier temporaire.
    """
    path = Path(path)
    height, width, channels = shape
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    sizes = level_sizes(width, height, tile, pyramid=pyramid)
    n_sub = len(sizes) - 1
    scratch_dir = Path(tempfile.mkdtemp(prefix="pyramid-", dir=scratch))
    mm_files: list[Path] = []
    mm1: np.ndarray | None = None
    if n_sub >= 1:
        w1, h1 = sizes[1]
        f1 = scratch_dir / "level1.dat"
        mm_files.append(f1)
        mm1 = np.memmap(f1, dtype=dtype, mode="w+", shape=(h1, w1, channels))
    row = {"next": 0}
    kw: dict = {
        "dtype": dtype,
        "tile": (tile, tile),
        "photometric": photometric,
        "compression": compression,
        "metadata": None,
        "maxworkers": workers,
    }
    if compression and predictor:
        kw["predictor"] = True
    extra = (2,) if alpha_channel is not None else None
    if extra is not None:
        kw["extrasamples"] = extra

    def band_tiles() -> Iterator[np.ndarray]:
        for band in bands:
            h0 = row["next"]
            if band.ndim == 2:
                band = band[..., None]
            if band.shape[1] != width or band.shape[2] != channels:
                raise ValueError(f"band shape {band.shape} does not fit the image {shape}")
            if h0 + band.shape[0] > height:
                raise ValueError("bands exceed the image height")
            if band.shape[0] % 2 and h0 + band.shape[0] != height:
                raise ValueError("a band of odd height must be the last one")
            if h0 % tile:
                raise ValueError("band heights must be multiples of the tile size")
            if mm1 is not None:
                small = reduce_half(band, alpha_channel)
                mm1[h0 // 2 : h0 // 2 + small.shape[0], :, :] = small[:, : sizes[1][0]]
            row["next"] = h0 + band.shape[0]
            yield from _band_tiles(band, tile, channels == 1)
        if row["next"] != height:
            raise ValueError(f"bands cover {row['next']} rows of {height}")

    try:
        with tifffile.TiffWriter(tmp, bigtiff=True) as tw:
            opts = dict(kw)
            if icc:
                opts["iccprofile"] = icc
            if resolution_px_per_mm:
                dpi = resolution_px_per_mm * 25.4
                opts["resolution"] = (dpi, dpi)
                opts["resolutionunit"] = "inch"
            if description is not None:
                opts["description"] = description
            tw.write(
                band_tiles(),
                shape=(height, width) if channels == 1 else (height, width, channels),
                subifds=n_sub if n_sub else None,
                **opts,
            )
            if row["next"] != height:
                raise ValueError(f"bands cover {row['next']} rows of {height}")
            prev = mm1
            for level in range(1, n_sub + 1):
                lw, lh = sizes[level]
                assert prev is not None
                src = prev
                nxt: np.ndarray | None = None
                if level < n_sub:
                    nw, nh = sizes[level + 1]
                    fn = scratch_dir / f"level{level + 1}.dat"
                    mm_files.append(fn)
                    nxt = np.memmap(fn, dtype=dtype, mode="w+", shape=(nh, nw, channels))
                    for y in range(0, lh, 1024):
                        chunk = np.asarray(src[y : y + 1024])
                        small = reduce_half(chunk, alpha_channel)
                        nxt[y // 2 : y // 2 + small.shape[0]] = small[:, :nw]
                tw.write(
                    _tiles(lambda a, b, s=src: np.asarray(s[a:b]), lw, lh, tile, channels == 1),
                    shape=(lh, lw) if channels == 1 else (lh, lw, channels),
                    subfiletype=1,
                    **kw,
                )
                if nxt is not None:
                    nxt.flush()
                prev = nxt
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        mm1 = None
        for f in mm_files:
            f.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            scratch_dir.rmdir()
    return PyramidInfo(tuple(sizes), path.stat().st_size)


def _band_tiles(band: np.ndarray, tile: int, squeeze: bool = False) -> Iterator[np.ndarray]:
    h, w = band.shape[:2]
    for ty in range(0, h, tile):
        strip = band[ty : ty + tile]
        for tx in range(0, w, tile):
            t = strip[:, tx : tx + tile]
            pad_h, pad_w = tile - t.shape[0], tile - t.shape[1]
            if pad_h or pad_w:
                t = np.pad(t, ((0, pad_h), (0, pad_w), (0, 0)))
            yield np.ascontiguousarray(t[..., 0] if squeeze else t)


# --- Lecture -------------------------------------------------------------------------------


@dataclass(frozen=True)
class LevelInfo:
    level: int
    width: int
    height: int
    tiles_x: int
    tiles_y: int


class TiledTiffReader:
    """Lecteur de tuiles d'un TIFF tuilé, avec pyramide en SubIFD si elle existe.

    ```
    with TiledTiffReader(path) as tif:
        tif.levels            # [LevelInfo, ...] du plus grand au plus petit
        tile = tif.read_tile(2, tx, ty)          # (h, w, canaux), bords rognés
        crop = tif.read_region(0, x, y, w, h)    # tableau (h, w, canaux)
        k = tif.level_for_scale(0.1)             # niveau adapté à un affichage à 10 %
    ```
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._tf = tifffile.TiffFile(str(self.path))
        self._lock = threading.Lock()
        first = self._tf.pages.first
        pages = [first, *list(first.pages or [])] if getattr(first, "pages", None) else [first]
        self._pages = pages
        if not all(p.is_tiled for p in pages):
            self._tf.close()
            raise ValueError(msg("msg.stitch.not_tiled"))
        self.tile_size = (first.tilelength, first.tilewidth)
        self.channels = first.samplesperpixel
        self.dtype = first.dtype
        self.levels: list[LevelInfo] = []
        for k, p in enumerate(pages):
            th, tw_ = p.tilelength, p.tilewidth
            self.levels.append(
                LevelInfo(
                    k, p.imagewidth, p.imagelength, -(-p.imagewidth // tw_), -(-p.imagelength // th)
                )
            )
        self.description = first.description or ""
        tag = first.tags.get("InterColorProfile")
        self.icc: bytes | None = bytes(tag.value) if tag is not None else None
        res = first.tags.get("XResolution")
        unit = first.tags.get("ResolutionUnit")
        self.px_per_mm: float | None = None
        if res is not None:
            num, den = res.value
            ppu = num / den if den else 0.0
            code = 2 if unit is None else int(unit.value)
            if ppu > 0 and code in (2, 3):
                self.px_per_mm = ppu / 25.4 if code == 2 else ppu / 10.0

    def close(self) -> None:
        self._tf.close()

    def __enter__(self) -> TiledTiffReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def level_for_scale(self, scale: float) -> int:
        """Niveau le plus grand dont la réduction ne dépasse pas `scale` (`2**k <= 1/scale`)."""
        k = 0
        while k + 1 < len(self.levels) and 2 ** (k + 1) <= 1.0 / max(scale, 1e-9):
            k += 1
        return k

    def read_tile(self, level: int, tx: int, ty: int) -> np.ndarray:
        info = self.levels[level]
        if not (0 <= tx < info.tiles_x and 0 <= ty < info.tiles_y):
            raise IndexError(f"tile ({tx}, {ty}) outside level {level}")
        page = self._pages[level]
        index = ty * info.tiles_x + tx
        with self._lock:
            fh = self._tf.filehandle
            fh.seek(page.dataoffsets[index])
            data = fh.read(page.databytecounts[index])
        decoded, _, _ = page.decode(data, index)
        arr = np.asarray(decoded).reshape(page.tilelength, page.tilewidth, -1)
        th, tw_ = self.tile_size
        h = min(th, info.height - ty * th)
        w = min(tw_, info.width - tx * tw_)
        return arr[:h, :w]

    def read_region(self, level: int, x: int, y: int, width: int, height: int) -> np.ndarray:
        """Région `(height, width, canaux)` ; la partie hors de l'image est à zéro."""
        info = self.levels[level]
        out = np.zeros((height, width, self.channels), self.dtype)
        th, tw_ = self.tile_size
        x0, y0 = max(x, 0), max(y, 0)
        x1, y1 = min(x + width, info.width), min(y + height, info.height)
        if x1 <= x0 or y1 <= y0:
            return out
        for ty in range(y0 // th, (y1 - 1) // th + 1):
            for tx in range(x0 // tw_, (x1 - 1) // tw_ + 1):
                t = self.read_tile(level, tx, ty)
                ax0, ay0 = max(tx * tw_, x0), max(ty * th, y0)
                ax1, ay1 = min(tx * tw_ + t.shape[1], x1), min(ty * th + t.shape[0], y1)
                out[ay0 - y : ay1 - y, ax0 - x : ax1 - x] = t[
                    ay0 - ty * th : ay1 - ty * th, ax0 - tx * tw_ : ax1 - tx * tw_
                ]
        return out
