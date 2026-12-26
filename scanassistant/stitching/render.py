"""Rendu de l'image maître : développement des vues, photométrie, rendu par bandes, sorties.

Entrée : l'`AnalysisResult` (vues, balance des blancs), l'`AlignmentResult` (matrice de chaque
vue, distorsion, emprise) et le dossier de travail. Sorties : le BigTIFF RVB 16 bits avec alpha non
associé (bords en créneaux transparents), profil ICC sRVB, tuiles de 512 en deflate avec
prédicteur, pyramide en SubIFD ; la carte des jointures (indice de vue source de chaque pixel) en
TIFF tuilé à côté ; un aperçu JPEG de 6000 px. Rien n'est écrit à côté des vues.

Étapes
- `develop` : chaque vue est développée une fois en lumière linéaire (balance fixe) dans un fichier
  du dossier de travail relu par mappage mémoire, avec une version au quart pour la photométrie.
  C'est le « cache de vues décodées » : un RAW n'est jamais décodé deux fois, et le cache de pages
  du système joue le rôle de cache LRU (au plus `cache_views` fichiers mappés à la fois).
- `photometry` : gains par vue et par canal, vignetage par canal (`photometry.py`), puis un
  aperçu basse résolution émis tout de suite.
- `render` : bandes de hauteur B, blocs de B x B avec une marge de 160 px, rendus par des fils ;
  chaque pixel est calculé à partir des seules vues qui le portent, une seule interpolation
  (Lanczos 4), poids de couture de `seams.py`. Le résultat d'un pixel ne dépend pas du découpage :
  deux tailles de bande donnent le même fichier au bit près.
- `outputs` : carte des jointures, aperçu JPEG.

Reprise : un rendu complet identique (même entrée, mêmes paramètres) est reconnu et non refait ;
une annulation ou une panne pendant `render` laisse les vues développées et la photométrie
rangées (le fichier temporaire est supprimé) : la relance refait seulement le rendu par bandes.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from scanassistant.core.longtask import (
    Cancelled,
    CancelToken,
    ProgressChannel,
    TaskCancelled,
    TaskError,
    TaskEvent,
    parallel_map,
)
from scanassistant.imaging.decoders import default_decoder
from scanassistant.imaging.jpeg_io import icc_bytes, write_jpeg_atomic
from scanassistant.imaging.sharpness import REDUCTION, band_energy, support_px
from scanassistant.imaging.tiled_tiff import TiledTiffReader, write_pyramid_tiff
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.stitching import geometry, photometry, seams
from scanassistant.stitching.align_model import AlignmentResult, ViewTransform
from scanassistant.stitching.model import AnalysisResult, ViewSource
from scanassistant.stitching.params import RenderParams
from scanassistant.stitching.photometry import ViewPose
from scanassistant.stitching.progress import BandRendered, PhotometryEstimated, PreviewReady
from scanassistant.stitching.quality import summarise_sharpness
from scanassistant.stitching.render_model import (
    RENDER_SCHEMA_VERSION,
    FieldViewInfo,
    PhotometrySummary,
    RenderResult,
    RenderStats,
    SeamReport,
    ViewPhotometry,
)
from scanassistant.utils.atomic import atomic_write_text
from scanassistant.utils.cv_threads import opencv_threads
from scanassistant.utils.memory import (
    GIB,
    MemoryBudget,
    PeakSampler,
    current_budget,
    plan_tiled_render,
    workers_for,
)
from scanassistant.utils.persistence import from_plain, to_plain
from scanassistant.utils.workcache import WorkCache, content_key

RENDER_FILE = "render.json"
DEVELOP_WORKER_BYTES = int(2.0 * GIB)
BLOCK_BYTES_PER_PX = 170
BASE_BYTES = GIB
VIEW_CACHE_BYTES = 150 * 1024**2
LUT_BITS = 18
ALIGN_PX = 64
"""Les fenêtres de rééchantillonnage sont alignées sur 64 px dans l'image maître : OpenCV traite les
fins de ligne autrement que le milieu, un alignement commun donne le même arrondi quel que soit
le bloc."""
_LUMA = np.array([0.2126, 0.7152, 0.0722], np.float32)
_BACKGROUND = 0.18  # gris de l'aperçu hors de l'image, en valeur encodée


def _build_lut() -> np.ndarray:
    x = np.arange(1 << LUT_BITS, dtype=np.float64) / ((1 << LUT_BITS) - 1)
    enc = np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.power(x, 1.0 / 2.4) - 0.055)
    return np.rint(np.clip(enc, 0.0, 1.0) * 65535.0).astype(np.uint16)


SRGB_LUT = _build_lut()


def encode_srgb16(linear: np.ndarray) -> np.ndarray:
    """Lumière linéaire [0, 1] -> sRVB 16 bits par table (exact et indépendant du découpage)."""
    idx = np.rint(np.clip(linear, 0.0, 1.0) * ((1 << LUT_BITS) - 1)).astype(np.int32)
    return SRGB_LUT[idx]


# --- Développement des vues (travailleurs) -----------------------------------------------------


@dataclass(frozen=True)
class DevelopTask:
    path: str
    view_id: str
    wb: tuple[float, ...] | None
    key: str
    work: str
    keep_full: bool
    clip_level: float


@dataclass(frozen=True)
class DevelopResult:
    key: str
    width: int
    height: int
    saturated_share: float


def develop_key(view: ViewSource, wb: tuple[float, ...] | None) -> str:
    return content_key("develop-v1", view.fingerprint, wb)


@opencv_threads(2)
def develop_view(task: DevelopTask) -> DevelopResult:
    """Développe une vue en lumière linéaire 16 bits et range ses deux images (travailleur)."""
    cache = WorkCache(Path(task.work))
    stats = cache.read_json("render_stats", task.key)
    full_path = cache.root / "render_views" / f"{task.key}.npy"
    if (
        stats is not None
        and cache.has("render_quarter", task.key, "npy")
        and (full_path.is_file() or not task.keep_full)
    ):
        return DevelopResult(task.key, stats["width"], stats["height"], stats["saturated_share"])
    decoder = default_decoder()
    pixels = decoder.develop_linear(
        Path(task.path), user_wb=list(task.wb) if task.wb else None
    ).pixels
    if pixels.dtype != np.uint16 or pixels.ndim != 3 or pixels.shape[2] != 3:
        raise ValueError(f"{task.view_id}: unexpected development {pixels.shape} {pixels.dtype}")
    height, width = pixels.shape[:2]
    saturated = float(np.mean(pixels[::4, ::4].max(axis=2) >= task.clip_level * 65535.0))
    quarter = cv2.resize(pixels, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    cache.write_npy("render_quarter", task.key, quarter)
    if task.keep_full:
        full_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = full_path.with_name(f"{full_path.name}.{os.getpid()}.tmp")
        with open(tmp, "wb") as handle:
            np.save(handle, pixels)
        os.replace(tmp, full_path)
    cache.write_json(
        "render_stats",
        task.key,
        {"width": width, "height": height, "saturated_share": saturated},
    )
    return DevelopResult(task.key, width, height, saturated)


class ViewCache:
    """Vues développées mappées en mémoire, au plus `capacity` à la fois (LRU)."""

    def __init__(self, paths: list[Path], capacity: int) -> None:
        self._paths = paths
        self._capacity = max(capacity, 1)
        self._maps: OrderedDict[int, np.ndarray] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, index: int) -> np.ndarray:
        with self._lock:
            if index in self._maps:
                self._maps.move_to_end(index)
                return self._maps[index]
            mapped = np.load(self._paths[index], mmap_mode="r", allow_pickle=False)
            self._maps[index] = mapped
            while len(self._maps) > self._capacity:
                self._maps.popitem(last=False)
            return mapped


# --- Rendu d'un bloc --------------------------------------------------------------------------


@dataclass
class _Context:
    poses: list[ViewPose]
    b: float
    gains: np.ndarray  # (n, 3)
    vignetting: np.ndarray  # (3, k)
    cache: ViewCache
    params: RenderParams
    canvas: tuple[int, int]  # largeur, hauteur
    cancel: CancelToken | None = None
    """Vérifié entre les vues, entre les morceaux d'une vue et entre les phases d'un bloc : une
    annulation attend au plus l'une de ces unités, jamais le bloc entier."""

    def check(self) -> None:
        if self.cancel is not None:
            self.cancel.raise_if_cancelled()


@dataclass
class _BlockOut:
    rgba: np.ndarray
    label: np.ndarray
    n_views: int
    acc: seams.SeamAccumulator


def _view_patch(
    ctx: _Context, k: int, ox: int, oy: int, win: tuple[int, int]
) -> seams.Patch | None:
    pose = ctx.poses[k]
    p = ctx.params
    x0, y0, x1, y1 = pose.bbox
    a = ALIGN_PX
    ax0 = max(int(np.floor((x0 - ox - 4) / a)) * a, 0)
    ay0 = max(int(np.floor((y0 - oy - 4) / a)) * a, 0)
    ax1 = min(int(np.ceil((x1 - ox + 4) / a)) * a, win[0])
    ay1 = min(int(np.ceil((y1 - oy + 4) / a)) * a, win[1])
    if ax1 <= ax0 or ay1 <= ay0:
        return None
    h, w = ay1 - ay0, ax1 - ax0
    xs = (np.arange(ax0, ax1, dtype=np.float64) + ox)[None, :]
    mx = np.empty((h, w), np.float32)
    my = np.empty((h, w), np.float32)
    for c0 in range(0, h, 256):
        ctx.check()
        ys = (np.arange(ay0 + c0, min(ay0 + c0 + 256, ay1), dtype=np.float64) + oy)[:, None]
        with np.errstate(all="ignore"):
            cx_, cy_ = geometry.captured_coordinates(
                pose.h_inv, pose.width, pose.height, ctx.b, xs, ys
            )
        mx[c0 : c0 + cx_.shape[0]] = cx_
        my[c0 : c0 + cx_.shape[0]] = cy_
    dist = np.minimum(
        np.minimum(mx, np.float32(pose.width - 1) - mx),
        np.minimum(my, np.float32(pose.height - 1) - my),
    )
    ok = dist >= p.edge_px
    if not ok.any():
        return None
    rx0 = int(max(mx[ok].min() - 4, 0))
    rx1 = int(min(mx[ok].max() + 5, pose.width))
    ry0 = int(max(my[ok].min() - 4, 0))
    ry1 = int(min(my[ok].max() + 5, pose.height))
    ctx.check()
    roi = np.ascontiguousarray(ctx.cache.get(k)[ry0:ry1, rx0:rx1]).astype(np.float32)
    roi *= np.float32(1.0 / 65535.0)
    map_x = np.where(ok, mx - np.float32(rx0), np.float32(0))
    map_y = np.where(ok, my - np.float32(ry0), np.float32(0))
    img = cv2.remap(roi, map_x, map_y, cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REPLICATE)
    ctx.check()
    saturated = img.max(axis=2) >= p.clip_level
    div = photometry.correction(pose, ctx.gains[k], ctx.vignetting, mx, my)
    lin = np.maximum(img / div, 0.0).astype(np.float32)
    ramp = seams.edge_ramp(dist, p.edge_px, p.feather_px)
    ramp[~ok] = 0.0
    ramp[saturated] *= np.float32(p.saturated_weight)
    be = band_energy(_luma(lin) * ok, ok)
    sat_q = cv2.resize(
        saturated.astype(np.float32),
        (w // REDUCTION, h // REDUCTION),
        interpolation=cv2.INTER_AREA,
    )
    zone = _zones(mx, my, pose.width, pose.height)
    return seams.Patch(
        k, ax0, ay0, lin, ramp, be.log_energy, be.valid_share, be.mean_level, sat_q, zone
    )


def _zones(mx: np.ndarray, my: np.ndarray, width: int, height: int) -> np.ndarray:
    """Zone 3 x 3 de la vue (0..8, ligne par ligne) au centre de chaque case de `REDUCTION`."""
    r = REDUCTION
    cx = mx[r // 2 :: r, r // 2 :: r]
    cy = my[r // 2 :: r, r // 2 :: r]
    col = np.clip(np.floor(cx * (3.0 / width)), 0, 2)
    row = np.clip(np.floor(cy * (3.0 / height)), 0, 2)
    return (row * 3 + col).astype(np.uint8)


def _luma(lin: np.ndarray) -> np.ndarray:
    """Luminance terme à terme (pas de produit matriciel : résultat indépendant du découpage)."""
    return lin[..., 0] * _LUMA[0] + lin[..., 1] * _LUMA[1] + lin[..., 2] * _LUMA[2]


def render_block(ctx: _Context, bx: int, by: int, bw: int, bh: int) -> _BlockOut:
    """Rend le bloc `[by:by+bh, bx:bx+bw]` de l'image maître (`bx` et `by` multiples de 4)."""
    p = ctx.params
    margin = p.block_margin_px
    ox, oy = bx - margin, by - margin
    a = ALIGN_PX
    win = (-(-(bw + 2 * margin) // a) * a, -(-(bh + 2 * margin) // a) * a)
    patches: list[seams.Patch] = []
    for k, pose in enumerate(ctx.poses):
        x0, y0, x1, y1 = pose.bbox
        if x1 < bx or x0 > bx + bw or y1 < by or y0 > by + bh:
            continue
        ctx.check()
        patch = _view_patch(ctx, k, ox, oy, win)
        if patch is not None:
            patches.append(patch)
    ctx.check()
    blend = seams.blend(patches, (win[1], win[0]), p.sharp_kappa, ctx.cancel)
    sl = (slice(margin, margin + bh), slice(margin, margin + bw))
    rgba = np.zeros((bh, bw, 4), np.uint16)
    covered = blend.covered[sl]
    rgba[..., :3] = encode_srgb16(blend.rgb[sl])
    rgba[..., :3][~covered] = 0
    rgba[..., 3] = np.where(covered, 65535, 0).astype(np.uint16)
    ctx.check()
    acc = seams.measure_seams(
        blend.label,
        patches,
        (margin, margin + bh, margin, margin + bw),
        p.seam_flat_max,
        p.seam_segment_px,
        (ox, oy),
        ctx.cancel,
    )
    if blend.best is not None:
        acc.sharp = seams.measure_sharpness(
            patches, blend.best, (margin, margin + bh, margin, margin + bw)
        )
    return _BlockOut(rgba, blend.label[sl].copy(), len(patches), acc)


# --- Aperçu basse résolution --------------------------------------------------------------------


def composite_preview(rgba16: np.ndarray) -> np.ndarray:
    """RVBA 16 bits sRVB -> RVB 8 bits sur gris foncé `(h, w, 3)`."""
    a = rgba16[..., 3:4].astype(np.float32) / 65535.0
    rgb = rgba16[..., :3].astype(np.float32) / 65535.0
    out = rgb * a + _BACKGROUND * (1.0 - a)
    return np.rint(np.clip(out, 0.0, 1.0) * 255.0).astype(np.uint8)


def early_preview(
    ctx: _Context, quarter: Callable[[int], np.ndarray], long_edge_px: int
) -> tuple[np.ndarray, float]:
    """Aperçu de la mosaïque depuis les versions au quart (gains appliqués, sans netteté)."""
    cw, ch = ctx.canvas
    s = min(long_edge_px / max(cw, ch), 1.0)
    pw, ph = max(round(cw * s), 1), max(round(ch * s), 1)
    acc = np.zeros((ph, pw, 3), np.float32)
    total = np.zeros((ph, pw), np.float32)
    us = ((np.arange(pw, dtype=np.float64) + 0.5) / s - 0.5)[None, :]
    vs = ((np.arange(ph, dtype=np.float64) + 0.5) / s - 0.5)[:, None]
    for k, pose in enumerate(ctx.poses):
        x0, y0, x1, y1 = pose.bbox
        u0, u1 = max(int((x0 + 0.5) * s) - 1, 0), min(int((x1 + 0.5) * s) + 2, pw)
        v0, v1 = max(int((y0 + 0.5) * s) - 1, 0), min(int((y1 + 0.5) * s) + 2, ph)
        if u1 <= u0 or v1 <= v0:
            continue
        with np.errstate(all="ignore"):
            mx, my = geometry.captured_coordinates(
                pose.h_inv, pose.width, pose.height, ctx.b, us[:, u0:u1], vs[v0:v1]
            )
        dist = np.minimum(np.minimum(mx, pose.width - 1 - mx), np.minimum(my, pose.height - 1 - my))
        ok = dist >= ctx.params.edge_px
        if not ok.any():
            continue
        q = quarter(k).astype(np.float32) / 65535.0
        sv = min(s * 4.0, 1.0)
        small = cv2.resize(q, None, fx=sv, fy=sv, interpolation=cv2.INTER_AREA) if sv < 1 else q
        fx = small.shape[1] / pose.width
        fy = small.shape[0] / pose.height
        mapx = np.where(ok, (mx + 0.5) * fx - 0.5, 0.0).astype(np.float32)
        mapy = np.where(ok, (my + 0.5) * fy - 0.5, 0.0).astype(np.float32)
        img = cv2.remap(small, mapx, mapy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        lin = img / photometry.correction(pose, ctx.gains[k], ctx.vignetting, mx, my)
        w = seams.edge_ramp(dist, ctx.params.edge_px, ctx.params.feather_px) * ok
        acc[v0:v1, u0:u1] += lin * w[..., None]
        total[v0:v1, u0:u1] += w
    covered = total > 0
    rgb = np.where(covered[..., None], acc / np.maximum(total, 1e-30)[..., None], 0.0)
    rgba = np.zeros((ph, pw, 4), np.uint16)
    rgba[..., :3] = encode_srgb16(rgb)
    rgba[..., 3] = np.where(covered, 65535, 0)
    out = np.dstack([composite_preview(rgba), (rgba[..., 3:4] // 257).astype(np.uint8)])
    return out, s


# --- Exécution -----------------------------------------------------------------------------------


@dataclass
class _Run:
    work: Path
    out: Path
    params: RenderParams
    cache: WorkCache
    channel: ProgressChannel
    cancel: CancelToken
    journal: Journal
    sampler: PeakSampler | None = None
    stage_start: float = 0.0
    seconds: dict[str, float] | None = None
    peaks: dict[str, int] | None = None

    def stage(self, name: str, total: int) -> None:
        self.channel.start_stage(name, total)
        self.journal.log("STITCH", f"render_{name}_start", details={"total": total})
        self.stage_start = time.monotonic()

    def end(self, name: str, **details: object) -> None:
        assert self.seconds is not None and self.peaks is not None
        self.seconds[name] = round(time.monotonic() - self.stage_start, 3)
        peak = self.sampler.peak_bytes if self.sampler else None
        if peak:
            self.peaks[name] = peak
        self.channel.finish_stage()
        self.journal.log(
            "STITCH",
            f"render_{name}_done",
            details={"seconds": self.seconds[name], "peak_memory_bytes": peak, **details},
        )

    def error(self, stage: str, item: str, message: str) -> None:
        first = message.splitlines()[0] if message else ""
        get_logger().error("stitching render %s %s: %s", stage, item, message)
        self.journal.log(
            "STITCH",
            f"render_{stage}_error",
            level="error",
            image=item,
            result="error",
            details={"error": first},
        )
        self.channel.emit(TaskError(f"render_{stage}", item, first))


def render_key(analysis: AnalysisResult, alignment: AlignmentResult, params: RenderParams) -> str:
    return content_key(
        RENDER_SCHEMA_VERSION,
        alignment.input_key,
        [(v.view_id, [round(m, 6) for m in v.matrix]) for v in alignment.views],
        round(alignment.distortion.b, 9),
        [(v.view_id, v.fingerprint) for v in analysis.views],
        analysis.white_balance,
        alignment.extent.width if alignment.extent else None,
        alignment.extent.height if alignment.extent else None,
        params.output_digest(),
    )


def load_render(work: Path) -> RenderResult:
    text = (Path(work) / RENDER_FILE).read_text(encoding="utf-8")
    return from_plain(RenderResult, json.loads(text))


def _pose(vt: ViewTransform, b: float) -> ViewPose:
    h = np.array(vt.matrix, dtype=np.float64).reshape(3, 3)
    poly = geometry.footprint(h, vt.width, vt.height, b)
    lo, hi = poly.min(axis=0) - 2.0, poly.max(axis=0) + 2.0
    return ViewPose(vt.view_id, vt.width, vt.height, np.linalg.inv(h), (lo[0], lo[1], hi[0], hi[1]))


def render(
    analysis: AnalysisResult,
    alignment: AlignmentResult,
    work: Path,
    out: Path,
    params: RenderParams | None = None,
    *,
    folder: Path | None = None,
    on_event: Callable[[TaskEvent], None] | None = None,
    cancel: CancelToken | None = None,
    budget: MemoryBudget | None = None,
    photometry_fixed: PhotometrySummary | None = None,
) -> RenderResult:
    """Rend l'image maître `out` (et `<out>_joints.tif`, `<out>_apercu.jpg` à côté).

    `photometry_fixed` : gains et vignetage déjà connus (rejeu d'un projet) ; la photométrie n'est
    alors ni échantillonnée ni ajustée, et la vue de champ n'est pas relue.

    Lève `Cancelled` si `cancel` est déclenché (rien n'est laissé à moitié écrit) ; toute autre
    exception est journalisée, rapportée par `TaskError(fatal=True)` puis relevée.
    """
    params = params or RenderParams()
    folder = Path(folder or analysis.folder).resolve()
    work, out = Path(work).resolve(), Path(out).resolve()
    if work == folder or folder in work.parents:
        raise ValueError("the work folder must be outside the views folder")
    if any((folder / v.path).resolve() == out for v in analysis.views):
        raise ValueError("the output file would overwrite a view")
    if out.parent == folder or folder in out.parents:
        raise ValueError("the output must not be inside the views folder")
    if alignment.extent is None or not alignment.views:
        raise ValueError("the alignment has no placed view to render")
    if params.block_margin_px < support_px() or params.block_margin_px % ALIGN_PX:
        raise ValueError(
            f"block margin must be a multiple of {ALIGN_PX} and cover the sharpness map"
        )
    work.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    key = render_key(analysis, alignment, params)
    previous = _reuse(work, out, key)
    if previous is not None:
        return previous
    run = _Run(
        work=work,
        out=out,
        params=params,
        cache=WorkCache(work),
        channel=ProgressChannel(on_event, heartbeat_s=params.progress_interval_s),
        cancel=cancel or CancelToken(),
        journal=Journal(work / "LOGS"),
        seconds={},
        peaks={},
    )
    run.journal.log(
        "STITCH", "render_start", details={"out": str(out), "views": len(alignment.views)}
    )
    with PeakSampler() as sampler:
        run.sampler = sampler
        try:
            result = _render(run, analysis, alignment, folder, key, budget, photometry_fixed)
        except Cancelled:
            run.channel.emit(TaskCancelled(run.channel.stage))
            run.journal.log("STITCH", "render_cancelled", details={"stage": run.channel.stage})
            raise
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            get_logger().exception("stitching render failed in stage %s", run.channel.stage)
            run.journal.log(
                "STITCH",
                "render_failed",
                level="error",
                result="error",
                details={"stage": run.channel.stage, "error": message},
            )
            run.channel.emit(TaskError(run.channel.stage, "", message, fatal=True))
            raise
    stats = RenderStats(
        **{
            **result.stats.__dict__,
            "peak_memory_bytes": sampler.peak_bytes,
            "peak_rss_bytes": sampler.peak_rss_bytes,
            "peak_file_bytes": sampler.peak_file_bytes,
        }
    )
    result = RenderResult(**{**result.__dict__, "stats": stats})
    atomic_write_text(
        work / RENDER_FILE, json.dumps(to_plain(result), indent=1, ensure_ascii=False)
    )
    run.journal.log(
        "STITCH",
        "render_done",
        details={
            "megapixels": result.megapixels,
            "seconds": sum(stats.seconds_by_stage.values()),
            "peak_memory_bytes": sampler.peak_bytes,
            "peak_rss_bytes": sampler.peak_rss_bytes,
            "peak_file_bytes": sampler.peak_file_bytes,
            "band_px": stats.band_px,
            "workers": stats.workers,
        },
    )
    return result


def _reuse(work: Path, out: Path, key: str) -> RenderResult | None:
    try:
        previous = load_render(work)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if (
        previous.input_key != key
        or previous.schema_version != RENDER_SCHEMA_VERSION
        or previous.out_path != str(out)
        or not out.is_file()
        or previous.cancelled
    ):
        return None
    stats = RenderStats(**{**previous.stats.__dict__, "reused": True})
    return RenderResult(**{**previous.__dict__, "stats": stats})


def _render(
    run: _Run,
    analysis: AnalysisResult,
    alignment: AlignmentResult,
    folder: Path,
    key: str,
    budget: MemoryBudget | None,
    photometry_fixed: PhotometrySummary | None = None,
) -> RenderResult:
    params = run.params
    b = alignment.distortion.b
    extent = alignment.extent
    assert extent is not None
    cw, ch = extent.width, extent.height
    by_id = {v.view_id: v for v in analysis.views}
    wb = tuple(analysis.white_balance) if analysis.white_balance else None
    budget = budget or current_budget(
        reserve_bytes=int(params.memory_reserve_gib * GIB),
        target_bytes=None
        if params.memory_target_gib is None
        else int(params.memory_target_gib * GIB),
    )
    errors: list[str] = []

    # --- develop -------------------------------------------------------------------------
    wanted = [vt for vt in alignment.views if vt.view_id in by_id]
    tasks = [
        DevelopTask(
            str(folder / by_id[vt.view_id].path),
            vt.view_id,
            wb,
            develop_key(by_id[vt.view_id], wb),
            str(run.work),
            True,
            params.clip_level,
        )
        for vt in wanted
    ]
    field_task: DevelopTask | None = None
    if params.field_view and params.field_view in by_id and photometry_fixed is None:
        fv = by_id[params.field_view]
        field_task = DevelopTask(
            str(folder / fv.path),
            fv.view_id,
            wb,
            develop_key(fv, wb),
            str(run.work),
            False,
            params.clip_level,
        )
        tasks.append(field_task)
    run.stage("develop", len(tasks))
    n_dev = workers_for(DEVELOP_WORKER_BYTES, budget=budget, cpu_limit=params.workers)
    done: dict[str, DevelopResult] = {}

    def developed(task: DevelopTask, res: DevelopResult) -> None:
        done[task.view_id] = res
        run.channel.advance()
        run.channel.beat()

    def develop_failed(task: DevelopTask, message: str) -> None:
        errors.append(f"{task.view_id}: {message.splitlines()[0]}")
        run.error("develop", task.view_id, message)
        run.channel.advance()

    parallel_map(
        develop_view,
        tasks,
        workers=n_dev,
        on_result=developed,
        on_error=develop_failed,
        cancel=run.cancel,
        idle=run.channel.beat,
    )
    run.end("develop", workers=n_dev)

    poses: list[ViewPose] = []
    paths: list[Path] = []
    quarters: list[str] = []
    ids: list[str] = []
    for vt in wanted:
        res = done.get(vt.view_id)
        if res is None:
            continue
        view = by_id[vt.view_id]
        if (res.width, res.height) != (vt.width, vt.height):
            errors.append(f"{vt.view_id}: developed size differs from the aligned size")
            run.error("develop", vt.view_id, errors[-1])
            continue
        try:
            poses.append(_pose(vt, b))
        except ValueError as exc:
            errors.append(f"{vt.view_id}: {exc}")
            run.error("develop", vt.view_id, str(exc))
            continue
        paths.append(run.work / "render_views" / f"{res.key}.npy")
        quarters.append(res.key)
        ids.append(vt.view_id)
        del view
    if len(poses) < 1:
        raise ValueError("no view could be developed")

    def quarter(k: int) -> np.ndarray:
        arr = run.cache.read_npy("render_quarter", quarters[k])
        if arr is None:
            raise OSError(f"quarter image of {ids[k]} unreadable")
        return arr

    # --- photometry --------------------------------------------------------------------------
    run.stage("photometry", 1)
    if photometry_fixed is not None:
        summary, gains, vignetting = _fixed_photometry(photometry_fixed, ids)
    else:
        centre = np.array([cw / 2.0, ch / 2.0])
        reference = int(np.argmin([np.hypot(*(np.array(_centre(p)) - centre)) for p in poses]))
        samples = photometry.sample_overlaps(poses, b, (cw, ch), quarter, params, run.cancel)
        field_report: photometry.FieldViewReport | None = None
        field_vig: np.ndarray | None = None
        if params.field_view:
            field_report, field_vig = _field_view(run, analysis, params, done, field_task, errors)
        use_field = field_vig is not None and params.field_mode == "apply"
        fit = photometry.fit(
            samples, len(poses), reference, params, field_vig if use_field else None
        )
        if field_report is not None and field_vig is not None and not use_field:
            field_report = photometry.FieldViewReport(
                **{
                    **field_report.__dict__,
                    "mean_difference_pct": photometry.compare_vignetting(fit.vignetting, field_vig),
                }
            )
        summary = _photometry_summary(fit, ids, field_report, use_field)
        gains, vignetting = fit.gains, fit.vignetting
    run.channel.advance()
    run.channel.emit(
        PhotometryEstimated(
            len(poses),
            summary.pair_count,
            summary.corner_pct,
            summary.pair_median_pct,
            summary.pair_p95_pct,
            None if summary.field_view is None else summary.field_view.used,
        )
    )
    run.end("photometry", pairs=summary.pair_count, corner_pct=list(summary.corner_pct))
    ctx = _Context(poses, b, gains, vignetting, ViewCache([], 1), params, (cw, ch), run.cancel)
    run.cancel.raise_if_cancelled()
    preview_img, preview_scale = early_preview(ctx, quarter, params.early_preview_px)
    run.channel.emit(PreviewReady(preview_img, preview_scale))

    # --- render -----------------------------------------------------------------------------
    label_dtype = np.uint8 if len(poses) < 255 else np.uint16
    # Niveau 1 de la pyramide (RVBA 16 bits au quart de l'aire) et carte des jointures : fichiers
    # mappés qui grossissent avec l'avancement.
    mapped_files = cw * ch * 2 + cw * ch * np.dtype(label_dtype).itemsize
    plan = plan_tiled_render(
        cw,
        budget=budget,
        margin_px=params.block_margin_px,
        block_bytes_per_px=BLOCK_BYTES_PER_PX,
        base_bytes=BASE_BYTES,
        view_cache_bytes=VIEW_CACHE_BYTES,
        mapped_extra_bytes=mapped_files,
        cpu_limit=params.workers,
        band_px=params.band_px,
        workers=params.workers if params.band_px else None,
        cache_views=params.cache_views,
        n_views=len(poses),
    )
    step = math.lcm(params.tile_px, ALIGN_PX)
    band = max(round(plan.band_px / step), 1) * step
    ctx.cache = ViewCache(paths, plan.cache_views)
    n_by = -(-ch // band)
    n_bx = -(-cw // band)
    run.stage("render", n_by * n_bx)
    run.journal.log(
        "STITCH",
        "render_plan",
        details={
            "band_px": band,
            "workers": plan.workers,
            "cache_views": plan.cache_views,
            "planned_bytes": plan.estimated_bytes,
            "planned_mapped_bytes": plan.mapped_bytes,
            "usable_bytes": plan.usable_bytes,
            "source": plan.source,
        },
    )
    joints_dat = run.work / "joints.dat"
    labels = np.memmap(joints_dat, dtype=label_dtype, mode="w+", shape=(ch, cw))
    acc = seams.SeamAccumulator()
    pixel_hash = hashlib.sha256()
    views_per_block: list[int] = []
    t_render = time.monotonic()
    pool = ThreadPoolExecutor(max_workers=plan.workers, thread_name_prefix="render")

    def bands() -> Iterator[np.ndarray]:
        for bi in range(n_by):
            by = bi * band
            bh = min(band, ch - by)
            strip = np.zeros((bh, cw, 4), np.uint16)
            futures: dict[Future[_BlockOut], tuple[int, int]] = {}
            pending: set[Future[_BlockOut]] = set()
            try:
                for bx in range(0, cw, band):
                    if run.cancel.is_cancelled:
                        raise Cancelled()
                    bw = min(band, cw - bx)
                    fut = pool.submit(render_block, ctx, bx, by, bw, bh)
                    futures[fut] = (bx, bw)
                    pending.add(fut)
                while pending:
                    if run.cancel.is_cancelled:
                        raise Cancelled()
                    finished, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                    for fut in finished:
                        bx, bw = futures[fut]
                        block = fut.result()
                        strip[:, bx : bx + bw] = block.rgba
                        labels[by : by + bh, bx : bx + bw] = block.label.astype(label_dtype)
                        acc.merge(block.acc)
                        views_per_block.append(block.n_views)
                        run.channel.advance()
                    run.channel.beat()
            except BaseException:
                for fut in pending:
                    fut.cancel()
                wait(pending)
                raise
            done_blocks = (bi + 1) * n_bx
            elapsed = time.monotonic() - t_render
            eta = elapsed * (n_by * n_bx - done_blocks) / done_blocks
            s = preview_scale
            v0, v1 = round(by * s), max(round((by + bh) * s), round(by * s) + 1)
            thumb = composite_preview(
                cv2.resize(strip, (preview_img.shape[1], v1 - v0), interpolation=cv2.INTER_AREA)
            )
            run.channel.emit(
                BandRendered(
                    bi,
                    n_by,
                    by,
                    by + bh,
                    thumb,
                    s,
                    eta,
                    run.sampler.peak_bytes if run.sampler else None,
                )
            )
            pixel_hash.update(np.ascontiguousarray(strip, dtype="<u2"))
            yield strip
            del strip

    try:
        info = write_pyramid_tiff(
            run.out,
            (ch, cw, 4),
            bands(),
            tile=params.tile_px,
            compression=params.compression,
            alpha_channel=3,
            icc=icc_bytes("srgb"),
            resolution_px_per_mm=alignment.scale.px_per_mm,
            description=json.dumps(
                {"software": "ScanAssistant stitching", "views": len(poses), "key": key}
            ),
            scratch=run.work,
            workers=min(plan.workers, 8),
        )
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    labels.flush()
    run.end("render", blocks=n_by * n_bx)

    # --- outputs ----------------------------------------------------------------------------
    run.stage("outputs", 2)
    joints_path = run.out.with_name(run.out.stem + "_joints.tif")
    names = {str(i + 1): vid for i, vid in enumerate(ids)}

    def label_bands() -> Iterator[np.ndarray]:
        for y in range(0, ch, 1024):
            yield np.asarray(labels[y : y + 1024])[..., None]

    write_pyramid_tiff(
        joints_path,
        (ch, cw, 1),
        label_bands(),
        tile=params.tile_px,
        dtype=label_dtype,
        compression=params.compression,
        predictor=False,
        pyramid=False,
        photometric="minisblack",
        description=json.dumps({"labels": names, "background": 0}),
        scratch=run.work,
    )
    run.channel.advance()
    preview_path = run.out.with_name(run.out.stem + "_apercu.jpg")
    _write_preview_jpeg(run.out, preview_path, params)
    run.channel.advance()
    labels = None  # type: ignore[assignment]
    joints_dat.unlink(missing_ok=True)
    run.end("outputs")

    quality = seams.summarise(acc)
    seam_report = SeamReport(
        **{
            **quality.__dict__,
            "worst_pairs": tuple((ids[a], ids[c], pct) for a, c, pct in quality.worst_pairs),
            "pairs_over": tuple((ids[a], ids[c], pct) for a, c, pct in quality.pairs_over),
        }
    )
    stats = RenderStats(
        seconds_by_stage=dict(run.seconds or {}),
        peak_memory_by_stage=dict(run.peaks or {}),
        workers=plan.workers,
        band_px=band,
        cache_views=plan.cache_views,
        plan_source=plan.source,
        planned_bytes=plan.estimated_bytes,
        planned_mapped_bytes=plan.mapped_bytes,
        n_blocks=n_by * n_bx,
        mean_views_per_block=float(np.mean(views_per_block)) if views_per_block else 0.0,
        megapixels_per_second=cw * ch / 1e6 / max((run.seconds or {}).get("render", 1.0), 1e-9),
    )
    return RenderResult(
        schema_version=RENDER_SCHEMA_VERSION,
        input_key=key,
        out_path=str(run.out),
        joints_path=str(joints_path),
        preview_path=str(preview_path),
        width=cw,
        height=ch,
        megapixels=cw * ch / 1e6,
        file_bytes=info.bytes_written,
        levels=tuple(info.levels),
        views_rendered=tuple(ids),
        joints_labels=names,
        full_rect=extent.full_rect,
        covered_share=extent.covered_share,
        photometry=summary,
        seams=seam_report,
        white_balance=wb,
        stats=stats,
        errors=tuple(errors),
        sharpness=summarise_sharpness(acc.sharp, ids),
        pixels_sha256=pixel_hash.hexdigest(),
    )


def _fixed_photometry(
    given: PhotometrySummary, ids: list[str]
) -> tuple[PhotometrySummary, np.ndarray, np.ndarray]:
    """Gains `(n, 3)` dans l'ordre de `ids` et vignetage `(3, k)` d'une photométrie déjà connue."""
    by_view = {v.view_id: v.gains for v in given.views}
    missing = [vid for vid in ids if vid not in by_view]
    if missing:
        raise ValueError(f"no recorded gain for: {', '.join(missing)}")
    gains = np.array([by_view[vid] for vid in ids], dtype=np.float64)
    return given, gains, np.array(given.vignetting, dtype=np.float64)


def _centre(pose: ViewPose) -> tuple[float, float]:
    x0, y0, x1, y1 = pose.bbox
    return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)


def _field_view(
    run: _Run,
    analysis: AnalysisResult,
    params: RenderParams,
    done: dict[str, DevelopResult],
    task: DevelopTask | None,
    errors: list[str],
) -> tuple[photometry.FieldViewReport, np.ndarray | None]:
    vid = params.field_view or ""
    if task is None or vid not in done:
        reason = "unknown view" if task is None else "could not be developed"
        errors.append(f"field view {vid}: {reason}")
        return photometry.FieldViewReport(vid, False, reason, 0.0), None
    res = done[vid]
    q = run.cache.read_npy("render_quarter", res.key)
    assert q is not None
    report, vig = photometry.field_view_vignetting(q, res.width, res.height, params, vid)
    if vig is None:
        errors.append(f"field view {vid} set aside: {report.reason}")
        run.journal.log(
            "STITCH",
            "render_field_view_set_aside",
            level="warn",
            image=vid,
            details={"reason": report.reason},
        )
    return report, vig


def _photometry_summary(
    fit: photometry.PhotometryFit,
    ids: list[str],
    field_report: photometry.FieldViewReport | None,
    use_field: bool,
) -> PhotometrySummary:
    info = None
    if field_report is not None:
        info = FieldViewInfo(
            field_report.view_id,
            field_report.used,
            field_report.reason,
            field_report.saturated_share,
            field_report.corner_pct,
            field_report.mean_difference_pct,
        )
    return PhotometrySummary(
        views=tuple(
            ViewPhotometry(vid, tuple(float(g) for g in fit.gains[k]), int(fit.n_samples[k]))  # type: ignore[arg-type]
            for k, vid in enumerate(ids)
        ),
        vignetting=tuple(tuple(float(a) for a in row) for row in fit.vignetting),
        corner_pct=fit.corner_pct,
        before_median_pct=fit.before_median_pct,
        after_median_pct=fit.after_median_pct,
        pair_median_pct=fit.pair_median_pct,
        pair_p95_pct=fit.pair_p95_pct,
        pair_max_pct=fit.pair_max_pct,
        pairs_over_half_pct=fit.pairs_over_half_pct,
        pair_count=fit.pair_count,
        reference_view=ids[fit.reference],
        pair_end_median_pct=fit.pair_end_median_pct,
        pair_end_p95_pct=fit.pair_end_p95_pct,
        pair_signed_median_pct=fit.pair_signed_median_pct,
        field_view=info,
        vignetting_source="field_view" if use_field else "estimated",
        warnings=tuple(fit.warnings),
    )


def _write_preview_jpeg(master: Path, target: Path, params: RenderParams) -> None:
    """Aperçu JPEG : le plus petit niveau de la pyramide d'au moins `preview_long_edge_px`."""
    with TiledTiffReader(master) as tif:
        level = 0
        for info in tif.levels:
            if max(info.width, info.height) >= params.preview_long_edge_px:
                level = info.level
        info = tif.levels[level]
        rgba = tif.read_region(level, 0, 0, info.width, info.height)
    rgb = composite_preview(rgba)
    del rgba
    scale = params.preview_long_edge_px / max(info.width, info.height)
    if scale < 1:
        size = (max(round(info.width * scale), 1), max(round(info.height * scale), 1))
        rgb = cv2.resize(rgb, size, interpolation=cv2.INTER_AREA)
    write_jpeg_atomic(
        Image.fromarray(rgb, mode="RGB"),
        target,
        quality=params.preview_quality,
        icc_profile=icc_bytes("srgb"),
    )
