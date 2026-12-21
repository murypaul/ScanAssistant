"""Ajustement global des positions de toutes les vues.

Inconnues : un modèle de transformation par vue (translation, similitude, affine ou
homographie régularisée ; `geometry.py`) et une distorsion radiale `b` commune.
Une vue de référence fixe la jauge. Résidu d'une correspondance de la paire `(a, b)` :
`H_a(corrigée(p_a)) - H_b(corrigée(p_b))` dans l'image maître. Coût robuste (Huber ou
Cauchy) minimisé par Levenberg-Marquardt creux par blocs (`utils.blocklm`).

Complexité : une itération coûte O(P m² + E m²) pour P correspondances et E paires, la
mémoire O(P) (les correspondances sont gardées une fois, éclaircies au-delà de
`max_points`) ; la résolution est dense sous `dense_max_dim` inconnues (O((n m)³)),
sinon par gradient conjugué (O(E m²) par produit matrice-vecteur). Aucune matrice
en n² vues ni en vues x points : 1000 vues passent sans changer d'algorithme.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from scanassistant.imaging import radial
from scanassistant.stitching import geometry
from scanassistant.stitching.geometry import ModelKind
from scanassistant.stitching.graph import DisjointSets
from scanassistant.stitching.params import AlignParams
from scanassistant.utils.blocklm import BlockSystem, LMOptions, LMResult, levenberg_marquardt

TICK_EVERY = 64


@dataclass
class ViewGeom:
    view_id: str
    width: int
    height: int

    @property
    def center(self) -> tuple[float, float]:
        return radial.frame_center(self.width, self.height)

    @property
    def radius(self) -> float:
        return radial.normalisation_radius(self.width, self.height)


@dataclass
class PairData:
    """Correspondances d'une paire, en pixels capturés centrés sur chaque vue."""

    a: int
    b: int
    pa: np.ndarray
    pb: np.ndarray
    source: str = "analysis"
    active: bool = True
    rejected_reason: str | None = None
    _cache_b: float | None = field(default=None, repr=False)
    _cache: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = field(
        default=None, repr=False
    )

    @property
    def n_points(self) -> int:
        return len(self.pa)


def robust_terms(loss: str, delta: float, s: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """`(rho(s), poids IRLS rho'(s)/s)` d'une perte robuste sur la norme `s` du résidu."""
    if loss == "cauchy":
        q = (s / delta) ** 2
        return 0.5 * delta * delta * np.log1p(q), 1.0 / (1.0 + q)
    rho = np.where(s <= delta, 0.5 * s * s, delta * (s - 0.5 * delta))
    return rho, np.minimum(1.0, delta / np.maximum(s, 1e-12))


@dataclass(frozen=True)
class FitOutcome:
    params: np.ndarray  # (n_views, m)
    b: float
    cost: float
    rms_px: float
    median_px: float
    iterations: int
    converged: bool
    reason: str
    solver: str


class AdjustProblem:
    """Ajustement d'un modèle sur un jeu de paires (peut être refait avec un autre modèle)."""

    def __init__(
        self,
        views: list[ViewGeom],
        pairs: list[PairData],
        reference: int,
        reference_translation: np.ndarray,
        params: AlignParams,
        *,
        tick: Callable[[], None] | None = None,
    ) -> None:
        self.views, self.pairs, self.reference, self.p = views, pairs, reference, params
        self.free = [k for k in range(len(views)) if k != reference]
        self.slot = {k: s for s, k in enumerate(self.free)}
        self.tick = tick
        self.kind = ModelKind.SIMILARITY
        self.spec = geometry.SPECS[self.kind]
        self.estimate_b = params.estimate_distortion
        self.reference_translation = np.asarray(reference_translation, dtype=np.float64)
        self.reference_params = self._reference_params()
        self.last_solver = ""

    # --- paramétrage -----------------------------------------------------------------

    def set_model(self, kind: ModelKind, *, estimate_b: bool | None = None) -> None:
        self.kind, self.spec = kind, geometry.SPECS[kind]
        self.reference_params = self._reference_params()
        if estimate_b is not None:
            self.estimate_b = estimate_b

    def _reference_params(self) -> np.ndarray:
        ref = self.spec.identity.copy()
        ref[list(self.spec.translation)] = self.reference_translation
        return ref

    @property
    def m(self) -> int:
        return self.spec.n_params

    def pack(self, params: np.ndarray, b: float) -> np.ndarray:
        x = params[self.free].ravel()
        return np.append(x, b) if self.estimate_b else x

    def unpack(self, x: np.ndarray) -> tuple[np.ndarray, float]:
        n, m = len(self.views), self.m
        out = np.empty((n, m))
        out[self.reference] = self.reference_params
        k = len(self.free) * m
        out[self.free] = x[:k].reshape(len(self.free), m)
        return out, float(x[k]) if self.estimate_b else self._fixed_b

    _fixed_b = 0.0

    def fix_distortion(self, b: float) -> None:
        self._fixed_b = b

    def identity_params(self, translations: np.ndarray) -> np.ndarray:
        """Paramètres du modèle courant : identité linéaire, position donnée `(n, 2)`."""
        out = np.tile(self.spec.identity, (len(self.views), 1))
        out[:, list(self.spec.translation)] = translations
        return out

    def translations(self, params: np.ndarray) -> np.ndarray:
        """Position du centre de chaque vue dans l'image maître, `(n, 2)`."""
        return np.array([geometry.matrix(self.kind, p)[:2, 2] for p in params])

    def convert(self, params: np.ndarray, target: ModelKind) -> np.ndarray:
        return np.array([geometry.convert(p, self.kind, target) for p in params])

    # --- correspondances -------------------------------------------------------------

    def _undistorted(
        self, pair: PairData, b: float
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        if pair._cache is None or pair._cache_b != b:
            va, vb = self.views[pair.a], self.views[pair.b]
            ua, ra = radial.undistort_centered(pair.pa, va.radius, b)
            ub, rb = radial.undistort_centered(pair.pb, vb.radius, b)
            pair._cache, pair._cache_b = (ua, ra, ub, rb), b
        return pair._cache

    def active_pairs(self) -> list[PairData]:
        return [p for p in self.pairs if p.active]

    def _prior_precision(self) -> np.ndarray | None:
        if not self.spec.projective:
            return None
        precision = np.zeros(self.m)
        precision[list(self.spec.projective)] = (self.p.noise_px / self.p.projective_sigma) ** 2
        return precision

    # --- coût et équations normales ----------------------------------------------------

    def cost(self, x: np.ndarray) -> float:
        params, b = self.unpack(x)
        total = 0.0
        for count, pair in enumerate(self.active_pairs()):
            ua, _, ub, _ = self._undistorted(pair, b)
            qa = geometry.apply(geometry.matrix(self.kind, params[pair.a]), ua)
            qb = geometry.apply(geometry.matrix(self.kind, params[pair.b]), ub)
            s = np.linalg.norm(qa - qb, axis=1)
            total += float(robust_terms(self.p.loss, self.p.loss_px, s)[0].sum())
            if self.tick is not None and count % TICK_EVERY == 0:
                self.tick()
        prec = self._prior_precision()
        if prec is not None:
            total += 0.5 * float(np.sum(prec * params[self.free] ** 2))
        return total

    def linearize(self, x: np.ndarray) -> tuple[float, BlockSystem]:
        params, b = self.unpack(x)
        system = BlockSystem(
            len(self.free),
            self.m,
            1 if self.estimate_b else 0,
            dense_max_dim=self.p.dense_max_dim,
            pcg_rtol=self.p.pcg_rtol,
            pcg_max_iter=self.p.pcg_max_iter,
        )
        total = 0.0
        for count, pair in enumerate(self.active_pairs()):
            ua, ra, ub, rb = self._undistorted(pair, b)
            qa, dpa, dua = geometry.jacobians(self.kind, params[pair.a], ua)
            qb, dpb, dub = geometry.jacobians(self.kind, params[pair.b], ub)
            r = qa - qb
            s = np.linalg.norm(r, axis=1)
            rho, w = robust_terms(self.p.loss, self.p.loss_px, s)
            total += float(rho.sum())
            jg = None
            if self.estimate_b:
                da = radial.undistortion_derivative(ua, ra, b)
                db = radial.undistortion_derivative(ub, rb, b)
                jg = (np.einsum("ncd,nd->nc", dua, da) - np.einsum("ncd,nd->nc", dub, db))[
                    :, :, None
                ]
            ia, ib = self.slot.get(pair.a, -1), self.slot.get(pair.b, -1)
            system.add_term(ia, ib, dpa, -dpb, jg, r, w)
            if self.tick is not None and count % TICK_EVERY == 0:
                self.tick()
        prec = self._prior_precision()
        if prec is not None:
            system.add_block_prior(prec, params[self.free])
            total += 0.5 * float(np.sum(prec * params[self.free] ** 2))
        self.last_solver = system.last_solver
        return total, system

    # --- résolution --------------------------------------------------------------------

    def fit(
        self,
        params: np.ndarray,
        b: float,
        *,
        max_iterations: int | None = None,
        on_iteration: Callable[[int, np.ndarray, float], None] | None = None,
    ) -> FitOutcome:
        """Minimise depuis `params` `(n, m)` et `b` ; rend le résultat et ses résidus."""
        x0 = self.pack(params, b)
        options = LMOptions(
            max_iterations=max_iterations or self.p.max_iterations, ftol=self.p.ftol
        )

        def callback(it: int, x: np.ndarray, c: float) -> None:
            if on_iteration is not None:
                on_iteration(it, x, c)

        solver = ""

        def linearize(x: np.ndarray) -> tuple[float, BlockSystem]:
            nonlocal solver
            c, system = self.linearize(x)
            if self.estimate_b and abs(self.unpack(x)[1]) > self.p.distortion_limit:
                raise FloatingPointError("distortion out of range")
            solver = system.last_solver or (
                "dense" if system.dim <= system.dense_max_dim else "pcg"
            )
            return c, system

        result: LMResult = levenberg_marquardt(
            x0, linearize, self.cost, options=options, on_iteration=callback
        )
        out_params, out_b = self.unpack(result.x)
        rms, median = self.residual_summary(out_params, out_b)
        return FitOutcome(
            out_params,
            out_b,
            result.cost,
            rms,
            median,
            result.iterations,
            result.converged,
            result.reason,
            solver,
        )

    # --- résidus -----------------------------------------------------------------------

    def residuals(
        self, params: np.ndarray, b: float, pair: PairData
    ) -> tuple[np.ndarray, np.ndarray]:
        """`(résidu (N, 2), position maître de a (N, 2))` d'une paire, non pondérés."""
        ua, _, ub, _ = self._undistorted(pair, b)
        qa = geometry.apply(geometry.matrix(self.kind, params[pair.a]), ua)
        qb = geometry.apply(geometry.matrix(self.kind, params[pair.b]), ub)
        return qa - qb, qa

    def residual_summary(self, params: np.ndarray, b: float) -> tuple[float, float]:
        sq, n, norms = 0.0, 0, []
        for pair in self.active_pairs():
            r, _ = self.residuals(params, b, pair)
            s2 = np.einsum("ni,ni->n", r, r)
            sq += float(s2.sum())
            n += len(s2)
            norms.append(np.sqrt(s2[:: max(len(s2) // 64, 1)]))
        if n == 0:
            return 0.0, 0.0
        return float(np.sqrt(sq / n)), float(np.median(np.concatenate(norms)))

    def pair_medians(self, params: np.ndarray, b: float) -> list[tuple[float, PairData]]:
        out = []
        for pair in self.active_pairs():
            r, _ = self.residuals(params, b, pair)
            out.append((float(np.median(np.linalg.norm(r, axis=1))), pair))
        return out

    def connected_without(self, drop: PairData) -> bool:
        """Le graphe des paires actives, sans `drop`, relie-t-il encore toutes les vues ?"""
        sets = DisjointSets([str(k) for k in range(len(self.views))])
        for p in self.active_pairs():
            if p is not drop:
                sets.union(str(p.a), str(p.b))
        return len(sets.groups()) == 1


def prune_incoherent(
    problem: AdjustProblem,
    outcome: FitOutcome,
    threshold_px: float,
    *,
    on_pruned: Callable[[PairData, float], None] | None = None,
    on_iteration: Callable[[int, np.ndarray, float], None] | None = None,
) -> FitOutcome:
    """Écarte, une par une, les paires au résidu médian supérieur à `threshold_px` (la pire
    d'abord), pourvu que le graphe reste connexe ; refait un ajustement après chacune."""
    budget = max(int(problem.p.prune_max_share * len(problem.pairs)), 1)
    while budget > 0:
        ranked = sorted(
            problem.pair_medians(outcome.params, outcome.b), key=lambda t: t[0], reverse=True
        )
        candidate = next(
            (
                (med, pair)
                for med, pair in ranked
                if med > threshold_px and problem.connected_without(pair)
            ),
            None,
        )
        if candidate is None:
            break
        med, pair = candidate
        pair.active = False
        pair.rejected_reason = "incoherent"
        if on_pruned is not None:
            on_pruned(pair, med)
        outcome = problem.fit(
            outcome.params, outcome.b, max_iterations=15, on_iteration=on_iteration
        )
        budget -= 1
    return outcome


def thin_points(pairs: list[PairData], max_points: int) -> int:
    """Éclaircit chaque paire à pas régulier si le total dépasse `max_points` ; rend le nombre
    de points retirés."""
    total = sum(p.n_points for p in pairs)
    if total <= max_points:
        return 0
    step = int(np.ceil(total / max_points))
    for p in pairs:
        p.pa, p.pb = p.pa[::step], p.pb[::step]
        p._cache = None
    return total - sum(p.n_points for p in pairs)
