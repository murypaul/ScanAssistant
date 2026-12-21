"""Placement des îles : vues reliées entre elles mais pas au reste de la série.

Une île est placée en quatre temps, sans jamais échouer : (1) position de départ, fournie de
l'extérieur (placement manuel) ou estimée par l'ordre de prise : milieu des positions de la
vue précédente et de la suivante de la série ; (2) corrélation de phase grossière entre
l'île et les vues qui la recouvrent, rendues dans l'image maître au quart de résolution,
trois passes ; (3) correspondances fines (fenêtres de 64 px à pleine résolution, réutilise
`matching.refine_points`) dans chaque recouvrement ; (4) ces correspondances entrent dans
l'ajustement global. Une île sans recouvrement ou sans correspondance fiable est signalée
(`Unplaced`) et reste hors du rendu.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import cv2
import numpy as np

from scanassistant.imaging import radial
from scanassistant.stitching import geometry
from scanassistant.stitching.adjust import ViewGeom
from scanassistant.stitching.align_model import Unplaced, UnplacedReason
from scanassistant.stitching.geometry import ModelKind
from scanassistant.stitching.matching import refine_points
from scanassistant.stitching.params import AlignParams, AnalysisParams

GrayLoader = Callable[[str], np.ndarray | None]


@dataclass
class IslandJob:
    """Une île à placer : ses vues, leur position dans le repère de l'île, leur état."""

    views: tuple[str, ...]
    island_pos: dict[str, np.ndarray]  # repère de l'île (translation seule)
    source: str = "auto"  # "auto" ou "manual"
    offset: np.ndarray | None = None  # repère de l'île -> repère d'ajustement (départ)
    position: dict[str, np.ndarray] = field(default_factory=dict)  # centre de chaque vue, ajusté
    new_pairs: list[tuple[str, str, np.ndarray, np.ndarray]] = field(default_factory=list)
    unplaced: Unplaced | None = None


@dataclass
class Frames:
    """État du modèle ajusté, indexé par identifiant de vue."""

    kind: ModelKind
    b: float
    geoms: dict[str, ViewGeom]
    params: dict[str, np.ndarray]

    def matrix(self, view_id: str) -> np.ndarray:
        return geometry.matrix(self.kind, self.params[view_id])

    def to_master(self, view_id: str, raw: np.ndarray) -> np.ndarray:
        g = self.geoms[view_id]
        ideal, _ = radial.undistort_centered(raw - g.center, g.radius, self.b)
        return geometry.apply(self.matrix(view_id), ideal)

    def to_raw(self, view_id: str, master: np.ndarray) -> np.ndarray:
        g = self.geoms[view_id]
        ideal = geometry.apply(np.linalg.inv(self.matrix(view_id)), master)
        return radial.distort_centered(ideal, g.radius, self.b) + g.center

    def box(self, view_id: str) -> tuple[np.ndarray, np.ndarray]:
        g = self.geoms[view_id]
        poly = geometry.footprint(self.matrix(view_id), g.width, g.height, self.b)
        return poly.min(axis=0), poly.max(axis=0)

    def overlap(self, a: str, b: str) -> tuple[np.ndarray, np.ndarray, float] | None:
        lo_a, hi_a = self.box(a)
        lo_b, hi_b = self.box(b)
        lo, hi = np.maximum(lo_a, lo_b), np.minimum(hi_a, hi_b)
        if (hi - lo).min() <= 0:
            return None
        g = self.geoms[a]
        return lo, hi, float((hi - lo).prod() / (g.width * g.height))


def predict_offset(
    job: IslandJob,
    main_positions: Mapping[str, np.ndarray],
    order_key: Callable[[str], object],
) -> np.ndarray | None:
    """Décalage repère de l'île -> repère d'ajustement d'après l'ordre de prise : chaque vue
    de l'île se place au milieu des vues de la série qui la précèdent et la suivent."""
    ordered = sorted(main_positions, key=order_key)
    keys = [order_key(v) for v in ordered]
    estimates = []
    for v in job.views:
        key = order_key(v)
        before = [i for i, k in enumerate(keys) if k < key]  # type: ignore[operator]
        after = [i for i, k in enumerate(keys) if k > key]  # type: ignore[operator]
        near = []
        if before:
            near.append(main_positions[ordered[before[-1]]])
        if after:
            near.append(main_positions[ordered[after[0]]])
        if near:
            estimates.append(np.mean(near, axis=0) - job.island_pos[v])
    if not estimates:
        return None
    return np.median(np.array(estimates), axis=0)


class _SmallImages:
    """Images de corrélation grossière : gris réduit et filtré passe-haut, gardé par vue."""

    def __init__(self, loader: GrayLoader, scale: int) -> None:
        self.loader, self.scale = loader, scale
        self._cache: dict[str, np.ndarray | None] = {}

    def get(self, view_id: str) -> np.ndarray | None:
        if view_id not in self._cache:
            gray = self.loader(view_id)
            if gray is None:
                self._cache[view_id] = None
            else:
                small = (
                    cv2.resize(
                        np.asarray(gray),
                        None,
                        fx=1 / self.scale,
                        fy=1 / self.scale,
                        interpolation=cv2.INTER_AREA,
                    ).astype(np.float32)
                    / 255.0
                )
                self._cache[view_id] = small - cv2.GaussianBlur(small, (0, 0), 6)
        return self._cache[view_id]


def _crop(
    small: np.ndarray, frames: Frames, view_id: str, x0: int, y0: int, w: int, h: int, scale: int
) -> tuple[np.ndarray, np.ndarray]:
    """Vue `view_id` rendue dans la boîte maître `(x0, y0, w, h)` à `1/scale`, et son masque."""
    gx, gy = np.meshgrid(x0 + scale * np.arange(w // scale), y0 + scale * np.arange(h // scale))
    raw = frames.to_raw(view_id, np.column_stack([gx.ravel(), gy.ravel()]).astype(np.float64))
    g = frames.geoms[view_id]
    ok = (
        (raw[:, 0] >= 8)
        & (raw[:, 0] <= g.width - 9)
        & (raw[:, 1] >= 8)
        & (raw[:, 1] <= g.height - 9)
    ).reshape(gx.shape)
    mapx = ((raw[:, 0] + 0.5) / scale - 0.5).reshape(gx.shape).astype(np.float32)
    mapy = ((raw[:, 1] + 0.5) / scale - 0.5).reshape(gx.shape).astype(np.float32)
    return cv2.remap(small, mapx, mapy, cv2.INTER_LINEAR), ok


def coarse_shift(
    job: IslandJob,
    frames: Frames,
    fixed: list[str],
    images: _SmallImages,
    params: AlignParams,
) -> tuple[dict[str, np.ndarray], int]:
    """Décalage médian de chaque vue de l'île contre les vues `fixed` qui la recouvrent :
    `({vue: décalage}, nombre de recouvrements)`. Positif : la vue se déplace de ce vecteur."""
    scale = params.island_coarse_scale
    shifts: dict[str, list[tuple[float, float]]] = {}
    overlaps = 0
    for u in job.views:
        small_u = images.get(u)
        if small_u is None:
            continue
        for v in fixed:
            ov = frames.overlap(u, v)
            if ov is None or ov[2] < params.island_min_overlap:
                continue
            overlaps += 1
            small_v = images.get(v)
            if small_v is None:
                continue
            lo, hi, _ = ov
            x0, y0 = (np.floor(lo / 64) * 64).astype(int)
            w, h = (np.ceil(hi / 64) * 64).astype(int) - [x0, y0]
            a, oka = _crop(small_u, frames, u, int(x0), int(y0), int(w), int(h), scale)
            b, okb = _crop(small_v, frames, v, int(x0), int(y0), int(w), int(h), scale)
            ok = oka & okb
            if ok.mean() < 0.08:
                continue
            a, b = np.where(ok, a, 0).astype(np.float32), np.where(ok, b, 0).astype(np.float32)
            win = cv2.createHanningWindow(a.shape[::-1], cv2.CV_32F)
            (dx, dy), response = cv2.phaseCorrelate(a, b, win)
            if response > params.island_min_response:
                shifts.setdefault(u, []).append((dx * scale, dy * scale))
    if not shifts:
        return {}, overlaps
    per_view = {u: np.median(np.array(s), axis=0) for u, s in shifts.items()}
    island_wide = np.median(np.array(list(per_view.values())), axis=0)
    return {u: per_view.get(u, island_wide) for u in job.views}, overlaps


def fine_pairs(
    job: IslandJob,
    frames: Frames,
    fixed: list[str],
    gray: GrayLoader,
    params: AlignParams,
) -> list[tuple[str, str, np.ndarray, np.ndarray]]:
    """Correspondances sous-pixel entre chaque vue de l'île et les vues `fixed` qui la
    recouvrent : `(vue u, vue v, points de u, points de v)` en pixels capturés."""
    refine = AnalysisParams(
        refine_max_shift_px=params.island_max_shift_px,
        refine_min_response=params.island_fine_response,
    )
    out = []
    for u in job.views:
        gray_u = gray(u)
        if gray_u is None:
            continue
        gu = frames.geoms[u]
        for v in fixed:
            ov = frames.overlap(u, v)
            if ov is None or ov[2] < params.island_min_overlap:
                continue
            gray_v = gray(v)
            if gray_v is None:
                continue
            lo, hi, _ = ov
            margin, step = params.island_fine_margin_px, params.island_fine_step_px
            xs = np.arange(lo[0] + margin, hi[0] - margin, step)
            ys = np.arange(lo[1] + margin, hi[1] - margin, step)
            if len(xs) == 0 or len(ys) == 0:
                continue
            grid = np.array([(x, y) for y in ys for x in xs], np.float64)
            raw_u, raw_v = frames.to_raw(u, grid), frames.to_raw(v, grid)
            inside = (
                (raw_u[:, 0] > 40)
                & (raw_u[:, 0] < gu.width - 40)
                & (raw_u[:, 1] > 40)
                & (raw_u[:, 1] < gu.height - 40)
            )
            gv = frames.geoms[v]
            inside &= (
                (raw_v[:, 0] > 40)
                & (raw_v[:, 0] < gv.width - 40)
                & (raw_v[:, 1] > 40)
                & (raw_v[:, 1] < gv.height - 40)
            )
            if inside.sum() < 4:
                continue
            h, _ = cv2.findHomography(raw_v[inside], raw_u[inside], 0)
            if h is None:
                continue
            pts_u, pts_v = refine_points(gray_u, gray_v, raw_u[inside], h, refine)
            if len(pts_u) < params.island_min_points:
                continue
            coherent = _coherent(frames, u, v, pts_u, pts_v, params)
            if coherent is not None:
                out.append((u, v, pts_u[coherent], pts_v[coherent]))
    return out


def _coherent(
    frames: Frames, u: str, v: str, pts_u: np.ndarray, pts_v: np.ndarray, params: AlignParams
) -> np.ndarray | None:
    """Masque des correspondances d'accord avec un décalage commun, ou `None` si trop peu le
    sont : l'écart à la position prévue suit une translation plus une petite rotation avec
    échelle (vue de l'île mal orientée), alors qu'une corrélation de textures sans rapport
    donne des décalages épars."""
    predicted = frames.to_raw(v, frames.to_master(u, pts_u))
    delta = pts_v - predicted
    rel = pts_u - pts_u.mean(axis=0)
    design = np.zeros((2 * len(rel), 4))
    design[0::2] = np.column_stack([np.ones(len(rel)), np.zeros(len(rel)), rel[:, 0], -rel[:, 1]])
    design[1::2] = np.column_stack([np.zeros(len(rel)), np.ones(len(rel)), rel[:, 1], rel[:, 0]])
    keep = np.ones(len(rel), bool)
    for _ in range(4):
        rows = np.repeat(keep, 2)
        if keep.sum() < params.island_min_points:
            return None
        sol = np.linalg.lstsq(design[rows], delta.ravel()[rows], rcond=None)[0]
        resid = np.linalg.norm((design @ sol - delta.ravel()).reshape(-1, 2), axis=1)
        keep = resid <= params.island_coherence_px
    if keep.mean() < params.island_coherence_share or keep.sum() < params.island_min_points:
        return None
    return keep


def place_island(
    job: IslandJob,
    frames: Frames,
    fixed: list[str],
    gray: GrayLoader,
    params: AlignParams,
    *,
    tick: Callable[[], None] | None = None,
) -> None:
    """Place `job` : met à jour `job.offset`, `job.new_pairs` ou `job.unplaced`.
    `frames` reçoit les positions des vues de l'île (modèle courant, translation)."""
    assert job.offset is not None
    spec = geometry.SPECS[frames.kind]

    if not job.position:
        job.position = {v: job.island_pos[v] + job.offset for v in job.views}

    def set_positions() -> None:
        for v in job.views:
            p = spec.identity.copy()
            p[list(spec.translation)] = job.position[v]
            frames.params[v] = p

    set_positions()
    images = _SmallImages(gray, params.island_coarse_scale)
    if all(images.get(v) is None for v in job.views):
        job.unplaced = Unplaced(
            job.views[0],
            UnplacedReason.NO_IMAGE,
            job.views,
            "correlation image not in the work folder",
        )
        return
    overlaps = 0
    for _ in range(params.island_coarse_passes):
        if tick is not None:
            tick()
        shifts, overlaps = coarse_shift(job, frames, fixed, images, params)
        if not shifts:
            break
        for v, shift in shifts.items():
            job.position[v] = job.position[v] + shift
        set_positions()
    job.offset = np.median(
        np.array([job.position[v] - job.island_pos[v] for v in job.views]), axis=0
    )
    if overlaps == 0:
        job.unplaced = Unplaced(
            job.views[0],
            UnplacedReason.NO_OVERLAP,
            job.views,
            "no view of the series overlaps the estimated position",
        )
        return
    if tick is not None:
        tick()
    job.new_pairs = fine_pairs(job, frames, fixed, gray, params)
    if not job.new_pairs:
        job.unplaced = Unplaced(
            job.views[0],
            UnplacedReason.NO_CORRELATION,
            job.views,
            "no reliable correspondence with the overlapping views",
        )
