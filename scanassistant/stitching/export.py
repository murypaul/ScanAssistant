"""Enregistrement de l'image maître cadrée : recadrage, quarts de tour et redressement fin.

Entrée : le BigTIFF maître du rendu (lecture par tuiles). Sortie : un BigTIFF pyramidal 16 bits
avec profil ICC, écrit par bandes (mémoire bornée), de façon atomique, annulable.

Un seul rééchantillonnage : la rotation fine, le recadrage et le quart de tour forment une seule
transformation affine appliquée par `cv2.warpAffine` (Lanczos 4) bloc par bloc. Sans rotation
fine, aucun rééchantillonnage : le recadrage est une extraction de pixels et le quart de tour une
permutation exacte (`np.rot90`), au bit près. Avec alpha (`keep_alpha`), le rééchantillonnage se
fait sur des couleurs prémultipliées.

Convention de `frame` : pixels de l'image maître, x et y = coin haut gauche du cadre non
incliné, `angle_deg` = inclinaison du cadre (sens horaire à l'écran), comme `FrameGeometry` ; la
sortie est le cadre redressé, puis tourné de `quarter_turns` quarts de tour horaires. Les pixels
hors de l'image maître sont transparents (ou noirs sans alpha).
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from scanassistant.core.longtask import Cancelled, CancelToken
from scanassistant.imaging.geometry import FrameGeometry
from scanassistant.imaging.jpeg_io import icc_bytes
from scanassistant.imaging.tiled_tiff import TiledTiffReader, write_pyramid_tiff
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.utils.memory import GIB, MemoryBudget, current_budget

log = get_logger(__name__)

EXPORT_SUFFIX = "_framed"
LANCZOS_MARGIN_PX = 6
_EXACT_ANGLE_DEG = 1e-9


@dataclass(frozen=True)
class ExportResult:
    out_path: str
    width: int
    height: int
    megapixels: float
    file_bytes: int
    levels: tuple[tuple[int, int], ...]
    seconds: float
    resampled: bool  # faux : recadrage et quarts de tour seulement, pixels recopiés


def default_output_path(master: Path) -> Path:
    """`<maître>_framed.tif` à côté de l'image maître."""
    master = Path(master)
    return master.with_name(master.stem + EXPORT_SUFFIX + ".tif")


def free_output_path(path: Path) -> Path:
    """`path` s'il est libre, sinon le premier `<nom>_2`, `<nom>_3`... libre."""
    path = Path(path)
    if not path.exists():
        return path
    n = 2
    while True:
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def output_size(frame: FrameGeometry, quarter_turns: int = 0) -> tuple[int, int]:
    """Taille `(largeur, hauteur)` de l'image enregistrée."""
    ow, oh = max(1, round(frame.width)), max(1, round(frame.height))
    return (oh, ow) if quarter_turns % 2 else (ow, oh)


def framing_matrix(frame: FrameGeometry, quarter_turns: int = 0) -> np.ndarray:
    """Matrice affine 2 x 3 de l'image maître vers l'image enregistrée (centres de pixels).

    C'est la seule transformation appliquée aux pixels : redressement de `angle_deg`
    (convention de `cv2.getRotationMatrix2D`), recadrage au centre du cadre, quart de tour.
    """
    ow, oh = max(1, round(frame.width)), max(1, round(frame.height))
    cx = frame.x + frame.width / 2.0 - 0.5
    cy = frame.y + frame.height / 2.0 - 0.5
    rad = math.radians(frame.angle_deg)
    cos, sin = math.cos(rad), math.sin(rad)
    rot = np.array([[cos, sin], [-sin, cos]], np.float64)
    shift = np.array([(ow - 1) / 2.0, (oh - 1) / 2.0]) - rot @ np.array([cx, cy])
    pre = np.vstack([np.hstack([rot, shift[:, None]]), [0.0, 0.0, 1.0]])
    q = quarter_turns % 4
    quarter = {
        0: np.array([[1.0, 0, 0], [0, 1, 0], [0, 0, 1]]),
        1: np.array([[0.0, -1, oh - 1], [1, 0, 0], [0, 0, 1]]),
        2: np.array([[-1.0, 0, ow - 1], [0, -1, oh - 1], [0, 0, 1]]),
        3: np.array([[0.0, 1, 0], [-1, 0, ow - 1], [0, 0, 1]]),
    }[q]
    return (quarter @ pre)[:2]


def _pre_region(q: int, ow: int, oh: int, r0: int, r1: int) -> tuple[slice, slice]:
    """Zone `(lignes, colonnes)` de l'image redressée non tournée qui donne les lignes
    `r0:r1` de l'image finale (quarts de tour exacts)."""
    if q == 0:
        return slice(r0, r1), slice(0, ow)
    if q == 1:
        return slice(0, oh), slice(r0, r1)
    if q == 2:
        return slice(oh - r1, oh - r0), slice(0, ow)
    return slice(0, oh), slice(ow - r1, ow - r0)


def _exact_band(
    reader: TiledTiffReader, frame: FrameGeometry, q: int, r0: int, r1: int, channels: int
) -> np.ndarray:
    """Bande de l'image finale sans rééchantillonnage : extraction puis `np.rot90`."""
    ow, oh = max(1, round(frame.width)), max(1, round(frame.height))
    cx, cy = frame.x + frame.width / 2.0, frame.y + frame.height / 2.0
    x0, y0 = round(cx - ow / 2.0), round(cy - oh / 2.0)
    rows, cols = _pre_region(q, ow, oh, r0, r1)
    region = reader.read_region(
        0, x0 + cols.start, y0 + rows.start, cols.stop - cols.start, rows.stop - rows.start
    )[..., :channels]
    return np.ascontiguousarray(np.rot90(region, k=-q)) if q else region


def _warp_block(
    reader: TiledTiffReader,
    matrix: np.ndarray,
    inverse: np.ndarray,
    dest: tuple[int, int, int, int],
    channels: int,
    premultiply: bool,
) -> np.ndarray:
    """Un bloc `(h, w)` de destination (x0, y0, x1, y1 en pixels finaux) par un seul warp."""
    x0, y0, x1, y1 = dest
    corners = np.array([[x0, y0, 1.0], [x1 - 1, y0, 1.0], [x0, y1 - 1, 1.0], [x1 - 1, y1 - 1, 1.0]])
    src = (inverse @ corners.T).T[:, :2]
    sx0 = int(math.floor(src[:, 0].min())) - LANCZOS_MARGIN_PX
    sy0 = int(math.floor(src[:, 1].min())) - LANCZOS_MARGIN_PX
    sx1 = int(math.ceil(src[:, 0].max())) + LANCZOS_MARGIN_PX + 1
    sy1 = int(math.ceil(src[:, 1].max())) + LANCZOS_MARGIN_PX + 1
    region = reader.read_region(0, sx0, sy0, sx1 - sx0, sy1 - sy0)
    local = matrix.copy()
    local[:, 2] += matrix[:, :2] @ np.array([sx0, sy0], np.float64)
    local[:, 2] -= np.array([x0, y0], np.float64)
    size = (x1 - x0, y1 - y0)
    flags = cv2.INTER_LANCZOS4
    if premultiply and channels == 4:
        f = region.astype(np.float32)
        alpha = f[..., 3:4] / 65535.0
        f[..., :3] *= alpha
        warped = cv2.warpAffine(f, local, size, flags=flags, borderMode=cv2.BORDER_CONSTANT)
        a = np.clip(warped[..., 3:4], 0.0, 65535.0)
        af = a / 65535.0
        rgb = np.where(af > 0, warped[..., :3] / np.maximum(af, 1e-6), 0.0)
        out = np.concatenate([rgb, a], axis=2)
        return np.clip(np.rint(out), 0, 65535).astype(np.uint16)
    warped = cv2.warpAffine(
        np.ascontiguousarray(region[..., :channels]),
        local,
        size,
        flags=flags,
        borderMode=cv2.BORDER_CONSTANT,
    )
    return warped.reshape(size[1], size[0], channels)


def export_framed(
    source: Path | TiledTiffReader,
    out: Path,
    frame: FrameGeometry,
    *,
    quarter_turns: int = 0,
    keep_alpha: bool = False,
    overwrite: bool = False,
    cancel: CancelToken | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    band_rows: int | None = None,
    block_px: int = 2048,
    tile: int = 512,
    budget: MemoryBudget | None = None,
    journal: Journal | None = None,
) -> ExportResult:
    """Écrit `out` depuis le maître `source`. Voir le module pour les conventions.

    `ValueError` si `out` est le maître lui-même. `FileExistsError` si `out` existe et
    `overwrite` est faux (rien n'est écrit) ; `Cancelled` si `cancel` est
    déclenché (le fichier temporaire est supprimé, `out` reste tel quel).
    `on_progress(lignes_écrites, lignes_totales)` est appelé après chaque bande.
    """
    out = Path(out)
    source_path = source.path if isinstance(source, TiledTiffReader) else Path(source)
    if out.resolve() == Path(source_path).resolve():
        raise ValueError(f"output is the master image itself: {out.name}")
    if out.exists() and not overwrite:
        raise FileExistsError(str(out))
    owns_reader = not isinstance(source, TiledTiffReader)
    reader = TiledTiffReader(Path(source)) if owns_reader else source
    assert isinstance(reader, TiledTiffReader)
    started = time.monotonic()
    try:
        q = quarter_turns % 4
        src_channels = reader.channels
        channels = 4 if (keep_alpha and src_channels == 4) else min(src_channels, 3)
        width, height = output_size(frame, q)
        exact = abs(frame.angle_deg) < _EXACT_ANGLE_DEG
        matrix = framing_matrix(frame, q)
        inverse = np.linalg.inv(np.vstack([matrix, [0.0, 0.0, 1.0]]))
        budget = budget or current_budget()
        if band_rows is None:
            per_row = width * channels * 2 * 6
            target = min(budget.usable_bytes // 4, 2 * GIB)
            band_rows = max(tile, min(4096, target // max(per_row, 1)))
        band_rows = max(tile, band_rows // tile * tile)
        if budget.usable_bytes < 3 * GIB:
            block_px = min(block_px, 1024)
        info = {
            "frame": [frame.x, frame.y, frame.width, frame.height, frame.angle_deg],
            "quarter_turns": q,
            "alpha": channels == 4,
        }
        _log(journal, "export_start", {"out": out.name, "size": [width, height], **info})
        log.info("export framed: %s -> %s (%dx%d)", reader.path.name, out.name, width, height)

        def bands() -> Iterator[np.ndarray]:
            for r0 in range(0, height, band_rows):
                r1 = min(r0 + band_rows, height)
                if cancel is not None:
                    cancel.raise_if_cancelled()
                if exact:
                    band = _exact_band(reader, frame, q, r0, r1, channels)
                else:
                    band = np.zeros((r1 - r0, width, channels), np.uint16)
                    for bx in range(0, width, block_px):
                        if cancel is not None:
                            cancel.raise_if_cancelled()
                        bx1 = min(bx + block_px, width)
                        band[:, bx:bx1] = _warp_block(
                            reader, matrix, inverse, (bx, r0, bx1, r1), channels, keep_alpha
                        )
                if on_progress is not None:
                    on_progress(r1, height)
                yield band

        try:
            result = write_pyramid_tiff(
                out,
                (height, width, channels),
                bands(),
                tile=tile,
                alpha_channel=3 if channels == 4 else None,
                icc=reader.icc or icc_bytes("srgb"),
                resolution_px_per_mm=reader.px_per_mm,
                description=json.dumps(
                    {"software": "ScanAssistant stitching", "source": reader.path.name, **info}
                ),
                scratch=out.parent,
            )
        except Cancelled:
            _log(journal, "export_cancelled", {"out": out.name})
            raise
        except BaseException as exc:
            _log(
                journal, "export_failed", {"out": out.name, "error": f"{type(exc).__name__}: {exc}"}
            )
            log.exception("export framed failed: %s", out.name)
            raise
        seconds = time.monotonic() - started
        _log(journal, "export_done", {"out": out.name, "seconds": round(seconds, 1)})
        return ExportResult(
            out_path=str(out),
            width=width,
            height=height,
            megapixels=width * height / 1e6,
            file_bytes=result.bytes_written,
            levels=tuple(result.levels),
            seconds=seconds,
            resampled=not exact,
        )
    finally:
        if owns_reader:
            reader.close()


def _log(journal: Journal | None, event: str, details: dict) -> None:
    if journal is not None:
        journal.log("STITCH", event, details=details)
