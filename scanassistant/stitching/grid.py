"""Grille retrouvée dans le graphe de voisinage : lignes, colonnes, places, ordre de prise.

La place d'une vue vient des liens, pas d'un regroupement des centres : chaque
lien dit de combien de colonnes et de lignes deux vues voisines sont écartées
(l'écart mesuré divisé par le pas, arrondi), et l'indice de colonne ou de ligne
de chaque vue est la solution aux moindres carrés de tous ces écarts entiers.
Un pas irrégulier (table déplacée à la main, 22 % de dispersion sur la série
réelle) ne gêne pas tant qu'il reste entre la moitié et une fois et demie du
pas moyen. Une vue manquante, une rangée décalée ou deux vues dans la même
case se signalent sans faire échouer.
"""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np

from scanassistant.stitching.model import GridCell, GridLayout

# En dessous de ce score, l'ordre de prise est « libre » (aucun parcours reconnu).
PATTERN_MIN_SCORE = 0.6
# Un axe dont les écarts sont tous inférieurs à cette part de la longueur du lien le plus court
# n'a qu'une case (une seule colonne ou une seule ligne).
DEGENERATE_AXIS_SHARE = 0.25


def find_grid(
    nodes: list[str],
    shifts: dict[tuple[str, str], tuple[float, float]],
    weights: dict[tuple[str, str], float],
    order_key: Callable[[str], object],
) -> GridLayout | None:
    """Grille des `nodes` (une composante connexe) d'après les écarts `shifts` des liens ;
    `None` s'il n'y a aucun lien. `order_key` donne l'ordre de prise supposé de chaque vue."""
    edges = [(a, b) for (a, b) in shifts if a in set(nodes) and b in set(nodes)]
    if not edges:
        return None
    d = np.array([shifts[e] for e in edges], dtype=np.float64)
    w = np.array([weights.get(e, 1.0) for e in edges])
    lengths = np.linalg.norm(d, axis=1)

    # Orientation : angle (modulo 90 degrés) des liens les plus courts de chaque vue.
    shortest: dict[str, int] = {}
    for k, (a, b) in enumerate(edges):
        for v in (a, b):
            if v not in shortest or lengths[k] < lengths[shortest[v]]:
                shortest[v] = k
    sel = sorted(set(shortest.values()))
    angles = np.arctan2(d[sel, 1], d[sel, 0])
    theta = float(np.angle(np.sum(np.exp(4j * angles)))) / 4.0
    u = np.array([math.cos(theta), math.sin(theta)])
    v_axis = np.array([-math.sin(theta), math.cos(theta)])
    du, dv = d @ u, d @ v_axis
    ref = float(np.median(lengths[sel]))

    step_u = _axis_step(np.abs(du), ref)
    step_v = _axis_step(np.abs(dv), ref)
    inc_u = np.zeros(len(edges)) if step_u is None else np.rint(du / step_u)
    inc_v = np.zeros(len(edges)) if step_v is None else np.rint(dv / step_v)
    cols = _solve_index(nodes, edges, inc_u, w)
    rows = _solve_index(nodes, edges, inc_v, w)
    c = {v: int(round(cols[v] - min(cols.values()))) for v in nodes}
    r = {v: int(round(rows[v] - min(rows.values()))) for v in nodes}

    n_cols = max(c.values()) + 1
    n_rows = max(r.values()) + 1
    by_cell: dict[tuple[int, int], list[str]] = {}
    for v in nodes:
        by_cell.setdefault((r[v], c[v]), []).append(v)
    collisions = tuple(tuple(sorted(g)) for g in by_cell.values() if len(g) > 1)

    pure_h = np.abs(inc_u) == 1
    pure_h &= inc_v == 0
    pure_v = (np.abs(inc_v) == 1) & (inc_u == 0)
    col_step = float(np.mean(np.abs(du[pure_h]))) if pure_h.any() else float(step_u or 0.0)
    row_step = float(np.mean(np.abs(dv[pure_v]))) if pure_v.any() else float(step_v or 0.0)
    spreads = [
        float(np.std(np.abs(x[mask])) / np.mean(np.abs(x[mask])))
        for x, mask in ((du, pure_h), (dv, pure_v))
        if mask.sum() > 1
    ]

    ordered = sorted(nodes, key=order_key)  # type: ignore[arg-type]
    pattern, score = classify_order(ordered, r, c)
    cells_seq = [(r[v], c[v]) for v in ordered]
    adjacent = [
        abs(a[0] - b[0]) + abs(a[1] - b[1]) <= 1
        for a, b in zip(cells_seq[:-1], cells_seq[1:], strict=True)
    ]
    return GridLayout(
        rows=n_rows,
        cols=n_cols,
        cells=tuple(GridCell(v, r[v], c[v]) for v in sorted(nodes)),
        empty_cells=n_rows * n_cols - len(by_cell),
        orientation_deg=math.degrees(theta),
        col_step_px=col_step,
        row_step_px=row_step,
        step_spread=max(spreads) if spreads else 0.0,
        collisions=collisions,
        pattern=pattern,
        pattern_score=score,
        adjacent_pct=100.0 * sum(adjacent) / len(adjacent) if adjacent else 0.0,
        shooting_order=tuple(ordered),
    )


def _axis_step(absolute: np.ndarray, ref: float) -> float | None:
    """Pas sur un axe : médiane des écarts d'au moins la moitié du 90e centile.

    `None` si l'axe n'a qu'une case.
    """
    p90 = float(np.percentile(absolute, 90))
    if p90 < DEGENERATE_AXIS_SHARE * ref:
        return None
    return float(np.median(absolute[absolute > 0.5 * p90]))


def _solve_index(
    nodes: list[str], edges: list[tuple[str, str]], increments: np.ndarray, weights: np.ndarray
) -> dict[str, float]:
    """Indices réels dont les écarts entre voisins collent aux incréments entiers."""
    index = {v: i for i, v in enumerate(nodes)}
    design = np.zeros((len(edges) + 1, len(nodes)))
    for k, (a, b) in enumerate(edges):
        design[k, index[a]] = -1.0
        design[k, index[b]] = 1.0
    design[len(edges), 0] = 1.0
    target = np.append(increments, 0.0)
    sw = np.append(weights, 1e3)
    solution = np.linalg.lstsq(design * sw[:, None], target * sw, rcond=None)[0]
    return {v: float(solution[index[v]]) for v in nodes}


def _ideal_ranks(
    cells: dict[str, tuple[int, int]],
    by_rows: bool,
    serpentine: bool,
    flip_major: bool,
    flip_minor: bool,
) -> dict[str, int]:
    """Rang de chaque vue dans un parcours idéal, par lignes ou colonnes, en serpentin ou non."""
    major = {v: (c[0] if by_rows else c[1]) for v, c in cells.items()}
    minor = {v: (c[1] if by_rows else c[0]) for v, c in cells.items()}
    lines = sorted(set(major.values()), reverse=flip_major)
    line_rank = {value: i for i, value in enumerate(lines)}

    def key(v: str) -> tuple[int, int]:
        reverse = flip_minor ^ (serpentine and line_rank[major[v]] % 2 == 1)
        return (line_rank[major[v]], -minor[v] if reverse else minor[v])

    return {v: i for i, v in enumerate(sorted(cells, key=key))}


def classify_order(
    ordered: list[str], rows: dict[str, int], cols: dict[str, int]
) -> tuple[str, float]:
    """Parcours de prise qui explique le mieux la suite `ordered` des vues : part des vues
    consécutives qui le sont aussi dans le parcours idéal (quatre coins de départ essayés)."""
    if len(ordered) < 3:
        return "free", 0.0
    cells = {v: (rows[v], cols[v]) for v in ordered}
    best = ("free", 0.0)
    for by_rows in (True, False):
        for serpentine in (False, True):
            top = 0.0
            for flip_major in (False, True):
                for flip_minor in (False, True):
                    rank = _ideal_ranks(cells, by_rows, serpentine, flip_major, flip_minor)
                    hits = sum(
                        rank[b] - rank[a] == 1
                        for a, b in zip(ordered[:-1], ordered[1:], strict=True)
                    )
                    top = max(top, hits / (len(ordered) - 1))
            name = (
                ("rows" if by_rows else "columns")
                if not serpentine
                else ("serpentine_rows" if by_rows else "serpentine_columns")
            )
            if top > best[1] + 1e-9:
                best = (name, top)
    return best if best[1] >= PATTERN_MIN_SCORE else ("free", best[1])
