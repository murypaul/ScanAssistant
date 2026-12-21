"""Graphe de voisinage : doublons, vues sans voisin, composantes, îles, positions provisoires.

Une île (groupe de vues reliées entre elles mais pas au reste) est signalée,
jamais un échec : l'opérateur décide de la placer à la main ou de la laisser de côté.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import cv2
import numpy as np

from scanassistant.stitching.model import (
    Island,
    Link,
    NeighbourGraph,
    PairMatch,
    ProvisionalPosition,
    SetAside,
    SetAsideReason,
    ViewStats,
)
from scanassistant.stitching.params import AnalysisParams


class DisjointSets:
    """Union-find sur des identifiants quelconques."""

    def __init__(self, items: list[str]) -> None:
        self._parent = {i: i for i in items}

    def find(self, x: str) -> str:
        while self._parent[x] != x:
            self._parent[x] = self._parent[self._parent[x]]
            x = self._parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            # racine déterministe : le plus petit identifiant
            self._parent[max(ra, rb)] = min(ra, rb)

    def groups(self) -> list[list[str]]:
        out: dict[str, list[str]] = defaultdict(list)
        for item in self._parent:
            out[self.find(item)].append(item)
        return [sorted(g) for g in out.values()]


def center_shift(pair: PairMatch, width: int, height: int) -> np.ndarray | None:
    """Vecteur `centre de view_a - centre de view_b` sous l'homographie : position de view_b
    relative à view_a dans le repère de la planche."""
    if pair.homography is None:
        return None
    h = np.array(pair.homography, dtype=np.float64).reshape(3, 3)
    c = np.float64([[[width / 2, height / 2]]])
    return cv2.perspectiveTransform(c, h)[0, 0] - c[0, 0]


@dataclass(frozen=True)
class GraphResult:
    graph: NeighbourGraph
    set_aside: tuple[SetAside, ...]
    positions: tuple[ProvisionalPosition, ...]
    shifts: dict[
        tuple[str, str], tuple[float, float]
    ]  # vecteur de chaque lien, repère de la planche


def build_graph(
    view_ids: list[str],
    stats: dict[str, ViewStats],
    sizes: dict[str, tuple[int, int]],
    pairs: list[PairMatch],
    params: AnalysisParams,
) -> GraphResult:
    """Graphe des vues `view_ids` d'après les paires évaluées `pairs`.

    Étapes : doublons (même position) mis de côté en gardant la vue la mieux reliée ;
    vues sans aucun voisin mises de côté ; composantes ; îles ; positions provisoires.
    """
    present = set(view_ids)
    linked = [p for p in pairs if p.linked and p.view_a in present and p.view_b in present]
    set_aside: list[SetAside] = []

    # --- doublons : deux vues à la même position
    degree: dict[str, int] = defaultdict(int)
    for p in linked:
        degree[p.view_a] += 1
        degree[p.view_b] += 1
    dup_sets = DisjointSets(sorted(present))
    for p in linked:
        w = sizes[p.view_a][0]
        if p.shift_px is not None and p.shift_px < params.duplicate_shift_share * w:
            dup_sets.union(p.view_a, p.view_b)
    dropped: set[str] = set()
    for group in dup_sets.groups():
        if len(group) < 2:
            continue
        keeper = min(group, key=lambda v: (-degree[v], -stats[v].n_points if v in stats else 0, v))
        for v in group:
            if v != keeper:
                dropped.add(v)
                set_aside.append(
                    SetAside(v, SetAsideReason.DUPLICATE, f"same position as {keeper}", keeper)
                )

    # --- liens entre vues gardées
    kept = sorted(present - dropped)
    kept_set = set(kept)
    links: list[Link] = []
    usable: list[PairMatch] = []
    for p in sorted(linked, key=lambda p: (p.view_a, p.view_b)):
        if p.view_a in kept_set and p.view_b in kept_set and p.view_a not in dropped:
            usable.append(p)
            links.append(Link(p.view_a, p.view_b, p.inliers, p.inliers < params.warn_inliers))

    linked_views = {v for link in links for v in (link.view_a, link.view_b)}
    for v in kept:
        if v not in linked_views:
            set_aside.append(SetAside(v, SetAsideReason.NO_NEIGHBOUR, "no linked neighbour"))
    kept = [v for v in kept if v in linked_views]

    # --- composantes et îles
    sets = DisjointSets(kept)
    for link in links:
        sets.union(link.view_a, link.view_b)
    components = sorted(sets.groups(), key=lambda g: (-len(g), g[0]))
    best_outside: dict[int, int] = defaultdict(int)
    member_of = {v: i for i, comp in enumerate(components) for v in comp}
    for p in pairs:
        ca, cb = member_of.get(p.view_a), member_of.get(p.view_b)
        if ca is None or cb is None or ca == cb:
            continue
        best_outside[ca] = max(best_outside[ca], p.inliers)
        best_outside[cb] = max(best_outside[cb], p.inliers)
    islands = tuple(
        Island(tuple(comp), best_outside[i]) for i, comp in enumerate(components) if i > 0
    )
    graph = NeighbourGraph(
        views=tuple(kept),
        links=tuple(links),
        components=tuple(tuple(c) for c in components),
        islands=islands,
    )

    # --- positions provisoires (translation seule) par composante
    positions: list[ProvisionalPosition] = []
    shifts: dict[tuple[str, str], tuple[float, float]] = {}
    for p in usable:
        w, h = sizes[p.view_a]
        s = center_shift(p, w, h)
        if s is not None:
            shifts[(p.view_a, p.view_b)] = (float(s[0]), float(s[1]))
    weights = {(p.view_a, p.view_b): float(np.sqrt(p.inliers)) for p in usable}
    for index, comp in enumerate(components):
        coords = solve_translations(comp, shifts, weights)
        positions.extend(
            ProvisionalPosition(v, index, float(coords[v][0]), float(coords[v][1])) for v in comp
        )
    return GraphResult(graph, tuple(set_aside), tuple(positions), shifts)


def solve_translations(
    nodes: list[str],
    shifts: dict[tuple[str, str], tuple[float, float]],
    weights: dict[tuple[str, str], float],
) -> dict[str, np.ndarray]:
    """Positions des `nodes` dont les écarts mesurés (`p_b - p_a = shift`) sont respectés
    au mieux, par moindres carrés repondérés (Huber) : un lien aberrant pèse peu."""
    index = {v: i for i, v in enumerate(nodes)}
    edges = [(a, b) for (a, b) in shifts if a in index and b in index]
    n = len(nodes)
    if n == 1 or not edges:
        return {v: np.zeros(2) for v in nodes}
    design = np.zeros((len(edges) + 1, n))
    target = np.zeros((len(edges) + 1, 2))
    base_w = np.array([weights[e] for e in edges])
    for k, (a, b) in enumerate(edges):
        design[k, index[a]] = -1.0
        design[k, index[b]] = 1.0
        target[k] = shifts[(a, b)]
    design[len(edges), 0] = 1.0  # ancre : le premier noeud à l'origine
    w = base_w.copy()
    solution = np.zeros((n, 2))
    scale = float(np.median(np.linalg.norm(target[: len(edges)], axis=1))) * 0.1 + 1e-6
    for _ in range(4):
        sw = np.append(w, 1e3)[:, None]
        solution = np.linalg.lstsq(design * sw, target * sw, rcond=None)[0]
        residual = np.linalg.norm(design[: len(edges)] @ solution - target[: len(edges)], axis=1)
        w = base_w * np.minimum(1.0, scale / np.maximum(residual, 1e-9))
    return {v: solution[index[v]] for v in nodes}
