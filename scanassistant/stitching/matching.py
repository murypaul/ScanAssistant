"""Appariement : présélection sur vignettes, correspondances, RANSAC, plausibilité, affinage.

Une paire n'est retenue que si l'homographie trouvée est plausible pour une
série prise appareil fixe devant un objet plan : échelle proche de 1, presque
pas de perspective. Les fausses paires de 26 à 261 correspondances de l'essai
réel 1 passaient un simple seuil de nombre.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from scanassistant.stitching.features import load_features, load_thumb_features
from scanassistant.stitching.model import PairMatch, PairVerdict
from scanassistant.stitching.params import MATCH_FIELDS, PRESELECT_FIELDS, AnalysisParams
from scanassistant.utils.cv_threads import opencv_threads
from scanassistant.utils.workcache import WorkCache, content_key


def canonical(a: str, b: str) -> tuple[str, str]:
    """Ordre canonique d'une paire : indépendant de l'ordre des vues en entrée."""
    return (a, b) if a <= b else (b, a)


def preselect_key(key_a: str, key_b: str, params: AnalysisParams) -> str:
    return content_key("preselect", key_a, key_b, params.digest(*PRESELECT_FIELDS))


def pair_key(key_a: str, key_b: str, params: AnalysisParams) -> str:
    return content_key("pair", key_a, key_b, params.digest(*MATCH_FIELDS))


# --- Présélection sur vignettes --------------------------------------------------


@dataclass(frozen=True)
class PreselectBatch:
    work: str
    pairs: tuple[tuple[str, str, str], ...]  # (clé de la présélection, clé vue a, clé vue b)
    params: AnalysisParams


@opencv_threads(1)
def preselect_batch(batch: PreselectBatch) -> list[tuple[str, int]]:
    """Inliers de chaque paire sur vignettes (travailleur)."""
    cache = WorkCache(Path(batch.work))
    params = batch.params
    loaded: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    def feats(key: str) -> tuple[np.ndarray, np.ndarray]:
        if key not in loaded:
            pts, desc, _ = load_thumb_features(cache, key)
            loaded[key] = (pts, desc.astype(np.float32))
        return loaded[key]

    matcher = cv2.BFMatcher()
    out: list[tuple[str, int]] = []
    for pkey, key_a, key_b in batch.pairs:
        (pa, da), (pb, db) = feats(key_a), feats(key_b)
        inliers = 0
        if len(da) >= 3 and len(db) >= 3:
            good = [
                m
                for m, o in (x for x in matcher.knnMatch(da, db, k=2) if len(x) == 2)
                if m.distance < params.preselect_ratio * o.distance
            ]
            if len(good) >= params.preselect_min_inliers:
                src = pb[[m.trainIdx for m in good]]
                dst = pa[[m.queryIdx for m in good]]
                cv2.setRNGSeed(1)
                h, mask = cv2.findHomography(
                    src, dst, cv2.RANSAC, params.preselect_ransac_px, maxIters=3000, confidence=0.99
                )
                inliers = int(mask.sum()) if h is not None else 0
        out.append((pkey, inliers))
    return out


# --- Appariement complet ---------------------------------------------------------


@dataclass(frozen=True)
class PairTask:
    view_a: str
    view_b: str
    key_a: str
    key_b: str
    width: int
    height: int
    work: str
    params: AnalysisParams


def homography_stats(h: np.ndarray, width: int, height: int) -> tuple[float, float, float]:
    """Échelle locale (racine du déterminant au centre), perspective maximale, déplacement."""
    centre = np.float64(
        [[[width / 2, height / 2], [width / 2 + 1, height / 2], [width / 2, height / 2 + 1]]]
    )
    q = cv2.perspectiveTransform(centre, h)[0]
    det = float(np.linalg.det(np.column_stack([q[1] - q[0], q[2] - q[0]])))
    persp = float(np.abs(h[2, :2] / h[2, 2]).max())
    shift = float(np.linalg.norm(q[0] - centre[0, 0]))
    return float(np.sqrt(abs(det))), persp, shift


def judge(inliers: int, scale: float, perspective: float, params: AnalysisParams) -> PairVerdict:
    """Plausibilité : large à partir de `strong_inliers`, stricte entre `link_min_inliers` et là."""
    if inliers < params.link_min_inliers:
        return PairVerdict.TOO_FEW
    if inliers >= params.strong_inliers:
        lo, hi = params.scale_range
        persp_max = params.max_perspective
    else:
        lo, hi = params.scale_range_weak
        persp_max = params.max_perspective_weak
    if lo < scale < hi and perspective < persp_max:
        return PairVerdict.LINKED
    return PairVerdict.IMPLAUSIBLE


@opencv_threads(1)
def match_pair(task: PairTask) -> PairMatch:
    """Apparie deux vues, range le résultat et ses correspondances (travailleur)."""
    cache = WorkCache(Path(task.work))
    params = task.params
    pkey = pair_key(task.key_a, task.key_b, params)
    cv2.setRNGSeed(int(pkey[:7], 16))
    pts_a, desc_a, _, _ = load_features(cache, task.key_a)
    pts_b, desc_b, _, _ = load_features(cache, task.key_b)
    base = {"view_a": task.view_a, "view_b": task.view_b}

    def done(
        pair: PairMatch, pi: np.ndarray | None = None, pj: np.ndarray | None = None
    ) -> PairMatch:
        arrays = {} if pi is None or pj is None else {"pi": pi, "pj": pj}
        cache.write_npz("pairs", pkey, _pair_to_dict(pair), **arrays)
        return pair

    if len(desc_a) < 3 or len(desc_b) < 3:
        return done(
            PairMatch(
                ratio_matches=0, inliers=0, verdict=PairVerdict.TOO_FEW, **base, points_key=pkey
            )
        )
    flann = cv2.FlannBasedMatcher({"algorithm": 1, "trees": 5}, {"checks": 64})
    knn = flann.knnMatch(desc_a.astype(np.float32), desc_b.astype(np.float32), k=2)
    good = [
        m
        for m, o in (x for x in knn if len(x) == 2)
        if m.distance < params.match_ratio * o.distance
    ]
    if len(good) < params.min_ratio_matches:
        return done(
            PairMatch(
                ratio_matches=len(good),
                inliers=0,
                verdict=PairVerdict.TOO_FEW,
                **base,
                points_key=pkey,
            )
        )
    pi = pts_a[[m.queryIdx for m in good]].astype(np.float64)
    pj = pts_b[[m.trainIdx for m in good]].astype(np.float64)
    h, mask = cv2.findHomography(
        pj, pi, cv2.RANSAC, params.ransac_px, maxIters=params.ransac_iterations, confidence=0.9999
    )
    if h is None or mask is None:
        return done(
            PairMatch(
                ratio_matches=len(good),
                inliers=0,
                verdict=PairVerdict.NO_MODEL,
                **base,
                points_key=pkey,
            )
        )
    inliers = int(mask.sum())
    scale, persp, shift = homography_stats(h, task.width, task.height)
    verdict = judge(inliers, scale, persp, params)
    pair = PairMatch(
        ratio_matches=len(good),
        inliers=inliers,
        verdict=verdict,
        homography=tuple(float(v) for v in h.ravel()),
        scale=scale,
        perspective=persp,
        shift_px=shift,
        points_key=pkey,
        **base,
    )
    if verdict is not PairVerdict.LINKED:
        return done(pair)
    sel = np.flatnonzero(mask.ravel())
    if len(sel) > params.refine_max_points:
        sel = np.random.default_rng(int(pkey[:8], 16)).choice(
            sel, params.refine_max_points, replace=False
        )
    pi, pj = pi[sel], pj[sel]
    refined = False
    if params.refine:
        gray_a = cache.read_npy("gray", task.key_a, mmap=True)
        gray_b = cache.read_npy("gray", task.key_b, mmap=True)
        if gray_a is not None and gray_b is not None:
            ri, rj = refine_points(gray_a, gray_b, pi, h, params)
            if len(ri) >= params.refine_min_points:
                pi, pj, refined = ri, rj, True
    hl, _ = cv2.findHomography(pj, pi, 0)
    median = None
    if hl is not None:
        mapped = cv2.perspectiveTransform(pj.reshape(-1, 1, 2), hl).reshape(-1, 2)
        median = float(np.median(np.linalg.norm(mapped - pi, axis=1)))
    pair = PairMatch(
        **{**pair.__dict__, "refined": refined, "n_points": len(pi), "residual_median_px": median}
    )
    return done(pair, pi, pj)


def refine_points(
    gray_a: np.ndarray, gray_b: np.ndarray, pts_a: np.ndarray, h: np.ndarray, params: AnalysisParams
) -> tuple[np.ndarray, np.ndarray]:
    """Affine chaque correspondance par corrélation de phase de fenêtres à pleine résolution.

    La fenêtre de b est rééchantillonnée dans le repère local de a (selon `h`, de b vers a).
    Renvoie les points de a gardés et leurs homologues sous-pixel dans b.
    """
    r = params.refine_half_window
    win = cv2.createHanningWindow((2 * r, 2 * r), cv2.CV_32F)
    hinv = np.linalg.inv(h)
    height_a, width_a = gray_a.shape
    height_b, width_b = gray_b.shape
    keep_a: list[np.ndarray] = []
    keep_b: list[np.ndarray] = []
    for a in pts_a:
        x, y = float(a[0]), float(a[1])
        if not (r + 2 < x < width_a - r - 2 and r + 2 < y < height_a - r - 2):
            continue
        c0 = cv2.perspectiveTransform(np.float64([[[x, y], [x + 1, y], [x, y + 1]]]), hinv)[0]
        jac = np.column_stack([c0[1] - c0[0], c0[2] - c0[0]])
        # fenêtre source de b, convertie en flottants (le reste de l'image reste en octets)
        span = int(np.ceil(r * float(np.abs(jac).sum(axis=1).max()))) + 8
        cx, cy = int(round(c0[0][0])), int(round(c0[0][1]))
        x0, y0 = cx - span, cy - span
        if x0 < 0 or y0 < 0 or cx + span >= width_b or cy + span >= height_b:
            continue
        crop = np.asarray(gray_b[y0 : cy + span + 1, x0 : cx + span + 1], dtype=np.float32) / 255.0
        off = c0[0] - jac @ np.array([r - 0.5, r - 0.5]) - np.array([x0, y0])
        m = np.hstack([jac, off[:, None]]).astype(np.float64)
        pb = cv2.warpAffine(
            crop,
            m,
            (2 * r, 2 * r),
            flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
            borderMode=cv2.BORDER_REFLECT,
        )
        pa = (
            cv2.getRectSubPix(
                np.asarray(
                    gray_a[int(y) - r - 2 : int(y) + r + 3, int(x) - r - 2 : int(x) + r + 3]
                ),
                (2 * r, 2 * r),
                (r + 2 + (x - int(x)), r + 2 + (y - int(y))),
                patchType=cv2.CV_32F,
            )
            / 255.0
        )
        (dx, dy), response = cv2.phaseCorrelate(pa.astype(np.float32), pb, win)
        if (
            response < params.refine_min_response
            or abs(dx) > params.refine_max_shift_px
            or abs(dy) > params.refine_max_shift_px
        ):
            continue
        keep_a.append(np.array([x, y]))
        keep_b.append(c0[0] + jac @ np.array([dx, dy]))
    if not keep_a:
        return np.zeros((0, 2)), np.zeros((0, 2))
    return np.array(keep_a), np.array(keep_b)


def _pair_to_dict(pair: PairMatch) -> dict[str, object]:
    from scanassistant.utils.persistence import to_plain

    return to_plain(pair)  # type: ignore[no-any-return]


def load_pair(cache: WorkCache, key: str) -> PairMatch | None:
    """Paire déjà appariée dans le dossier de travail, ou `None`."""
    from scanassistant.utils.persistence import from_plain

    loaded = cache.read_npz("pairs", key)
    return from_plain(PairMatch, loaded[0]) if loaded else None


def load_correspondences(cache: WorkCache, pair: PairMatch) -> tuple[np.ndarray, np.ndarray] | None:
    """Correspondances `(points de a, points de b)` d'une paire retenue, pleine résolution."""
    if pair.points_key is None:
        return None
    loaded = cache.read_npz("pairs", pair.points_key)
    if loaded is None or "pi" not in loaded[1]:
        return None
    return loaded[1]["pi"], loaded[1]["pj"]
