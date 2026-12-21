"""Photométrie de la série : gain de chaque vue et vignetage de l'objectif, par canal.

Estimés en lumière linéaire (balance des blancs fixe, niveau noir retiré par le développement)
sur les recouvrements : une grille régulière de points de l'image maître, chacun lu dans toutes
les vues qui le portent (moyenne de 5 x 5 pixels d'une version au quart, à 60 px au moins du
bord de vue).
Pour deux vues a et b au même point :
`log(La / Lb) = (g_a - g_b) + sum_j v_j (ra^2j - rb^2j)`, j = 1..k (k = 3 par défaut : r², r⁴, r⁶),
`r` étant la distance au centre de la vue en demi-diagonales. Les gains et les k coefficients
du vignetage (partagés par toutes les vues) sortent d'un seul moindres carrés robuste (Huber) par
canal ; la vue de référence (la plus proche du centre de la mosaïque) a un gain de 1.

L'écart restant est rapporté par paire de vues sans moyenne signée qui annule les signes : moyenne
des |résidus| (`pair_median_pct`) et, par extrémité du recouvrement, écart du côté le plus
éloigné (`pair_end_median_pct`).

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
MIN_END_SAMPLES = 8
"""Échantillons d'une paire en dessous desquels ses extrémités ne se distinguent pas."""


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
    x: np.ndarray | None = None  # position dans l'image maître (pour les extrémités d'une paire)
    y: np.ndarray | None = None


@dataclass(frozen=True)
class FieldViewReport:
    view_id: str
    used: bool
    reason: str
    saturated_share: float
    vignetting: tuple[tuple[float, ...], ...] = ()  # (v2, v4, v6...) par canal
    corner_pct: tuple[float, ...] = ()
    mean_difference_pct: float | None = None
    """Écart moyen entre le vignetage de la vue de champ et l'estimé, à r = 0,5 et 1 (en %)."""


@dataclass(frozen=True)
class PhotometryFit:
    gains: np.ndarray  # (n, 3), 1 = vue de référence
    vignetting: np.ndarray  # (3, k) : v2, v4, v6... de `exp(v2 r² + v4 r⁴ + ...)` par canal
    n_samples: np.ndarray  # (n,) points lus par vue
    n_pairs: int
    reference: int
    before_median_pct: float
    after_median_pct: float
    pair_median_pct: float  # médiane, par paire, de la moyenne des |résidus| (estimation)
    pair_p95_pct: float
    pair_max_pct: float
    pairs_over_half_pct: int
    pair_count: int
    corner_pct: tuple[float, ...] = ()
    pair_end_median_pct: float = 0.0  # médiane, par paire, de l'écart à l'extrémité la plus écartée
    pair_end_p95_pct: float = 0.0
    pair_signed_median_pct: float = 0.0  # ancienne mesure (moyenne signée), pour comparaison
    unconnected: tuple[int, ...] = ()
    field_view: FieldViewReport | None = None
    warnings: list[str] = field(default_factory=list)


def correction(
    pose: ViewPose, gains: np.ndarray, vignetting: np.ndarray, mx: np.ndarray, my: np.ndarray
) -> np.ndarray:
    """Diviseur `(h, w, 3)` float32 : gain du canal fois `exp(v2 r² + v4 r⁴ + ...)`."""
    r2 = radius2(pose, mx, my).astype(np.float32)
    powers = [r2]
    for _ in range(vignetting.shape[1] - 1):
        powers.append(powers[-1] * r2)
    out = np.empty(mx.shape + (3,), np.float32)
    for c in range(3):
        poly = np.zeros_like(r2)
        for j, p in enumerate(powers):
            poly += np.float32(vignetting[c, j]) * p
        out[..., c] = np.exp(poly) * gains[c]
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
    pxs: list[np.ndarray] = []
    pys: list[np.ndarray] = []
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
        sx, sy = sx[keep], sy[keep]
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
        pxs.append(sx[good].astype(np.float32))
        pys.append(sy[good].astype(np.float32))
    if not pts:
        z = np.zeros(0)
        return Samples(z.astype(np.int64), z.astype(np.int32), np.zeros((0, 3), np.float32), z)
    return Samples(
        np.concatenate(pts).astype(np.int64),
        np.concatenate(views),
        np.concatenate(vals),
        np.concatenate(r2s),
        np.concatenate(pxs),
        np.concatenate(pys),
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
    d: np.ndarray,
    y: np.ndarray,
    w: np.ndarray,
    n: int,
    with_vignetting: bool,
) -> tuple[np.ndarray, np.ndarray]:
    """Équations normales des gains et, si demandé, des `k = len(d)` termes du vignetage."""
    k = len(d) if with_vignetting else 0
    m = n + k
    idx = [ia, ib]
    val = [np.ones_like(y), -np.ones_like(y)]
    for j in range(k):
        idx.append(np.full_like(ia, n + j))
        val.append(d[j])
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
    d: np.ndarray,
    y: np.ndarray,
    n: int,
    fixed: np.ndarray | None,
    huber: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Gains (log) et vignetage `(k,)` d'un canal ; `fixed` : vignetage imposé (vue de champ)."""
    k = len(d)
    with_vig = fixed is None
    target = y if fixed is None else y - fixed @ d
    w = np.ones_like(y)
    sol = np.zeros(n + (k if with_vig else 0))
    for _ in range(HUBER_ITERATIONS):
        big, rhs = _normal(ia, ib, d, target, w, n, with_vig)
        ridge = 1e-6 * max(float(np.mean(np.diag(big)[:n])), 1.0)
        big[np.arange(n), np.arange(n)] += ridge
        sol = np.linalg.solve(big, rhs)
        pred = sol[ia] - sol[ib]
        if with_vig:
            pred = pred + sol[n:] @ d
        res = np.abs(target - pred)
        w = np.where(res <= huber, 1.0, huber / np.maximum(res, 1e-12))
    vig = sol[n:].copy() if with_vig else np.asarray(fixed, np.float64)
    return sol[:n], vig


def _pct(v: float) -> float:
    return float(100.0 * (np.exp(v) - 1.0))


def _pair_gaps(
    inv: np.ndarray, residual: np.ndarray, x: np.ndarray | None, y: np.ndarray | None, n_pairs: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Écarts restants par paire, en %, sans moyenne signée qui annule les signes :
    `(moyenne des |résidus|, extrémité la plus écartée, moyenne signée)`.

    `residual` : `(3, N)` résidus log par canal, `inv` : paire de chaque échantillon. Extrémités :
    le long de l'axe principal des points de la paire (l'axe de la couture), moyenne signée des
    résidus du quart de chaque bout, valeur absolue, canaux moyennés ; le plus grand des deux
    bouts. Une paire de moins de `MIN_END_SAMPLES` échantillons garde sa moyenne signée.
    """
    count = np.maximum(np.bincount(inv, minlength=n_pairs), 1)
    absolute = np.abs(residual).mean(axis=0)
    mean_abs = np.bincount(inv, weights=absolute, minlength=n_pairs) / count
    sign = residual.mean(axis=0)
    signed = np.abs(np.bincount(inv, weights=sign, minlength=n_pairs) / count)
    ends = signed.copy()
    if x is not None and y is not None:
        order = np.argsort(inv, kind="stable")
        bounds = np.searchsorted(inv[order], np.arange(n_pairs + 1))
        for q in range(n_pairs):
            sel = order[bounds[q] : bounds[q + 1]]
            if len(sel) < MIN_END_SAMPLES:
                continue
            pts = np.column_stack([x[sel], y[sel]]).astype(np.float64)
            pts -= pts.mean(axis=0)
            _, vecs = np.linalg.eigh(pts.T @ pts)
            along = pts @ vecs[:, -1]
            rank = np.argsort(along, kind="stable")
            quarter = max(len(sel) // 4, 1)
            end_values = [
                np.abs(residual[:, sel[rank[part]]].mean(axis=1)).mean()
                for part in (slice(0, quarter), slice(len(sel) - quarter, len(sel)))
            ]
            ends[q] = max(end_values)
    to_pct = lambda v: 100.0 * (np.exp(v) - 1.0)  # noqa: E731
    return to_pct(mean_abs), to_pct(ends), to_pct(signed)


def fit(
    samples: Samples,
    n_views: int,
    reference: int,
    params: RenderParams,
    fixed_vignetting: np.ndarray | None = None,
) -> PhotometryFit:
    k = params.photo_vignetting_terms
    ia_all, ib_all = _pairs(samples)
    warnings: list[str] = []
    counts = np.bincount(samples.view, minlength=n_views)
    if len(ia_all) < 10:
        warnings.append("too few overlap samples for the photometry: no correction applied")
        return PhotometryFit(
            gains=np.ones((n_views, 3)),
            vignetting=np.zeros((3, k)),
            n_samples=counts,
            n_pairs=0,
            reference=reference,
            before_median_pct=0.0,
            after_median_pct=0.0,
            pair_median_pct=0.0,
            pair_p95_pct=0.0,
            pair_max_pct=0.0,
            pairs_over_half_pct=0,
            pair_count=0,
            corner_pct=(0.0, 0.0, 0.0),
            unconnected=tuple(range(n_views)),
            warnings=warnings,
        )
    ia, ib = samples.view[ia_all].astype(np.int64), samples.view[ib_all].astype(np.int64)
    r2a = samples.r2[ia_all].astype(np.float64)
    r2b = samples.r2[ib_all].astype(np.float64)
    d = np.stack([r2a ** (j + 1) - r2b ** (j + 1) for j in range(k)])
    gains = np.ones((n_views, 3))
    vig = np.zeros((3, k))
    before: list[np.ndarray] = []
    after: list[np.ndarray] = []
    residuals = np.zeros((3, len(ia)))
    pair_key = np.minimum(ia, ib) * n_views + np.maximum(ia, ib)
    uniq, inv = np.unique(pair_key, return_inverse=True)
    sign = np.where(ia < ib, 1.0, -1.0)
    for c in range(3):
        y = np.log(samples.value[ia_all, c].astype(np.float64)) - np.log(
            samples.value[ib_all, c].astype(np.float64)
        )
        fixed = None if fixed_vignetting is None else np.asarray(fixed_vignetting[c], np.float64)
        g, v = _solve_channel(ia, ib, d, y, n_views, fixed, params.photo_huber)
        g = g - g[reference]
        vig[c] = v
        gains[:, c] = np.exp(g)
        res = y - (g[ia] - g[ib] + v @ d)
        before.append(np.abs(y))
        after.append(np.abs(res))
        residuals[c] = res * sign
    sx = None if samples.x is None else samples.x[ia_all]
    sy = None if samples.y is None else samples.y[ia_all]
    pair_abs, pair_end, pair_signed = _pair_gaps(inv, residuals, sx, sy, len(uniq))
    connected = counts > 0
    unconnected = tuple(int(i) for i in np.nonzero(~connected)[0])
    if unconnected:
        warnings.append(f"{len(unconnected)} view(s) without overlap samples: gain left at 1")
    corner = tuple(_pct(float(vig[c].sum())) for c in range(3))
    return PhotometryFit(
        gains=gains,
        vignetting=vig,
        n_samples=counts,
        n_pairs=int(len(ia)),
        reference=reference,
        before_median_pct=_pct(float(np.median(np.concatenate(before)))),
        after_median_pct=_pct(float(np.median(np.concatenate(after)))),
        pair_median_pct=float(np.median(pair_abs)),
        pair_p95_pct=float(np.percentile(pair_abs, 95)),
        pair_max_pct=float(pair_abs.max()),
        pairs_over_half_pct=int((pair_abs > 0.5).sum()),
        pair_count=int(len(uniq)),
        corner_pct=corner,
        pair_end_median_pct=float(np.median(pair_end)),
        pair_end_p95_pct=float(np.percentile(pair_end, 95)),
        pair_signed_median_pct=float(np.median(pair_signed)),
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
    k = params.photo_vignetting_terms
    vig = np.zeros((3, k))
    for c in range(3):
        prof = np.bincount(bins, weights=q[..., c].ravel(), minlength=40) / np.maximum(count, 1)
        sel = count > 50
        a = np.column_stack([np.ones(sel.sum())] + [centers[sel] ** (j + 1) for j in range(k)])
        sol = np.linalg.lstsq(a, np.log(np.maximum(prof[sel], 1e-6)), rcond=None)[0]
        vig[c] = sol[1:]
    corner = tuple(_pct(float(vig[c].sum())) for c in range(3))
    report = FieldViewReport(
        view_id, True, "used", saturated, tuple(tuple(float(a) for a in row) for row in vig), corner
    )
    return report, vig


def compare_vignetting(estimated: np.ndarray, field_vig: np.ndarray) -> float:
    """Écart moyen (en %) entre deux vignetages, à r = 0,5 et r = 1 sur les trois canaux."""
    k = min(estimated.shape[1], field_vig.shape[1])
    out = []
    for r2 in (0.25, 1.0):
        powers = np.array([r2 ** (j + 1) for j in range(k)])
        out.extend(100.0 * (np.exp(estimated[:, :k] @ powers - field_vig[:, :k] @ powers) - 1.0))
    return float(np.mean(np.abs(out)))
