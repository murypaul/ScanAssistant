"""Levenberg-Marquardt creux par blocs, sans dépendance au-delà de numpy.

Problème visé : des paramètres répartis en `n` blocs de taille `m` (un par
vue, par exemple) plus quelques paramètres globaux (une distorsion commune),
et des résidus qui ne touchent que deux blocs et les globaux (une paire de
vues). Les équations normales ont alors la forme « flèche » : diagonale par
blocs, blocs hors diagonale aux seules paires voisines, bordure globale.

- La mémoire est en O(n m² + E m² + n m g) (E : nombre de paires), jamais en
  (n m)² tant que le système est résolu par gradient conjugué préconditionné.
- Résolution dense (Cholesky de LAPACK) sous `dense_max_dim` inconnues,
  gradient conjugué préconditionné par les blocs diagonaux au-dessus.
- Les résidus d'un terme sont accumulés par lots vectorisés (`add_term`) : le
  Jacobien d'une paire n'existe qu'un instant.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

DEFAULT_DENSE_MAX_DIM = 2400


class BlockSystem:
    """Équations normales `H dx = -g` accumulées terme à terme."""

    def __init__(
        self,
        n_blocks: int,
        block_size: int,
        n_global: int = 0,
        *,
        dense_max_dim: int = DEFAULT_DENSE_MAX_DIM,
        pcg_rtol: float = 1e-6,
        pcg_max_iter: int = 400,
    ) -> None:
        self.n, self.m, self.g = n_blocks, block_size, n_global
        self.dense_max_dim = dense_max_dim
        self.pcg_rtol, self.pcg_max_iter = pcg_rtol, pcg_max_iter
        self.diag = np.zeros((n_blocks, block_size, block_size))
        self.arrow = np.zeros((n_blocks, block_size, n_global))
        self.glob = np.zeros((n_global, n_global))
        self.grad = np.zeros(n_blocks * block_size + n_global)
        self._ei: list[int] = []
        self._ej: list[int] = []
        self._eb: list[np.ndarray] = []
        self.last_solver = ""
        self.last_pcg_iterations = 0

    @property
    def dim(self) -> int:
        return self.n * self.m + self.g

    def add_term(
        self,
        i: int,
        j: int,
        jac_i: np.ndarray | None,
        jac_j: np.ndarray | None,
        jac_g: np.ndarray | None,
        residual: np.ndarray,
        weight: np.ndarray,
    ) -> None:
        """Ajoute `sum_n w_n |r_n|²/2` linéarisé.

        `jac_i` `(N, r, m)` : dérivée des résidus selon le bloc `i` (`None` ou `i < 0` : bloc
        fixe) ; idem `jac_j` ; `jac_g` `(N, r, g)` selon les globaux ; `residual` `(N, r)` ;
        `weight` `(N,)`.
        """
        m, g = self.m, self.g
        fixed_i, fixed_j = jac_i is None or i < 0, jac_j is None or j < 0
        wr = residual * weight[:, None]
        if not fixed_i:
            self.diag[i] += np.einsum("n,nrk,nrl->kl", weight, jac_i, jac_i)
            self.grad[i * m : (i + 1) * m] += np.einsum("nrk,nr->k", jac_i, wr)
        if not fixed_j:
            self.diag[j] += np.einsum("n,nrk,nrl->kl", weight, jac_j, jac_j)
            self.grad[j * m : (j + 1) * m] += np.einsum("nrk,nr->k", jac_j, wr)
        if not fixed_i and not fixed_j:
            block = np.einsum("n,nrk,nrl->kl", weight, jac_i, jac_j)
            self._ei.append(i)
            self._ej.append(j)
            self._eb.append(block)
        if g and jac_g is not None:
            self.glob += np.einsum("n,nrk,nrl->kl", weight, jac_g, jac_g)
            self.grad[self.n * m :] += np.einsum("nrk,nr->k", jac_g, wr)
            if not fixed_i:
                self.arrow[i] += np.einsum("n,nrk,nrl->kl", weight, jac_i, jac_g)
            if not fixed_j:
                self.arrow[j] += np.einsum("n,nrk,nrl->kl", weight, jac_j, jac_g)

    def add_block_prior(self, precision: np.ndarray, values: np.ndarray) -> None:
        """Terme `sum p_k x_k² / 2` sur chaque bloc (`precision` `(m,)`, `values` `(n, m)`)."""
        idx = np.arange(self.m)
        self.diag[:, idx, idx] += precision
        self.grad[: self.n * self.m] += (values * precision).ravel()

    # --- résolution ------------------------------------------------------------

    def solve(self, damping: float) -> np.ndarray:
        """`dx` de `(H + damping * diag(H)) dx = -grad` (amortissement de Marquardt)."""
        if self.dim <= self.dense_max_dim:
            self.last_solver = "dense"
            return self._solve_dense(damping)
        self.last_solver = "pcg"
        return self._solve_pcg(damping)

    def _damped(self, damping: float) -> tuple[np.ndarray, np.ndarray]:
        idx = np.arange(self.m)
        d = self.diag.copy()
        floor = max(float(np.max(self.diag[:, idx, idx], initial=0.0)), 1.0) * 1e-12
        d[:, idx, idx] = self.diag[:, idx, idx] * (1.0 + damping) + damping * floor
        gl = self.glob.copy()
        if self.g:
            gi = np.arange(self.g)
            gl[gi, gi] = self.glob[gi, gi] * (1.0 + damping) + damping * floor
        return d, gl

    def _solve_dense(self, damping: float) -> np.ndarray:
        m, n, g = self.m, self.n, self.g
        d, gl = self._damped(damping)
        h = np.zeros((self.dim, self.dim))
        for k in range(n):
            h[k * m : (k + 1) * m, k * m : (k + 1) * m] = d[k]
        for i, j, block in zip(self._ei, self._ej, self._eb, strict=True):
            h[i * m : (i + 1) * m, j * m : (j + 1) * m] += block
            h[j * m : (j + 1) * m, i * m : (i + 1) * m] += block.T
        if g:
            h[n * m :, n * m :] = gl
            for k in range(n):
                h[k * m : (k + 1) * m, n * m :] = self.arrow[k]
                h[n * m :, k * m : (k + 1) * m] = self.arrow[k].T
        return np.linalg.solve(h, -self.grad)

    def matvec(self, x: np.ndarray, d: np.ndarray, gl: np.ndarray) -> np.ndarray:
        n, m, g = self.n, self.m, self.g
        xb = x[: n * m].reshape(n, m)
        y = np.einsum("kab,kb->ka", d, xb)
        if self._ei:
            ei, ej = np.asarray(self._ei), np.asarray(self._ej)
            blocks = np.asarray(self._eb)
            np.add.at(y, ei, np.einsum("eab,eb->ea", blocks, xb[ej]))
            np.add.at(y, ej, np.einsum("eba,eb->ea", blocks, xb[ei]))
        out = np.empty_like(x)
        if g:
            xg = x[n * m :]
            y += np.einsum("kag,g->ka", self.arrow, xg)
            out[n * m :] = np.einsum("kag,ka->g", self.arrow, xb) + gl @ xg
        out[: n * m] = y.ravel()
        return out

    def _solve_pcg(self, damping: float) -> np.ndarray:
        n, m, g = self.n, self.m, self.g
        d, gl = self._damped(damping)
        inv_d = np.linalg.inv(d)
        inv_g = np.linalg.inv(gl) if g else np.zeros((0, 0))

        def precondition(r: np.ndarray) -> np.ndarray:
            z = np.empty_like(r)
            z[: n * m] = np.einsum("kab,kb->ka", inv_d, r[: n * m].reshape(n, m)).ravel()
            if g:
                z[n * m :] = inv_g @ r[n * m :]
            return z

        b = -self.grad
        x = np.zeros_like(b)
        r = b.copy()
        z = precondition(r)
        p = z.copy()
        rz = float(r @ z)
        norm_b = float(np.linalg.norm(b)) or 1.0
        iterations = 0
        for _ in range(self.pcg_max_iter):
            iterations += 1
            ap = self.matvec(p, d, gl)
            denom = float(p @ ap)
            if denom <= 0.0:
                break
            alpha = rz / denom
            x += alpha * p
            r -= alpha * ap
            if float(np.linalg.norm(r)) <= self.pcg_rtol * norm_b:
                break
            z = precondition(r)
            rz_new = float(r @ z)
            p = z + (rz_new / rz) * p
            rz = rz_new
        self.last_pcg_iterations = iterations
        return x


@dataclass(frozen=True)
class LMOptions:
    max_iterations: int = 40
    initial_damping: float = 1e-3
    ftol: float = 1e-8
    """Diminution relative du coût sous laquelle l'itération est dite stagnante (2 de suite)."""
    max_damping: float = 1e12
    no_progress_rtol: float = 1e-6
    """Aucun pas amorti ne baisse plus le coût : minimum atteint (convergé) seulement si le premier
    pas essayé était déjà plus petit que cette part de `x` ; sinon le calcul est bloqué."""


@dataclass(frozen=True)
class LMResult:
    x: np.ndarray
    cost: float
    iterations: int
    converged: bool
    reason: str
    cost_history: tuple[float, ...]


def levenberg_marquardt(
    x0: np.ndarray,
    linearize: Callable[[np.ndarray], tuple[float, BlockSystem]],
    cost: Callable[[np.ndarray], float],
    *,
    options: LMOptions | None = None,
    on_iteration: Callable[[int, np.ndarray, float], None] | None = None,
) -> LMResult:
    """Minimise `cost` ; `linearize(x)` rend `(cost(x), équations normales en x)`.

    `on_iteration(numéro, x, coût)` est appelé après chaque pas accepté ; une exception
    qu'il lève (annulation) traverse sans que l'état soit corrompu.
    """
    opt = options or LMOptions()
    x = np.asarray(x0, dtype=np.float64).copy()
    c, system = linearize(x)
    if not np.isfinite(c):
        raise FloatingPointError("initial cost is not finite")
    damping = opt.initial_damping
    history = [c]
    stagnant = 0
    reason = "max_iterations"
    converged = False
    iteration = 0
    for iteration in range(1, opt.max_iterations + 1):
        accepted = False
        first_step = None
        while True:
            try:
                step = system.solve(damping)
            except np.linalg.LinAlgError:
                step = None
            if first_step is None and step is not None and np.all(np.isfinite(step)):
                first_step = float(np.linalg.norm(step) / max(np.linalg.norm(x), 1.0))
            if step is not None and np.all(np.isfinite(step)):
                c_new = cost(x + step)
                if np.isfinite(c_new) and c_new < c:
                    accepted = True
                    break
            damping *= 10.0
            if damping > opt.max_damping:
                break
        if not accepted:
            reason = "no_progress"
            converged = first_step is not None and first_step < opt.no_progress_rtol
            iteration -= 1
            break
        damping = max(damping / 3.0, 1e-12)
        relative = (c - c_new) / max(c, 1e-300)
        x = x + step
        c = c_new
        history.append(c)
        if on_iteration is not None:
            on_iteration(iteration, x, c)
        stagnant = stagnant + 1 if relative < opt.ftol else 0
        if stagnant >= 2:
            reason, converged = "converged", True
            break
        c, system = linearize(x)
    return LMResult(x, c, iteration, converged, reason, tuple(history))
