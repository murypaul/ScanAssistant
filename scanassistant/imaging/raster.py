"""Décodage d'un fichier de prise raster (TIFF 8/16 bits, PNG, JPEG).

`RasterDecoder` implémente la même interface que `RawpyDecoder`
(`imaging.raw.RawDecoder`) pour une source qui n'est pas un RAW : scanner,
logiciel tiers déposant un TIFF, PNG ou JPEG. Aucun accès réseau, aucune
dépendance à Qt.

Sémantique de `develop`
-----------------------
Un fichier raster est déjà encodé (courbe de transfert appliquée), alors
qu'un RAW est linéaire. Le résultat est toujours un tableau RGB `uint16`
(H, W, 3), orientation EXIF appliquée (comme `rawpy.postprocess`), canal
alpha ignoré, niveaux de gris dupliqués sur trois canaux, valeurs 8 bits
multipliées par 257.

- `linear=False` : valeurs telles qu'encodées dans le fichier. Les
  primaires du profil ICC ne sont pas converties : un fichier AdobeRGB ou
  Display P3 reste dans son espace d'origine.
- `linear=True` : valeurs en lumière linéaire, obtenues en inversant la
  courbe de transfert du fichier : celle du profil ICC embarqué quand il
  porte une courbe (TRC) lisible, sinon sRGB. Les primaires restent celles
  du fichier.
- `user_wb` (`[R, G1, B, G2]`) : multiplicateurs appliqués en lumière
  linéaire (G2 ignoré), puis la courbe du fichier est ré-appliquée si
  `linear=False`.

Ce qui n'est pas pris en charge : TIFF multi-pages (première page
seulement), CMJN hors JPEG/TIFF 8 bits lus par Pillow, profils ICC à
courbes par canal très différentes (la courbe rouge sert pour les trois).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import tifffile
from PIL import Image

from scanassistant.imaging.raw import RawDevelopment, RawThumbnail, SourceProbe

TIFF_SUFFIXES = frozenset({".tif", ".tiff"})
PNG_SUFFIXES = frozenset({".png"})
JPEG_SUFFIXES = frozenset({".jpg", ".jpeg"})
RASTER_SUFFIXES = TIFF_SUFFIXES | PNG_SUFFIXES | JPEG_SUFFIXES

# Côté long visé pour l'aperçu : au moins cette valeur après réduction entière.
_PREVIEW_TARGET_LONG_EDGE_PX = 2048

_TAG_ORIENTATION = 274
_TAG_ICC_PROFILE = 34675
_EXIF_ORIENTATION_TAG = 0x0112

_GRID = np.linspace(0.0, 1.0, 65536)


def is_raster_path(path: Path) -> bool:
    """Vrai si l'extension du fichier est celle d'une prise raster."""
    return path.suffix.lower() in RASTER_SUFFIXES


@dataclass(frozen=True)
class _Source:
    """Fichier décodé : pixels RGB `uint16` (H, W, 3) avant orientation."""

    pixels: np.ndarray
    orientation: int
    icc: bytes | None


@dataclass(frozen=True)
class _Probe:
    """Dimensions et orientation, sans décoder les pixels."""

    width: int
    height: int
    orientation: int


class _Transfer:
    """Courbe de transfert d'un fichier : table de décodage (codage -> lumière
    linéaire) et son inverse, sur 65536 niveaux."""

    def __init__(self, decode: np.ndarray) -> None:
        self.decode = np.clip(np.rint(decode * 65535.0), 0, 65535).astype(np.uint16)
        # Inverse par interpolation sur une table non décroissante.
        mono = np.maximum.accumulate(decode)
        self.encode = np.clip(np.rint(np.interp(_GRID, mono, _GRID) * 65535.0), 0, 65535).astype(
            np.uint16
        )


def _srgb_decode(x: np.ndarray) -> np.ndarray:
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


_SRGB = _Transfer(_srgb_decode(_GRID))


def _icc_transfer(icc: bytes | None) -> _Transfer:
    """Courbe de transfert du profil ICC (tag `rTRC`) ; sRGB si absent ou illisible."""
    if not icc:
        return _SRGB
    try:
        decode = _icc_decode_curve(icc)
    except (struct.error, ValueError, IndexError, ZeroDivisionError):
        return _SRGB
    return _SRGB if decode is None else _Transfer(decode)


def _icc_decode_curve(icc: bytes) -> np.ndarray | None:
    count = struct.unpack_from(">I", icc, 128)[0]
    for index in range(count):
        signature, offset, _size = struct.unpack_from(">4sII", icc, 132 + 12 * index)
        if signature != b"rTRC":
            continue
        kind = icc[offset : offset + 4]
        if kind == b"curv":
            entries = struct.unpack_from(">I", icc, offset + 8)[0]
            if entries == 0:
                return _GRID.copy()
            if entries == 1:
                gamma = struct.unpack_from(">H", icc, offset + 12)[0] / 256.0
                return _GRID**gamma
            table = np.frombuffer(icc, dtype=">u2", count=entries, offset=offset + 12)
            return np.interp(_GRID, np.linspace(0.0, 1.0, entries), table / 65535.0)
        if kind == b"para":
            function = struct.unpack_from(">H", icc, offset + 8)[0]
            gamma = struct.unpack_from(">i", icc, offset + 12)[0] / 65536.0
            if function == 0:
                return _GRID**gamma
            if function == 3 and abs(gamma - 2.4) < 0.01:
                return None  # courbe sRGB
            if function in (1, 2, 3, 4):
                return _GRID**gamma
        return None
    return None


def _parse_orientation(value: object) -> int:
    return value if isinstance(value, int) and 1 <= value <= 8 else 1


def _orient(array: np.ndarray, orientation: int) -> np.ndarray:
    """Applique l'orientation EXIF (1 à 8) à un tableau (H, W[, C])."""
    if orientation == 2:
        return array[:, ::-1]
    if orientation == 3:
        return array[::-1, ::-1]
    if orientation == 4:
        return array[::-1]
    if orientation == 5:
        return array.swapaxes(0, 1)
    if orientation == 6:
        return np.rot90(array, -1)
    if orientation == 7:
        return array.swapaxes(0, 1)[::-1, ::-1]
    if orientation == 8:
        return np.rot90(array, 1)
    return array


def _to_uint16(array: np.ndarray) -> np.ndarray:
    if array.dtype == np.uint16:
        return array
    if array.dtype == np.uint8:
        return array.astype(np.uint16) * 257
    if array.dtype.kind == "f":
        return np.clip(np.rint(array * 65535.0), 0, 65535).astype(np.uint16)
    maximum = float(np.iinfo(array.dtype).max)
    return np.clip(np.rint(array.astype(np.float64) / maximum * 65535.0), 0, 65535).astype(
        np.uint16
    )


def _to_rgb(array: np.ndarray) -> np.ndarray:
    """(H, W), (H, W, 1), (H, W, 3) ou (H, W, 4) -> (H, W, 3)."""
    if array.ndim == 2:
        array = array[:, :, None]
    if array.shape[2] == 1:
        return np.repeat(array, 3, axis=2)
    return array[:, :, :3]


def _png_bit_depth(path: Path) -> int:
    with path.open("rb") as handle:
        header = handle.read(26)
    return header[24] if len(header) >= 25 else 8


def _probe(path: Path) -> _Probe:
    suffix = path.suffix.lower()
    if suffix in TIFF_SUFFIXES:
        try:
            with tifffile.TiffFile(path) as tif:
                page = tif.pages[0]
                orientation = _parse_orientation(
                    page.tags[_TAG_ORIENTATION].value if _TAG_ORIENTATION in page.tags else 1
                )
                return _Probe(page.imagewidth, page.imagelength, orientation)
        except Exception:  # noqa: BLE001 - repli sur Pillow (compressions rares)
            pass
    with Image.open(path) as image:
        orientation = _parse_orientation(image.getexif().get(_EXIF_ORIENTATION_TAG, 1))
        return _Probe(image.width, image.height, orientation)


def _read_tiff(path: Path) -> _Source:
    with tifffile.TiffFile(path) as tif:
        page = tif.pages[0]
        pixels = page.asarray()
        tags = page.tags
        orientation = _parse_orientation(
            tags[_TAG_ORIENTATION].value if _TAG_ORIENTATION in tags else 1
        )
        icc = tags[_TAG_ICC_PROFILE].value if _TAG_ICC_PROFILE in tags else None
        planar_separate = page.planarconfig == tifffile.PLANARCONFIG.SEPARATE
        inverted = page.photometric == tifffile.PHOTOMETRIC.MINISWHITE
        palette = page.photometric == tifffile.PHOTOMETRIC.PALETTE
    if palette:
        raise ValueError("palette TIFF")
    if planar_separate and pixels.ndim == 3:
        pixels = np.moveaxis(pixels, 0, -1)
    pixels = _to_uint16(pixels)
    if inverted:
        pixels = 65535 - pixels
    return _Source(
        pixels=_to_rgb(pixels),
        orientation=orientation,
        icc=bytes(icc) if isinstance(icc, (bytes, bytearray)) else None,
    )


def _read_pillow(path: Path, *, draft_edge: int = 0) -> _Source:
    with Image.open(path) as image:
        orientation = _parse_orientation(image.getexif().get(_EXIF_ORIENTATION_TAG, 1))
        icc = image.info.get("icc_profile")
        if draft_edge and image.format == "JPEG":
            image.draft(
                "RGB", (max(1, image.width // draft_edge), max(1, image.height // draft_edge))
            )
        if image.mode in ("I;16", "I;16L", "I;16B"):
            rgb = _to_rgb(_to_uint16(np.asarray(image).astype(np.uint16)))
        else:
            rgb = _to_uint16(np.asarray(image.convert("RGB")))
    return _Source(pixels=rgb, orientation=orientation, icc=bytes(icc) if icc else None)


def _read_png_16(path: Path) -> _Source:
    """PNG 16 bits : Pillow ne sait pas lire le RVB 16 bits, OpenCV oui."""
    data = np.fromfile(path, dtype=np.uint8)
    flags = cv2.IMREAD_UNCHANGED | cv2.IMREAD_IGNORE_ORIENTATION
    decoded = cv2.imdecode(data, flags)
    if decoded is None:
        raise ValueError("PNG not decodable")
    if decoded.ndim == 3:
        decoded = decoded[:, :, [2, 1, 0, *range(3, decoded.shape[2])]]
    with Image.open(path) as image:
        orientation = _parse_orientation(image.getexif().get(_EXIF_ORIENTATION_TAG, 1))
        icc = image.info.get("icc_profile")
    return _Source(
        pixels=_to_rgb(_to_uint16(decoded)),
        orientation=orientation,
        icc=bytes(icc) if icc else None,
    )


def _read_source(path: Path, *, draft_edge: int = 0) -> _Source:
    suffix = path.suffix.lower()
    if suffix in TIFF_SUFFIXES:
        try:
            return _read_tiff(path)
        except Exception:  # noqa: BLE001 - repli sur Pillow pour les cas rares (palette, CMJN)
            return _read_pillow(path)
    if suffix in PNG_SUFFIXES and _png_bit_depth(path) == 16:
        return _read_png_16(path)
    return _read_pillow(path, draft_edge=draft_edge)


def _apply_wb(
    pixels: np.ndarray, transfer: _Transfer, user_wb: list[float], *, linear: bool
) -> np.ndarray:
    """Multiplicateurs `[R, G1, B, G2]` appliqués en lumière linéaire."""
    linear_pixels = transfer.decode[pixels].astype(np.float32)
    gains = np.array([user_wb[0], user_wb[1], user_wb[2]], dtype=np.float32)
    scaled = np.clip(np.rint(linear_pixels * gains), 0, 65535).astype(np.uint16)
    return scaled if linear else transfer.encode[scaled]


def _finish(
    pixels: np.ndarray,
    icc: bytes | None,
    *,
    user_wb: list[float] | None,
    linear: bool,
) -> np.ndarray:
    if user_wb is None and not linear:
        return pixels
    transfer = _icc_transfer(icc)
    if user_wb is not None:
        return _apply_wb(pixels, transfer, user_wb, linear=linear)
    return transfer.decode[pixels]


def _preview_factor(width: int, height: int) -> int:
    return max(1, max(width, height) // _PREVIEW_TARGET_LONG_EDGE_PX)


class RasterDecoder:
    """Implémentation pour les fichiers TIFF, PNG et JPEG (voir l'en-tête du module)."""

    def probe(self, path: Path) -> SourceProbe:
        width, height = _oriented_size(_probe(path))
        return SourceProbe(width, height, None)

    def read_thumbnail(self, path: Path) -> RawThumbnail:
        """Pas de miniature intégrée exploitable : `format="none"` oriente
        l'appelant vers `read_full_preview`. Les dimensions de référence sont
        celles de l'image orientée."""
        probe = _probe(path)
        width, height = _oriented_size(probe)
        return RawThumbnail(format="none", reference_width=width, reference_height=height)

    def read_full_preview(self, path: Path, *, user_wb: list[float] | None = None) -> RawThumbnail:
        """Aperçu RVB 8 bits réduit d'un facteur entier (côté long d'au moins
        2048 px quand l'image le permet), orientation déjà appliquée
        (`flip` = 0), balance des blancs de session reflétée."""
        probe = _probe(path)
        factor = _preview_factor(probe.width, probe.height)
        source = _read_source(path, draft_edge=factor)
        pixels = source.pixels
        if factor > 1 and pixels.shape[1] > probe.width // factor + 1:
            pixels = cv2.resize(
                pixels,
                (max(1, probe.width // factor), max(1, probe.height // factor)),
                interpolation=cv2.INTER_AREA,
            )
        pixels = _finish(pixels, source.icc, user_wb=user_wb, linear=False)
        pixels = np.ascontiguousarray(_orient(pixels, source.orientation))
        rgb8 = ((pixels.astype(np.uint32) + 128) // 257).astype(np.uint8)
        height, width = rgb8.shape[:2]
        reference_width, reference_height = _oriented_size(probe)
        return RawThumbnail(
            format="bitmap",
            data=rgb8.tobytes(),
            width=width,
            height=height,
            flip=0,
            reference_width=reference_width,
            reference_height=reference_height,
        )

    def develop(
        self,
        path: Path,
        *,
        user_wb: list[float] | None = None,
        linear: bool = False,
        gamma: tuple[float, float] | None = None,
        fixed_scale: bool = False,
    ) -> RawDevelopment:
        # `gamma` and `fixed_scale` are ignored: the file already carries its own
        # tone curve and its own scale.
        source = _read_source(path)
        pixels = _finish(source.pixels, source.icc, user_wb=user_wb, linear=linear)
        return RawDevelopment(pixels=np.ascontiguousarray(_orient(pixels, source.orientation)))


def _oriented_size(probe: _Probe) -> tuple[int, int]:
    if probe.orientation in (5, 6, 7, 8):
        return probe.height, probe.width
    return probe.width, probe.height


__all__ = ["RASTER_SUFFIXES", "RasterDecoder", "is_raster_path"]
