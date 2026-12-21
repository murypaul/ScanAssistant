"""Photométrie de la série : gain de chaque vue et vignetage de l'objectif, par canal.

Estimés en lumière linéaire (balance des blancs fixe, niveau noir retiré par le développement)
sur les recouvrements : une grille régulière de points de l'image maître, chacun lu dans toutes
les vues qui le portent (moyenne de 5 x 5 pixels d'une version au quart, à 60 px au moins du
bord de vue).
Pour deux vues a et b au même point :
`log(La / Lb) = (g_a - g_b) + v2 (ra² - rb²) + v4 (ra⁴ - rb⁴)`,
`r` étant la distance au centre de la vue en demi-diagonales. Les gains et les deux coefficients
du vignetage (partagés par toutes les vues) sortent d'un seul moindres carrés robuste (Huber) par
canal ; la vue de référence (la plus proche du centre de la mosaïque) a un gain de 1.

Les corrections sont appliquées au rendu et déclarées au résultat. L'inégalité de la source
lumineuse attachée à l'objet n'est pas corrigée : elle se confond avec les gains (dans la mesure
où elle varie d'une vue à l'autre) et le vignetage (à symétrie radiale).

Une vue de champ (surface uniforme, même objectif et ouverture) sert à contrôler ou, sur demande,
à remplacer le vignetage estimé ; saturée, elle est écartée et signalée.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import cv2
import numpy as np

from scanassistant.core.longtask import CancelToken
from scanassistant.stitching import geometry
from scanassistant.stitching.params import RenderParams

QUARTER = 4
LUMA = np.array([0.2126, 0.7152, 0.0722], np.float32)
HUBER_ITERATIONS = 4


@dataclass(frozen=True)
class ViewPose:
    """Ce que la photométrie et le rendu savent de la géométrie d'une vue."""

    view_id: str
    width: int
    height: int
    h_inv: np.ndarray  # maître -> idéal centré
    bbox: tuple[float, float, float, float]  # emprise dans l'image maître

    @property
    def radius(self) -> float:
        """Demi-diagonale : unité des rayons du vignetage."""
        return float(np.hypot(self.width / 2.0, self.height / 2.0))

    @property
    def center(self) -> tuple[float, float]:
        return (self.width / 2.0 - 0.5, self.height / 2.0 - 0.5)


def radius2(pose: ViewPose, mx: np.ndarray, my: np.ndarray) -> np.ndarray:
    """Carré du rayon réduit (demi-diagonales) de pixels capturés."""
    cx, cy = pose.center
    rd = pose.radius
    return ((mx - cx) ** 2 + (my - cy) ** 2) / (rd * rd)


@dataclass
class Samples:
    point: np.ndarray
    view: np.ndarray
    value: np.ndarray  # (N, 3)
    r2: np.ndarray


@dataclass(frozen=True)
class FieldViewReport:
    view_id: str
    used: bool
    reason: str
    saturated_share: float
    vignetting: tuple[tuple[float, float], ...] = ()  # (v2, v4) par canal
    corner_pct: tuple[float, ...] = ()
    mean_difference_pct: float | None = None
    """Écart moyen entre le vignetage de la vue de champ et l'estimé, à r = 0,5 et 1 (en %)."""


@dataclass(frozen=True)
class PhotometryFit:
    gains: np.ndarray  # (n, 3), 1 = vue de référence
    vignetting: np.ndarray  # (3, 2) : v2, v4 de `exp(v2 r² + v4 r⁴)` par canal
    n_samples: np.ndarray  # (n,) points lus par vue
    n_pairs: int
    reference: int
    before_median_pct: float
    after_median_pct: float
    pair_median_pct: float  # médiane des écarts moyens par paire (QA-10, estimation)
    pair_p95_pct: float
    pair_max_pct: float
    pairs_over_half_pct: int
    pair_count: int
    corner_pct: tuple[float, ...] = ()
    unconnected: tuple[int, ...] = ()
    field_view: FieldViewReport | None = None
    warnings: list[str] = field(default_factory=list)


def correction(
    pose: ViewPose, gains: np.ndarray, vignetting: np.ndarray, mx: np.ndarray, my: np.ndarray
) -> np.ndarray:
    """Diviseur `(h, w, 3)` float32 : gain du canal fois `exp(v2 r² + v4 r⁴)`."""
    r2 = radius2(pose, mx, my).astype(np.float32)
    out = np.empty(mx.shape + (3,), np.float32)
    for c in range(3):
        out[..., c] = np.exp(vignetting[c, 0] * r2 + vignetting[c, 1] * r2 * r2) * gains[c]
    return out


# --- Échantillonnage -------------------------------------------------------------------------


def sample_overlaps(
    poses: list[ViewPose],
    b: float,
    canvas: tuple[int, int],
    quarter: Callable[[int], np.ndarray],
    params: RenderParams,
    cancel: CancelToken | None = None,
) -> Samples:
    """Points de la grille portés par au moins deux vues, avec les valeurs lues dans chacune."""
    step, margin = params.photo_step_px, params.photo_margin_px
    xs = np.arange(0, canvas[0], step, dtype=np.float64)
    ys = np.arange(0, canvas[1], step, dtype=np.float64)
    gx, gy = np.meshgrid(xs, ys)
    n_cols = len(xs)
    pts: list[np.ndarray] = []
    views: list[np.ndarray] = []
    vals: list[np.ndarray] = []
    r2s: list[np.ndarray] = []
    for k, pose in enumerate(poses):
        if cancel is not None:
            cancel.raise_if_cancelled()
        x0, y0, x1, y1 = pose.bbox
        c0, c1 = max(int(np.ceil(x0 / step)), 0), min(int(np.floor(x1 / step)), n_cols - 1)
        r0, r1 = max(int(np.ceil(y0 / step)), 0), min(int(np.floor(y1 / step)), len(ys) - 1)
        if c1 < c0 or r1 < r0:
            continue
        sx = gx[r0 : r1 + 1, c0 : c1 + 1].ravel()
        sy = gy[r0 : r1 + 1, c0 : c1 + 1].ravel()
        pid = (np.arange(r0, r1 + 1)[:, None] * n_cols + np.arange(c0, c1 + 1)[None, :]).ravel()
        with np.errstate(all="ignore"):
            mx, my = geometry.captured_coordinates(pose.h_inv, pose.width, pose.height, b, sx, sy)
        keep = (
            (mx >= margin)
            & (mx <= pose.width - 1 - margin)
            & (my >= margin)
            & (my <= pose.height - 1 - margin)
            & np.isfinite(mx)
        )
        if not keep.any():
            continue
        mx, my, pid = mx[keep], my[keep], pid[keep]
        q = quarter(k).astype(np.float32) / 65535.0
        mean5 = cv2.boxFilter(q, -1, (5, 5), borderType=cv2.BORDER_REPLICATE)
        luma = q @ LUMA
        m_l = cv2.boxFilter(luma, -1, (5, 5), borderType=cv2.BORDER_REPLICATE)
        v_l = cv2.boxFilter(luma * luma, -1, (5, 5), borderType=cv2.BORDER_REPLICATE) - m_l**2
        contrast = np.sqrt(np.maximum(v_l, 0.0)) / np.maximum(m_l, 1e-6)
        peak = cv2.dilate(q.max(axis=2), np.ones((9, 9), np.uint8))
        cmx = ((mx + 0.5) / QUARTER - 0.5).astype(np.float32)[None, :]
        cmy = ((my + 0.5) / QUARTER - 0.5).astype(np.float32)[None, :]
        pack = np.dstack([mean5, contrast, peak]).astype(np.float32)
        got = cv2.remap(pack, cmx, cmy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)[0]
        good = (
            (got[:, :3].min(axis=1) >= params.photo_dark_min)
            & (got[:, 4] <= params.photo_sat_max)
            & (got[:, 3] <= params.photo_flat_max)
        )
        pts.append(pid[good])
        views.append(np.full(int(good.sum()), k, np.int32))
        vals.append(got[good, :3])
        r2s.append(radius2(pose, mx[good], my[good]).astype(np.float32))
    if not pts:
        z = np.zeros(0)
        return Samples(z.astype(np.int64), z.astype(np.int32), np.zeros((0, 3), np.float32), z)
    return Samples(
        np.concatenate(pts).astype(np.int64),
        np.concatenate(views),
        np.concatenate(vals),
        np.concatenate(r2s),
    )


def _pairs(samples: Samples) -> tuple[np.ndarray, np.ndarray]:
    """Indices `(i, j)` des échantillons qui partagent un point (une paire par couple de vues)."""
    order = np.argsort(samples.point, kind="stable")
    pt = samples.point[order]
    left: list[np.ndarray] = []
    right: list[np.ndarray] = []
    delta = 1
    while True:
        same = pt[delta:] == pt[:-delta] if len(pt) > delta else np.zeros(0, bool)
        if not same.any():
            break
        i = np.nonzero(same)[0]
        left.append(order[i])
        right.append(order[i + delta])
        delta += 1
    if not left:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    return np.concatenate(left), np.concatenate(right)


# --- Moindres carrés -------------------------------------------------------------------------


def _normal(
    ia: np.ndarray,
    ib: np.ndarray,
    d2: np.ndarray,
    d4: np.ndarray,
    y: np.ndarray,
    w: np.ndarray,
    n: int,
    with_vignetting: bool,
) -> tuple[np.ndarray, np.ndarray]:
    m = n + (2 if with_vignetting else 0)
    idx = [ia, ib]
    val = [np.ones_like(d2), -np.ones_like(d2)]
    if with_vignetting:
        idx += [np.full_like(ia, n), np.full_like(ia, n + 1)]
        val += [d2, d4]
    big = np.zeros(m * m)
    rhs = np.zeros(m)
    for i in range(len(idx)):
        rhs += np.bincount(idx[i], weights=w * val[i] * y, minlength=m)
        for j in range(len(idx)):
            big += np.bincount(idx[i] * m + idx[j], weights=w * val[i] * val[j], minlength=m * m)
    return big.reshape(m, m), rhs


def _solve_channel(
    ia: np.ndarray,
    ib: np.ndarray,
    d2: np.ndarray,
    d4: np.ndarray,
    y: np.ndarray,
    n: int,
    fixed: tuple[float, float] | None,
    huber: float,
) -> tuple[np.ndarray, tuple[float, float]]:
    """Gains (log) et vignetage d'un canal ; `fixed` : vignetage imposé (vue de champ)."""
    with_vig = fixed is None
    target = y if with_vig else y - fixed[0] * d2 - fixed[1] * d4  # type: ignore[index]
    w = np.ones_like(y)
    sol = np.zeros(n + (2 if with_vig else 0))
    for _ in range(HUBER_ITERATIONS):
        big, rhs = _normal(ia, ib, d2, d4, target, w, n, with_vig)
        ridge = 1e-6 * max(float(np.mean(np.diag(big)[:n])), 1.0)
        big[np.arange(n), np.arange(n)] += ridge
        sol = np.linalg.solve(big, rhs)
        pred = sol[ia] - sol[ib]
        if with_vig:
            pred = pred + sol[n] * d2 + sol[n + 1] * d4
        res = np.abs(target - pred)
        w = np.where(res <= huber, 1.0, huber / np.maximum(res, 1e-12))
    vig = (float(sol[n]), float(sol[n + 1])) if with_vig else fixed  # type: ignore[assignment]
    return sol[:n], vig


def _pct(v: float) -> float:
    return float(100.0 * (np.exp(v) - 1.0))


def fit(
    samples: Samples,
    n_views: int,
    reference: int,
    params: RenderParams,
    fixed_vignetting: np.ndarray | None = None,
) -> PhotometryFit:
    ia_all, ib_all = _pairs(samples)
    warnings: list[str] = []
    counts = np.bincount(samples.view, minlength=n_views)
    if len(ia_all) < 10:
        warnings.append("too few overlap samples for the photometry: no correction applied")
        return PhotometryFit(
            np.ones((n_views, 3)),
            np.zeros((3, 2)),
            counts,
            0,
            reference,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0,
            0,
            (0.0, 0.0, 0.0),
            tuple(range(n_views)),
            None,
            warnings,
        )
    ia, ib = samples.view[ia_all].astype(np.int64), samples.view[ib_all].astype(np.int64)
    d2 = (samples.r2[ia_all] - samples.r2[ib_all]).astype(np.float64)
    d4 = (samples.r2[ia_all] ** 2 - samples.r2[ib_all] ** 2).astype(np.float64)
    gains = np.ones((n_views, 3))
    vig = np.zeros((3, 2))
    before: list[np.ndarray] = []
    after: list[np.ndarray] = []
    pair_key = np.minimum(ia, ib) * n_views + np.maximum(ia, ib)
    pair_mean = np.zeros((3, 0))
    uniq, inv = np.unique(pair_key, return_inverse=True)
    pair_acc = np.zeros((3, len(uniq)))
    for c in range(3):
        y = np.log(samples.value[ia_all, c].astype(np.float64)) - np.log(
            samples.value[ib_all, c].astype(np.float64)
        )
        fixed = None if fixed_vignetting is None else tuple(fixed_vignetting[c])
        g, v = _solve_channel(ia, ib, d2, d4, y, n_views, fixed, params.photo_huber)  # type: ignore[arg-type]
        g = g - g[reference]
        vig[c] = v
        gains[:, c] = np.exp(g)
        res = y - (g[ia] - g[ib] + v[0] * d2 + v[1] * d4)
        before.append(np.abs(y))
        after.append(np.abs(res))
        sign = np.where(ia < ib, 1.0, -1.0)
        pair_acc[c] = np.bincount(inv, weights=res * sign, minlength=len(uniq)) / np.maximum(
            np.bincount(inv, minlength=len(uniq)), 1
        )
    del pair_mean
    pair_pct = 100.0 * np.abs(np.exp(pair_acc.mean(axis=0)) - 1.0)
    connected = counts > 0
    unconnected = tuple(int(i) for i in np.nonzero(~connected)[0])
    if unconnected:
        warnings.append(f"{len(unconnected)} view(s) without overlap samples: gain left at 1")
    corner = tuple(_pct(float(vig[c, 0] + vig[c, 1])) for c in range(3))
    return PhotometryFit(
        gains=gains,
        vignetting=vig,
        n_samples=counts,
        n_pairs=int(len(ia)),
        reference=reference,
        before_median_pct=_pct(float(np.median(np.concatenate(before)))),
        after_median_pct=_pct(float(np.median(np.concatenate(after)))),
        pair_median_pct=float(np.median(pair_pct)),
        pair_p95_pct=float(np.percentile(pair_pct, 95)),
        pair_max_pct=float(pair_pct.max()),
        pairs_over_half_pct=int((pair_pct > 0.5).sum()),
        pair_count=int(len(uniq)),
        corner_pct=corner,
        unconnected=unconnected,
        warnings=warnings,
    )


# --- Vue de champ ----------------------------------------------------------------------------


def field_view_vignetting(
    quarter: np.ndarray, width: int, height: int, params: RenderParams, view_id: str
) -> tuple[FieldViewReport, np.ndarray | None]:
    """Vignetage d'une vue de champ, ou `None` et la raison si elle est écartée (saturée)."""
    q = quarter.astype(np.float32) / 65535.0
    saturated = float((q.max(axis=2) >= params.clip_level).mean())
    if saturated > params.field_saturated_max:
        report = FieldViewReport(view_id, False, f"saturated at {100 * saturated:.3f} %", saturated)
        return report, None
    h4, w4 = q.shape[:2]
    yy, xx = np.mgrid[0:h4, 0:w4].astype(np.float64)
    mx, my = (xx + 0.5) * QUARTER - 0.5, (yy + 0.5) * QUARTER - 0.5
    pose = ViewPose(view_id, width, height, np.eye(3), (0, 0, width, height))
    r2 = radius2(pose, mx, my).ravel()
    bins = np.minimum((r2 * 40).astype(int), 39)
    count = np.bincount(bins, minlength=40)
    centers = (np.arange(40) + 0.5) / 40.0
    vig = np.zeros((3, 2))
    for c in range(3):
        prof = np.bincount(bins, weights=q[..., c].ravel(), minlength=40) / np.maximum(count, 1)
        sel = count > 50
        a = np.column_stack([np.ones(sel.sum()), centers[sel], centers[sel] ** 2])
        sol = np.linalg.lstsq(a, np.log(np.maximum(prof[sel], 1e-6)), rcond=None)[0]
        vig[c] = sol[1], sol[2]
    corner = tuple(_pct(float(vig[c, 0] + vig[c, 1])) for c in range(3))
    report = FieldViewReport(
        view_id, True, "used", saturated, tuple((float(a), float(b)) for a, b in vig), corner
    )
    return report, vig


def compare_vignetting(estimated: np.ndarray, field_vig: np.ndarray) -> float:
    """Écart moyen (en %) entre deux vignetages, à r = 0,5 et r = 1 sur les trois canaux."""
    out = []
    for r2 in (0.25, 1.0):
        e = estimated[:, 0] * r2 + estimated[:, 1] * r2 * r2
        f = field_vig[:, 0] * r2 + field_vig[:, 1] * r2 * r2
        out.extend(100.0 * (np.exp(e - f) - 1.0))
    return float(np.mean(np.abs(out)))
