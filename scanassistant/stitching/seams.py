"""Coutures : poids des vues dans un bloc de rendu et contrôle des raccords.

Poids d'une vue en un pixel (règle d'assemblage) :

    rampe(distance au bord / 300 px)² x 10 ** (2 x min(S - S_max, 0))

`S` est l'énergie de bande locale de la vue (`imaging.sharpness`, log10, mesurée sur place) et
`S_max` le maximum de `S` parmi les vues présentes au pixel. La rampe au carré fait qu'une vue à
son bord ne prend jamais le poids, même nette ; le facteur de netteté fait que la vue la plus floue
d'un recouvrement s'efface devant la plus nette. Le plan de netteté n'est jamais un poids, ni un
rapport au bruit un indice : le flou abaisse le bruit plus vite que le grain.

Tout est calculé point à point sur une grille alignée sur `REDUCTION` : un bloc donne les mêmes
valeurs qu'il soit rendu seul ou dans une bande.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from scanassistant.core.longtask import CancelToken
from scanassistant.imaging.sharpness import FLOOR_LOG, REDUCTION
from scanassistant.stitching.params import SEAM_SHARPNESS_FLOOR


@dataclass
class Patch:
    """Une vue rééchantillonnée sur une fenêtre `[y0:y1, x0:x1]` du bloc (multiples de 4)."""

    view: int
    x0: int
    y0: int
    lin: np.ndarray  # (h, w, 3) float32, lumière linéaire corrigée
    ramp: np.ndarray  # (h, w) float32 : rampe de bord, saturation, masque de pixels valides
    log_energy: np.ndarray  # (h/r, w/r) float32
    valid_share: np.ndarray  # (h/r, w/r) float32
    level: np.ndarray  # (h/r, w/r) float32 : luminance moyenne des cases
    saturated: np.ndarray | None = None  # (h/r, w/r) part de pixels saturés de chaque case
    zone: np.ndarray | None = (
        None  # (h/r, w/r) uint8 : zone 3 x 3 de la vue (0..8, ligne par ligne)
    )

    @property
    def x1(self) -> int:
        return self.x0 + self.lin.shape[1]

    @property
    def y1(self) -> int:
        return self.y0 + self.lin.shape[0]


def edge_ramp(distance: np.ndarray, edge_px: float, feather_px: float) -> np.ndarray:
    """Rampe de bord : `clip((d - edge) / feather, 1e-4, 1) ** 2`, float32."""
    ramp = np.clip((distance - edge_px) / feather_px, 1e-4, 1.0)
    return (ramp * ramp).astype(np.float32)


def sharpness_factor(log_energy: np.ndarray, best: np.ndarray, kappa: float) -> np.ndarray:
    """`10 ** (kappa * min(S - S_max, 0))`, plancher `SEAM_SHARPNESS_FLOOR`, float32."""
    f = np.power(10.0, kappa * np.minimum(log_energy - best, 0.0))
    return np.maximum(f, SEAM_SHARPNESS_FLOOR).astype(np.float32)


@dataclass
class Blend:
    rgb: np.ndarray  # (H, W, 3) float32 dans [0, 1]
    covered: np.ndarray  # (H, W) bool
    label: np.ndarray  # (H, W) uint16 : 1 + indice de la vue de plus grand poids ; 0 hors vues
    best: np.ndarray | None = None  # (H/r, W/r) float32 : S_max parmi les vues de chaque case


def blend(
    patches: list[Patch],
    shape: tuple[int, int],
    kappa: float,
    cancel: CancelToken | None = None,
) -> Blend:
    """Somme pondérée des vues du bloc ; `shape` = `(hauteur, largeur)` de la fenêtre complète.

    `cancel` est vérifié entre les vues."""
    h, w = shape
    best = np.full((h // REDUCTION, w // REDUCTION), FLOOR_LOG, np.float32)
    for p in patches:
        qy, qx = p.y0 // REDUCTION, p.x0 // REDUCTION
        region = best[qy : qy + p.log_energy.shape[0], qx : qx + p.log_energy.shape[1]]
        np.maximum(region, np.where(p.valid_share > 0, p.log_energy, FLOOR_LOG), out=region)
    acc = np.zeros((h, w, 3), np.float32)
    total = np.zeros((h, w), np.float32)
    top = np.zeros((h, w), np.float32)
    label = np.zeros((h, w), np.uint16)
    for p in patches:
        if cancel is not None:
            cancel.raise_if_cancelled()
        qy, qx = p.y0 // REDUCTION, p.x0 // REDUCTION
        ref = best[qy : qy + p.log_energy.shape[0], qx : qx + p.log_energy.shape[1]]
        factor = sharpness_factor(p.log_energy, ref, kappa)
        full = cv2.resize(factor, (p.lin.shape[1], p.lin.shape[0]), interpolation=cv2.INTER_LINEAR)
        wgt = p.ramp * full
        sl = (slice(p.y0, p.y1), slice(p.x0, p.x1))
        acc[sl] += p.lin * wgt[..., None]
        total[sl] += wgt
        win = wgt > top[sl]
        top[sl] = np.where(win, wgt, top[sl])
        label[sl] = np.where(win, np.uint16(p.view + 1), label[sl])
    covered = total > 0
    rgb = np.clip(acc / np.maximum(total, 1e-30)[..., None], 0.0, 1.0)
    rgb[~covered] = 0.0
    return Blend(rgb, covered, label, best)


# --- Contrôle des raccords (QA-10) -----------------------------------------------------------


@dataclass
class SeamAccumulator:
    """Écarts mesurés par segment de couture : `(paire, segment) -> [somme d, n, somme dS]`."""

    cells: dict[tuple[int, int, int, int], list[float]] = field(default_factory=dict)
    boundary_cells: int = 0
    flat_cells: int = 0
    sharp: dict[tuple[int, int], list[float]] = field(default_factory=dict)
    """`(vue, zone) -> [somme de S_max - S, nombre de cases]` sur les cases couvertes par au moins
    deux vues (CT-03)."""

    def merge(self, other: SeamAccumulator) -> None:
        for key, (sd, n) in other.sharp.items():
            cur = self.sharp.setdefault(key, [0.0, 0.0])
            cur[0] += sd
            cur[1] += n
        for key, (sd, n, ss) in other.cells.items():
            cur = self.cells.setdefault(key, [0.0, 0.0, 0.0])
            cur[0] += sd
            cur[1] += n
            cur[2] += ss
        self.boundary_cells += other.boundary_cells
        self.flat_cells += other.flat_cells


def _window_stats(p: Patch) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Moyenne, contraste relatif, validité de fenêtres de 5 x 5 cases (20 px pleine résolution)."""
    v = np.maximum(p.valid_share, 0.0)
    lvl = p.level
    k = (5, 5)
    sv = cv2.boxFilter(v, -1, k, borderType=cv2.BORDER_CONSTANT, normalize=False)
    s1 = cv2.boxFilter(lvl * v, -1, k, borderType=cv2.BORDER_CONSTANT, normalize=False)
    s2 = cv2.boxFilter(lvl * lvl * v, -1, k, borderType=cv2.BORDER_CONSTANT, normalize=False)
    mean = s1 / np.maximum(sv, 1e-6)
    var = np.maximum(s2 / np.maximum(sv, 1e-6) - mean * mean, 0.0)
    contrast = np.sqrt(var) / np.maximum(mean, 1e-6)
    ok = sv >= 24.5  # 25 cases entièrement valides, à une tolérance près
    if p.saturated is not None:
        sat = cv2.boxFilter(p.saturated, -1, k, borderType=cv2.BORDER_CONSTANT, normalize=False)
        ok &= sat < 0.5  # une couture dans des hautes lumières écrêtées ne se voit pas
    return mean, contrast, ok


SHARP_MIN_VALID = 0.99
"""Part valide minimale d'une case pour que son énergie compte (bord de vue exclu)."""
SHARP_MAX_SATURATED = 0.05
SHARP_MIN_LEVEL = 1e-3


def measure_sharpness(
    patches: list[Patch],
    best: np.ndarray,
    inner: tuple[int, int, int, int],
) -> dict[tuple[int, int], list[float]]:
    """Retard de netteté de chaque vue sur la vue la plus nette au même endroit, par zone.

    Pour chaque case de `inner` (`(y0, y1, x0, x1)` en pixels de la fenêtre, sans la marge) portée
    par deux vues valides au moins : `S_max - S` de chaque vue, rangé par `(vue, zone 3 x 3 de la
    vue)`. La même case, donc le même contenu : le retard ne vient que du flou, jamais de l'image.
    """
    r = REDUCTION
    y0, y1, x0, x1 = inner
    cy0, cy1, cx0, cx1 = -(-y0 // r), -(-y1 // r), -(-x0 // r), -(-x1 // r)
    shape = best.shape
    count = np.zeros(shape, np.uint8)
    usable: list[tuple[Patch, tuple[slice, slice], np.ndarray]] = []
    for p in patches:
        if p.zone is None:
            continue
        qy, qx = p.y0 // r, p.x0 // r
        h, w = p.log_energy.shape
        ys = slice(max(cy0, qy), min(cy1, qy + h, shape[0]))
        xs = slice(max(cx0, qx), min(cx1, qx + w, shape[1]))
        if ys.start >= ys.stop or xs.start >= xs.stop:
            continue
        local = (slice(ys.start - qy, ys.stop - qy), slice(xs.start - qx, xs.stop - qx))
        ok = p.valid_share[local] >= SHARP_MIN_VALID
        ok &= p.level[local] > SHARP_MIN_LEVEL
        if p.saturated is not None:
            ok &= p.saturated[local] < SHARP_MAX_SATURATED
        count[ys, xs] += ok
        usable.append((p, (ys, xs), ok))
    out: dict[tuple[int, int], list[float]] = {}
    for p, (ys, xs), ok in usable:
        qy, qx = p.y0 // r, p.x0 // r
        local = (slice(ys.start - qy, ys.stop - qy), slice(xs.start - qx, xs.stop - qx))
        sel = ok & (count[ys, xs] >= 2)
        if not sel.any():
            continue
        late = (best[ys, xs] - p.log_energy[local])[sel].astype(np.float64)
        zones = p.zone[local][sel].astype(np.int64)
        sums = np.bincount(zones, weights=late, minlength=9)
        counts = np.bincount(zones, minlength=9)
        for z in np.nonzero(counts)[0].tolist():
            cur = out.setdefault((p.view, z), [0.0, 0.0])
            cur[0] += float(sums[z])
            cur[1] += float(counts[z])
    return out


def measure_seams(
    label: np.ndarray,
    patches: list[Patch],
    inner: tuple[int, int, int, int],
    flat_max: float,
    segment_px: int,
    origin: tuple[int, int],
    cancel: CancelToken | None = None,
) -> SeamAccumulator:
    """Écart de niveau et de netteté de part et d'autre des frontières de vues, en contenu plat.

    `label` : étiquettes du bloc complet ; `inner` : `(y0, y1, x0, x1)` de la partie à compter
    (le bloc sans sa marge) ; `origin` : coordonnées maîtres du coin du bloc complet, pour
    découper les segments sur une grille globale. Pour chaque case de frontière, les deux vues
    voisines sont comparées au même endroit : le rapport de leurs niveaux est le saut visible
    à la couture, hors de tout contenu puisque c'est le même.
    """
    acc = SeamAccumulator()
    by_view = {p.view: p for p in patches}
    stats = {v: _window_stats(p) for v, p in by_view.items()}
    y0, y1, x0, x1 = inner
    pairs: dict[tuple[int, int], list[np.ndarray]] = {}
    for axis in (1, 0):
        if axis == 1:
            left, right = label[y0:y1, x0 : x1 - 1], label[y0:y1, x0 + 1 : x1]
        else:
            left, right = label[y0 : y1 - 1, x0:x1], label[y0 + 1 : y1, x0:x1]
        edge = (left != right) & (left > 0) & (right > 0)
        ys, xs = np.nonzero(edge)
        if len(ys) == 0:
            continue
        la, lb = left[ys, xs].astype(np.int64) - 1, right[ys, xs].astype(np.int64) - 1
        lo, hi = np.minimum(la, lb), np.maximum(la, lb)
        key = lo * 65536 + hi
        for kk in np.unique(key):
            sel = key == kk
            pairs.setdefault((int(kk) // 65536, int(kk) % 65536), []).append(
                np.column_stack([ys[sel] + y0, xs[sel] + x0])
            )
    for (va, vb), chunks in pairs.items():
        if cancel is not None:
            cancel.raise_if_cancelled()
        pa, pb = by_view.get(va), by_view.get(vb)
        if pa is None or pb is None:
            continue
        pos = np.concatenate(chunks)
        cells = np.unique(pos // REDUCTION, axis=0)
        acc.boundary_cells += len(cells)
        ma, ca, oka = stats[va]
        mb, cb, okb = stats[vb]
        qa = cells - [pa.y0 // REDUCTION, pa.x0 // REDUCTION]
        qb = cells - [pb.y0 // REDUCTION, pb.x0 // REDUCTION]
        inside = (
            (qa[:, 0] >= 0)
            & (qa[:, 0] < ma.shape[0])
            & (qa[:, 1] >= 0)
            & (qa[:, 1] < ma.shape[1])
            & (qb[:, 0] >= 0)
            & (qb[:, 0] < mb.shape[0])
            & (qb[:, 1] >= 0)
            & (qb[:, 1] < mb.shape[1])
        )
        qa, qb, cells = qa[inside], qb[inside], cells[inside]
        if len(cells) == 0:
            continue
        ia, ib = (qa[:, 0], qa[:, 1]), (qb[:, 0], qb[:, 1])
        flat = (
            oka[ia]
            & okb[ib]
            & (ca[ia] <= flat_max)
            & (cb[ib] <= flat_max)
            & (ma[ia] > 1e-3)
            & (mb[ib] > 1e-3)
        )
        if not flat.any():
            continue
        acc.flat_cells += int(flat.sum())
        d = np.log(ma[ia][flat] / mb[ib][flat])
        ds = (pa.log_energy[ia][flat] - pb.log_energy[ib][flat]).astype(np.float64)
        gy = (cells[flat, 0] * REDUCTION + origin[1]) // segment_px
        gx = (cells[flat, 1] * REDUCTION + origin[0]) // segment_px
        key = gy.astype(np.int64) * (1 << 31) + gx.astype(np.int64)
        uniq, inv = np.unique(key, return_inverse=True)
        sum_d = np.bincount(inv, weights=d, minlength=len(uniq))
        sum_s = np.bincount(inv, weights=ds, minlength=len(uniq))
        count = np.bincount(inv, minlength=len(uniq))
        for u, sd, ss, n in zip(
            uniq.tolist(), sum_d.tolist(), sum_s.tolist(), count.tolist(), strict=True
        ):
            cur = acc.cells.setdefault((va, vb, u >> 31, u & ((1 << 31) - 1)), [0.0, 0.0, 0.0])
            cur[0] += sd
            cur[1] += n
            cur[2] += ss
    return acc


MAX_PAIRS_OVER = 300


@dataclass(frozen=True)
class SeamQuality:
    """Résumé des écarts aux coutures (contenu plat seulement)."""

    segments: int
    pairs: int
    flat_share: float
    segment_median_pct: float
    segment_p95_pct: float
    pair_median_pct: float
    pair_p95_pct: float
    pair_max_pct: float
    pairs_over_half_pct: int
    sharpness_step_median: float  # |S_a - S_b| médian entre les deux côtés (log10 d'énergie)
    sharpness_step_p95: float
    worst_pairs: tuple[tuple[int, int, float], ...] = ()  # (vue a, vue b, écart en %)
    pairs_over: tuple[
        tuple[int, int, float], ...
    ] = ()  # paires au-delà de 0,5 %, les pires d'abord


def summarise(acc: SeamAccumulator, min_cells: int = 5) -> SeamQuality:
    """Résumé par segment puis par paire ; un segment de moins de `min_cells` cases plates est
    écarté (estimation trop bruitée)."""
    seg_pct: list[float] = []
    seg_ds: list[float] = []
    per_pair: dict[tuple[int, int], list[float]] = {}
    for (va, vb, _, _), (sd, n, ss) in acc.cells.items():
        if n < min_cells:
            continue
        mean_d = sd / n
        seg_pct.append(100.0 * abs(np.exp(mean_d) - 1.0))
        seg_ds.append(abs(ss / n))
        per_pair.setdefault((va, vb), []).append(mean_d)
    if not seg_pct:
        return SeamQuality(0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0.0, 0.0)
    pair_pct = {k: 100.0 * abs(np.exp(float(np.mean(v))) - 1.0) for k, v in per_pair.items()}
    vals = np.array(list(pair_pct.values()))
    worst = sorted(pair_pct.items(), key=lambda kv: -kv[1])[:10]
    return SeamQuality(
        segments=len(seg_pct),
        pairs=len(pair_pct),
        flat_share=acc.flat_cells / max(acc.boundary_cells, 1),
        segment_median_pct=float(np.median(seg_pct)),
        segment_p95_pct=float(np.percentile(seg_pct, 95)),
        pair_median_pct=float(np.median(vals)),
        pair_p95_pct=float(np.percentile(vals, 95)),
        pair_max_pct=float(vals.max()),
        pairs_over_half_pct=int((vals > 0.5).sum()),
        sharpness_step_median=float(np.median(seg_ds)),
        sharpness_step_p95=float(np.percentile(seg_ds, 95)),
        worst_pairs=tuple((a, b, float(p)) for (a, b), p in worst),
        pairs_over=tuple(
            (a, b, float(p))
            for (a, b), p in sorted(pair_pct.items(), key=lambda kv: -kv[1])
            if p > 0.5
        )[:MAX_PAIRS_OVER],
    )
