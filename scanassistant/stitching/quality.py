"""Mesures de qualité de l'image maître et contrôle des entrées, calculés sur les résultats déjà
produits par l'analyse, l'ajustement et le rendu (aucun recalcul d'image).

Chaque mesure porte sa valeur, son seuil de référence s'il existe et un verdict d'un mot :
`good`, `to_check`, `bad`, `info` (valeur sans seuil) ou `not_measured` (la donnée manque : mire,
règle, vue de champ... avec la raison). Les seuils qualifient le résultat, ils ne bloquent rien.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from scanassistant.journal.techlog import get_logger
from scanassistant.stitching import geometry
from scanassistant.stitching.align_model import AlignmentResult
from scanassistant.stitching.model import AnalysisResult, SetAsideReason
from scanassistant.stitching.render_model import RenderResult, SharpnessReport, ViewSharpness

GOOD = "good"
TO_CHECK = "to_check"
BAD = "bad"
INFO = "info"
NOT_MEASURED = "not_measured"

QA01_RMS_PX = 1.0
QA01_MAX_PX = 3.0
QA02_SCALE_SPREAD_PCT = 1.0
QA10_MEDIAN_PCT = 0.5
CT01_GAIN_PCT = 2.0
CT03_ENERGY_SHARE = 0.85
"""Une vue dont l'énergie de bande est sous 85 % de celle de la série est signalée (alerte de 15 %
du cahier des charges, à confirmer)."""
CT03_ALERT_DECADES = math.log10(1.0 / CT03_ENERGY_SHARE)
CT03_TILT_DECADES = 0.1
"""Écart entre coins opposés (décades de S) à partir duquel un plan de netteté incliné est noté."""
CT04_CLIPPED_SHARE = 0.01
MIN_ZONE_CELLS = 400
"""Cases communes minimales pour qu'une zone d'une vue compte (16 px de côté chacune)."""
MIN_VIEWS_FOR_SERIES = 3
DUPLICATE_SHIFT_SHARE = 0.05
WORST_CELLS = 40
CORNERS = {0: "top left", 2: "top right", 6: "bottom left", 8: "bottom right"}


@dataclass(frozen=True)
class Measure:
    id: str
    name: str
    verdict: str
    summary: str
    values: dict[str, Any] = field(default_factory=dict)
    threshold: str = ""
    reason: str = ""
    """Pourquoi la mesure manque (verdict `not_measured`)."""
    lines: tuple[str, ...] = ()
    """Détails lisibles : vues ou zones à regarder."""

    @property
    def measured(self) -> bool:
        return self.verdict != NOT_MEASURED


@dataclass(frozen=True)
class QualityReport:
    measures: tuple[Measure, ...]
    """Mesures de l'image rendue, QA-01 à QA-10."""
    input_checks: tuple[Measure, ...]
    """Contrôles des vues, CT-01 à CT-06."""


def not_measured(id_: str, name: str, reason: str, threshold: str = "") -> Measure:
    return Measure(id_, name, NOT_MEASURED, f"not measured: {reason}", {}, threshold, reason)


# --- Netteté (CT-03, QA-07) --------------------------------------------------------------------


def summarise_sharpness(
    sharp: dict[tuple[int, int], list[float]], ids: list[str]
) -> SharpnessReport:
    """Retards de netteté cumulés `(vue, zone) -> [somme, cases]` -> rapport relatif à la série."""
    zones: dict[int, list[float | None]] = {}
    cells: dict[int, int] = {}
    softness: dict[int, float] = {}
    for view in sorted({v for v, _ in sharp}):
        row: list[float | None] = []
        total, count = 0.0, 0
        for z in range(9):
            s, n = sharp.get((view, z), (0.0, 0.0))
            if n >= MIN_ZONE_CELLS:
                row.append(s / n)
                total += s
                count += int(n)
            else:
                row.append(None)
        zones[view], cells[view] = row, count
        if count:
            softness[view] = total / count
    series = (
        float(np.median(list(softness.values()))) if len(softness) >= MIN_VIEWS_FOR_SERIES else None
    )
    views = tuple(
        ViewSharpness(
            ids[v],
            softness.get(v),
            None if series is None or v not in softness else softness[v] - series,
            cells.get(v, 0),
            tuple(zones.get(v, ())),
        )
        for v in range(len(ids))
    )
    zone_median: list[float | None] = []
    for z in range(9):
        column = [r[z] for r in zones.values() if r[z] is not None]
        zone_median.append(
            float(np.median(column)) if len(column) >= MIN_VIEWS_FOR_SERIES else None
        )
    gap: float | None = None
    softer: str | None = None
    for a, b in ((0, 8), (2, 6)):
        za, zb = zone_median[a], zone_median[b]
        if za is None or zb is None:
            continue
        if gap is None or abs(za - zb) > gap:
            gap = abs(za - zb)
            softer = CORNERS[a if za > zb else b]
    return SharpnessReport(
        views, series, tuple(zone_median), gap, softer, sum(cells.values()) if cells else 0
    )


def tilted_corner(sharpness: SharpnessReport | None) -> str | None:
    """Coin le plus flou d'un motif de netteté répété d'une vue à l'autre, ou `None`."""
    if sharpness is None or sharpness.corner_gap is None:
        return None
    return sharpness.softer_corner if sharpness.corner_gap >= CT03_TILT_DECADES else None


def tilt_note(sharpness: SharpnessReport | None) -> str | None:
    """Une phrase de la fiche sur la mise au point, s'il y a un motif répété."""
    corner = tilted_corner(sharpness)
    return None if corner is None else f"Focus softer toward the {corner} of each view"


def flagged_views(sharpness: SharpnessReport) -> list[ViewSharpness]:
    """Vues plus floues que la série de plus de `CT03_ALERT_DECADES`, les plus floues d'abord."""
    out = [v for v in sharpness.views if v.relative is not None and v.relative > CT03_ALERT_DECADES]
    return sorted(out, key=lambda v: -(v.relative or 0.0))


def _energy_pct(decades: float) -> float:
    """Variation d'énergie de bande en % pour un écart de `decades` (négatif : moins d'énergie)."""
    return 100.0 * (10.0 ** (-decades) - 1.0)


def qa07(render: RenderResult) -> Measure:
    name = "Sharpness per view and zone, relative to the series"
    sh = render.sharpness
    threshold = (
        f"view softer than the series by more than {CT03_ENERGY_SHARE:.0%} of its band energy "
        f"({CT03_ALERT_DECADES:.2f} decade); informative, the series is never refused"
    )
    if sh is None or sh.series_median is None:
        return not_measured(
            "QA-07",
            name,
            "fewer than 3 views share enough overlap content to compare",
            threshold,
        )
    flagged = flagged_views(sh)
    measured = [v for v in sh.views if v.relative is not None]
    rel = np.array([v.relative for v in measured], dtype=np.float64)
    lines = [
        f"{v.view_id}: softer than the series by {v.relative:.2f} decade "
        f"(band energy {_energy_pct(v.relative or 0.0):+.0f} %)"
        for v in flagged[:15]
    ]
    lines.append(f"Median lag by zone of the view (3 x 3): {zone_grid_text(sh.zone_median)}")
    note = tilt_note(sh)
    if note:
        lines.append(
            f"Pattern repeated on the views: {note.lower()} "
            f"(corner gap {sh.corner_gap:.2f} decade, shooting plane possibly tilted)"
        )
    summary = (
        f"{len(measured)} views measured, {len(flagged)} softer than the series; "
        f"series median lag {sh.series_median:.3f} decade, "
        f"p95 of the gap {np.percentile(rel, 95):.3f}"
    )
    return Measure(
        "QA-07",
        name,
        TO_CHECK if flagged else GOOD,
        summary,
        {
            "views_measured": len(measured),
            "views_flagged": len(flagged),
            "series_median_lag_decades": round(sh.series_median, 4),
            "relative_p95_decades": round(float(np.percentile(rel, 95)), 4),
            "relative_max_decades": round(float(rel.max()), 4),
            "corner_gap_decades": None if sh.corner_gap is None else round(sh.corner_gap, 4),
            "softer_corner": sh.softer_corner,
            "zone_median_lag_decades": [None if v is None else round(v, 4) for v in sh.zone_median],
            "cells": sh.cells,
        },
        threshold,
        lines=tuple(lines),
    )


def zone_grid_text(values: Iterable[float | None]) -> str:
    """Les neuf zones en trois lignes, `-` pour une zone non mesurée."""
    cells = ["-" if v is None else f"{v:.3f}" for v in values]
    return " / ".join(" ".join(cells[i : i + 3]) for i in (0, 3, 6))


def ct03(render: RenderResult) -> Measure:
    name = "Sharpness of each view against the series"
    sh = render.sharpness
    if sh is None or sh.series_median is None:
        return not_measured(
            "CT-03", name, "fewer than 3 views share enough overlap content to compare"
        )
    flagged = flagged_views(sh)
    note = tilt_note(sh)
    parts = [f"{len(flagged)} view(s) softer than the series"]
    if note:
        parts.append(note.lower())
    lines = tuple(f"{v.view_id}: {v.relative:.2f} decade softer" for v in flagged[:15])
    return Measure(
        "CT-03",
        name,
        TO_CHECK if flagged or note else GOOD,
        "; ".join(parts),
        {"views_flagged": len(flagged), "tilt_note": note},
        f"{CT03_ALERT_DECADES:.2f} decade (15 % of band energy); informative",
        lines=lines,
    )


# --- Ajustement (QA-01, QA-02, QA-09) ---------------------------------------------------------


def qa01(alignment: AlignmentResult) -> Measure:
    rms, mx = alignment.rms_px, alignment.max_px
    verdict = GOOD if rms <= QA01_RMS_PX and mx <= QA01_MAX_PX else TO_CHECK
    if rms > QA01_MAX_PX:
        verdict = BAD
    return Measure(
        "QA-01",
        "Registration error at the joins (adjustment residuals)",
        verdict,
        f"rms {rms:.2f} px, median {alignment.median_px:.2f}, max {mx:.1f}",
        {
            "rms_px": round(rms, 4),
            "median_px": round(alignment.median_px, 4),
            "max_px": round(mx, 3),
            "points": alignment.stats.n_points,
        },
        f"rms <= {QA01_RMS_PX:g} px, max <= {QA01_MAX_PX:g} px (flat object)",
    )


def _grid_steps(
    analysis: AnalysisResult, alignment: AlignmentResult
) -> tuple[list[float], list[float]] | None:
    if analysis.grid is None:
        return None
    centre = {v.view_id: np.array(v.center) for v in alignment.views}
    at = {(c.row, c.col): c.view_id for c in analysis.grid.cells}
    along_cols: list[float] = []
    along_rows: list[float] = []
    for (r, c), vid in at.items():
        if vid not in centre:
            continue
        right, below = at.get((r, c + 1)), at.get((r + 1, c))
        if right in centre:
            along_cols.append(float(np.linalg.norm(centre[right] - centre[vid])))
        if below in centre:
            along_rows.append(float(np.linalg.norm(centre[below] - centre[vid])))
    return along_cols, along_rows


def _dispersion(steps: list[float]) -> tuple[float, float] | None:
    if len(steps) < 3:
        return None
    arr = np.array(steps)
    return float(arr.mean()), float(100.0 * arr.std() / arr.mean())


def qa02(analysis: AnalysisResult, alignment: AlignmentResult) -> Measure:
    name = "Scale uniformity and step regularity between neighbouring views"
    threshold = f"scale spread <= {QA02_SCALE_SPREAD_PCT:g} % (FADGI 4 stars); steps reported"
    scales = [v.scale for v in alignment.views]
    if len(scales) < 2:
        return not_measured("QA-02", name, "fewer than 2 placed views", threshold)
    spread = 100.0 * (max(scales) - min(scales)) / float(np.mean(scales))
    values: dict[str, Any] = {
        "model": alignment.model,
        "scale_spread_pct": round(spread, 3),
        "scale_min": round(min(scales), 5),
        "scale_max": round(max(scales), 5),
    }
    lines: list[str] = []
    parts = [f"scale spread {spread:.2f} % ({alignment.model} model)"]
    steps = _grid_steps(analysis, alignment)
    if steps is None:
        lines.append(
            "Centre distances between neighbours: not measured (no grid, no defined neighbours)"
        )
    else:
        for label, tag, key in (
            ("between columns", "cols", steps[0]),
            ("between rows", "rows", steps[1]),
        ):
            disp = _dispersion(key)
            if disp is None:
                lines.append(
                    f"Centre distances {label}: not measured (fewer than 3 neighbouring pairs)"
                )
                continue
            values[f"step_{tag}_mean_px"] = round(disp[0], 1)
            values[f"step_{tag}_spread_pct"] = round(disp[1], 2)
            parts.append(f"centre distance {label} {disp[0]:.0f} px, spread {disp[1]:.1f} %")
    scale = alignment.scale
    lines.append(
        "Absolute scale: not measured (no ruler or chart in the views); "
        + (
            f"{scale.px_per_mm:g} px/mm declared by the operator, not checked"
            if scale.px_per_mm
            else "no px/mm declared, the master image is without scale"
        )
    )
    return Measure(
        "QA-02",
        name,
        GOOD if spread <= QA02_SCALE_SPREAD_PCT else TO_CHECK,
        "; ".join(parts),
        values,
        threshold,
        lines=tuple(lines),
    )


def qa09(alignment: AlignmentResult) -> Measure:
    name = "Residual parallax at the joins (local disagreement)"
    threshold = "map and maximum reported; no local warping in the master image"
    dis = alignment.disagreement
    if dis is None or not dis.cells:
        return not_measured(
            "QA-09", name, "the adjustment kept no point-level residuals", threshold
        )
    worst = sorted(dis.cells, key=lambda c: -c.max_px)
    top = worst[0]
    cell = dis.cell_px
    bad_cells = [c for c in dis.cells if c.over > 0]
    rejected_share = dis.rejected_points / max(dis.n_points, 1)
    over_share = dis.over_points / max(dis.n_points, 1)
    lines = [
        f"cell x {c.x * cell}..{(c.x + 1) * cell} y {c.y * cell}..{(c.y + 1) * cell}: max "
        f"{c.max_px:.1f} px, {c.over}/{c.n_points} points over {dis.over_px:g} px, "
        f"{c.rejected} rejected"
        for c in worst[:8]
        if c.over or c.rejected
    ]
    lines.append(
        "Relief height from the disagreement: not computed (needs the base between views and the "
        "shooting mode)"
    )
    return Measure(
        "QA-09",
        name,
        INFO,
        f"max {top.max_px:.1f} px; {len(bad_cells)} of {len(dis.cells)} cells ({cell} px) hold a "
        f"point over {dis.over_px:g} px; {rejected_share:.1%} of points rejected, "
        f"{over_share:.2%} over {dis.over_px:g} px",
        {
            "max_px": round(top.max_px, 2),
            "worst_cell_x": top.x * cell,
            "worst_cell_y": top.y * cell,
            "cell_px": cell,
            "cells": len(dis.cells),
            "cells_over": len(bad_cells),
            "points": dis.n_points,
            "rejected_points": dis.rejected_points,
            "rejected_share": round(rejected_share, 5),
            "over_share": round(over_share, 5),
            "over_px": dis.over_px,
            "map": [
                {
                    "x": c.x * cell,
                    "y": c.y * cell,
                    "points": c.n_points,
                    "max_px": round(c.max_px, 2),
                    "rejected": c.rejected,
                    "over": c.over,
                }
                for c in worst[:WORST_CELLS]
            ],
        },
        threshold,
        lines=tuple(lines),
    )


# --- Couverture (QA-08, CT-05) -----------------------------------------------------------------


def _holes(
    alignment: AlignmentResult, rendered: set[str] | None, cell_px: int = 64
) -> list[tuple[float, float, float, float, float]]:
    """Trous de couverture entourés de vues : `(x, y, largeur, hauteur, aire)` en pixels maîtres."""
    b = alignment.distortion.b
    polys = []
    for v in alignment.views:
        if rendered is not None and v.view_id not in rendered:
            continue
        h = np.array(v.matrix, dtype=np.float64).reshape(3, 3)
        try:
            polys.append(geometry.footprint(h, v.width, v.height, b))
        except ValueError:
            continue
    if not polys:
        return []
    box, mask, cell = geometry.coverage_mask(polys, cell_px=cell_px)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        (mask == 0).astype(np.uint8), connectivity=4
    )
    border = np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]])
    outside = {int(k) for k in np.unique(border)}
    out = []
    for k in range(1, count):  # 0 : les cases couvertes
        if k in outside:
            continue
        x, y, w, h_, n = (int(stats[k, i]) for i in range(5))
        out.append(
            (
                box[0] + (x - 1) * cell,
                box[1] + (y - 1) * cell,
                w * cell,
                h_ * cell,
                n * cell * cell,
            )
        )
    return sorted(out, key=lambda t: -t[4])


def _coincident(alignment: AlignmentResult, rendered: set[str] | None) -> list[tuple[str, str]]:
    views = [v for v in alignment.views if rendered is None or v.view_id in rendered]
    out = []
    for i, a in enumerate(views):
        for b in views[i + 1 :]:
            limit = DUPLICATE_SHIFT_SHARE * min(a.width, b.width)
            if math.dist(a.center, b.center) < limit:
                out.append((a.view_id, b.view_id))
    return out


def qa08(
    analysis: AnalysisResult, alignment: AlignmentResult, render: RenderResult | None
) -> Measure:
    name = "Missing zone or visible duplicate"
    rendered = set(render.views_rendered) if render is not None else None
    holes = _holes(alignment, rendered)
    twins = _coincident(alignment, rendered)
    duplicates = [s for s in analysis.set_aside if s.reason is SetAsideReason.DUPLICATE]
    empty = analysis.grid.empty_cells if analysis.grid is not None else None
    lines = [
        f"hole x {x:.0f}..{x + w:.0f} y {y:.0f}..{y + h:.0f} px ({area / 1e6:.2f} Mpx)"
        for x, y, w, h, area in holes[:10]
    ]
    lines += [f"placed twice at the same position: {a}, {b}" for a, b in twins[:10]]
    lines += [f"set aside as duplicate: {s.view_id} (of {s.duplicate_of})" for s in duplicates[:10]]
    if empty:
        lines.append(f"{empty} empty cell(s) in the grid found (positions without a view)")
    bad = bool(holes or twins)
    parts = [f"{len(holes)} hole(s) inside the covered area", f"{len(twins)} visible duplicate(s)"]
    if duplicates:
        parts.append(f"{len(duplicates)} duplicate(s) set aside")
    return Measure(
        "QA-08",
        name,
        TO_CHECK if bad else GOOD,
        ", ".join(parts),
        {
            "holes": len(holes),
            "holes_mpx": round(sum(h[4] for h in holes) / 1e6, 4),
            "visible_duplicates": len(twins),
            "duplicates_set_aside": len(duplicates),
            "empty_grid_cells": empty,
        },
        "none",
        lines=tuple(lines),
    )


# --- Photométrie (QA-10, QA-06) ----------------------------------------------------------------


def qa10(render: RenderResult) -> Measure:
    name = "Photometric gap at the seams, after compensation"
    threshold = f"median of the mean gaps per pair <= {QA10_MEDIAN_PCT:g} %; p95 reported"
    sm = render.seams
    if sm is None or sm.pairs == 0:
        return not_measured(
            "QA-10",
            name,
            "no seam segment with at least 5 flat cells (content too textured along the seams)",
            threshold,
        )
    lines = [f"{a} - {b}: {pct:.2f} %" for a, b, pct in sm.pairs_over[:15]]
    if len(sm.pairs_over) > 15:
        lines.append(f"... {len(sm.pairs_over) - 15} more pair(s) above {QA10_MEDIAN_PCT:g} %")
    return Measure(
        "QA-10",
        name,
        GOOD if sm.pair_median_pct <= QA10_MEDIAN_PCT else TO_CHECK,
        f"median {sm.pair_median_pct:.2f} %, p95 {sm.pair_p95_pct:.2f} %, max "
        f"{sm.pair_max_pct:.2f} %; {sm.pairs_over_half_pct} of {sm.pairs} pairs above "
        f"{QA10_MEDIAN_PCT:g} %",
        {
            "pair_median_pct": round(sm.pair_median_pct, 4),
            "pair_p95_pct": round(sm.pair_p95_pct, 4),
            "pair_max_pct": round(sm.pair_max_pct, 4),
            "pairs": sm.pairs,
            "pairs_over": sm.pairs_over_half_pct,
            "segments": sm.segments,
            "flat_share": round(sm.flat_share, 4),
            "min_flat_cells_per_segment": 5,
        },
        threshold,
        lines=tuple(lines),
    )


def qa06(render: RenderResult) -> Measure:
    name = "Luminance uniformity"
    threshold = "FADGI 4 stars: < 1 % (standard deviation over mean L*)"
    fv = render.photometry.field_view if render.photometry is not None else None
    if fv is None:
        reason = "no field view given (the overlaps do not measure luminance uniformity)"
    else:
        reason = (
            f"one field view given ({fv.view_id}, {'used' if fv.used else 'set aside'}): "
            "cross-validation needs two or more, and the view that corrects is never reused "
            "to measure"
        )
    return not_measured("QA-06", name, reason, threshold)


def not_measured_with_chart() -> list[Measure]:
    return [
        not_measured(
            "QA-03",
            "Straightness and orthogonality",
            "no straight line of known shape declared (ruler or chart)",
            "deflection <= 0.1 % of the length",
        ),
        not_measured(
            "QA-04",
            "Effective resolution and its uniformity",
            "no resolution chart or slanted edge in the views",
            "SFR10, SFR50, Max SFR per edge",
        ),
        not_measured(
            "QA-05",
            "Colour accuracy",
            "no colour chart in the views",
            "FADGI 4 stars: mean dE2000 < 2",
        ),
    ]


# --- Contrôle des entrées ----------------------------------------------------------------------


def ct01(analysis: AnalysisResult, render: RenderResult) -> Measure:
    name = "Setting changes and exposure drift between views"
    gaps = analysis.settings_gaps
    lines = [
        f"{g.name}: " + "; ".join(f"{x.value} ({len(x.views)})" for x in g.groups) for g in gaps
    ]
    values: dict[str, Any] = {"setting_gaps": len(gaps)}
    flagged: list[tuple[str, float]] = []
    if render.photometry is not None and render.photometry.views:
        lum = {v.view_id: float(np.mean(v.gains)) for v in render.photometry.views}
        med = float(np.median(list(lum.values())))
        dev = {k: 100.0 * (g / med - 1.0) for k, g in lum.items()}
        flagged = sorted(
            ((k, d) for k, d in dev.items() if abs(d) > CT01_GAIN_PCT), key=lambda kd: -abs(kd[1])
        )
        values.update(
            gain_min_pct=round(min(dev.values()), 2),
            gain_max_pct=round(max(dev.values()), 2),
            gain_flagged=len(flagged),
        )
        lines += [f"{k}: gain {d:+.1f} % against the series median" for k, d in flagged[:15]]
    summary = f"{len(gaps)} setting(s) differ between views"
    if "gain_flagged" in values:
        summary += (
            f"; gains {values['gain_min_pct']:+.1f} to {values['gain_max_pct']:+.1f} %, "
            f"{len(flagged)} beyond {CT01_GAIN_PCT:g} %"
        )
    else:
        lines.append("Exposure drift: not measured (no photometry)")
    return Measure(
        "CT-01",
        name,
        TO_CHECK if gaps or flagged else GOOD,
        summary,
        values,
        f"gain gap > {CT01_GAIN_PCT:g} % flagged",
        lines=tuple(lines),
    )


def ct02(analysis: AnalysisResult, alignment: AlignmentResult) -> Measure:
    links = analysis.graph.links
    fragile = sum(link.fragile for link in links)
    islands = analysis.graph.islands
    rejected = [p for p in alignment.pairs if not p.used]
    lines = [f"island: {len(i.views)} views ({i.views[0]} .. {i.views[-1]})" for i in islands]
    lines += [
        f"not placed: {u.view_id}: {u.reason.value} {u.detail}".rstrip() for u in alignment.unplaced
    ]
    lines += [
        f"pair left out of the adjustment: {p.view_a} - {p.view_b} "
        f"({p.rejected_reason or 'residual'})"
        for p in rejected[:10]
    ]
    bad = bool(islands or alignment.unplaced or rejected)
    return Measure(
        "CT-02",
        "Links between neighbouring views",
        TO_CHECK if bad else GOOD,
        f"{len(links)} links, {fragile} fragile, {len(islands)} island(s), "
        f"{len(alignment.unplaced)} view(s) not placed, {len(rejected)} pair(s) left out",
        {
            "links": len(links),
            "fragile": fragile,
            "islands": len(islands),
            "unplaced": len(alignment.unplaced),
            "pairs_left_out": len(rejected),
        },
        "fragile below 100 matches; link refused below the engine threshold",
        lines=tuple(lines),
    )


def ct04(analysis: AnalysisResult) -> Measure:
    name = "Burnt highlights on the RAW mosaic"
    known = [s for s in analysis.view_stats if s.sensor_clipped_share is not None]
    if not known:
        return not_measured("CT-04", name, "no RAW mosaic measured (raster views)")
    hot = sorted(
        (s for s in known if (s.sensor_clipped_share or 0.0) > CT04_CLIPPED_SHARE),
        key=lambda s: -(s.sensor_clipped_share or 0.0),
    )
    return Measure(
        "CT-04",
        name,
        TO_CHECK if hot else GOOD,
        f"{len(hot)} of {len(known)} views with more than {CT04_CLIPPED_SHARE:.0%} "
        "clipped photosites",
        {"views_measured": len(known), "views_clipped": len(hot)},
        f"> {CT04_CLIPPED_SHARE:.0%} of photosites",
        lines=tuple(f"{s.view_id}: {s.sensor_clipped_share:.1%} clipped" for s in hot[:15]),
    )


def ct05(qa08_measure: Measure) -> Measure:
    return Measure(
        "CT-05",
        "Duplicates and coverage holes",
        qa08_measure.verdict,
        qa08_measure.summary,
        dict(qa08_measure.values),
        qa08_measure.threshold,
        lines=qa08_measure.lines,
    )


def ct06() -> Measure:
    return not_measured(
        "CT-06",
        "Declared geometry against estimated geometry",
        "the engine takes no declared geometry (only a grid hint and a px/mm scale)",
    )


def _guarded(id_: str, name: str, compute: Callable[[], Measure]) -> Measure:
    """Une mesure qui échoue est notée non mesurée : les autres, la fiche et le projet restent."""
    try:
        return compute()
    except Exception as exc:  # noqa: BLE001 - donnée imparfaite : écartée et signalée
        get_logger().exception("quality measure %s failed", id_)
        return not_measured(id_, name, f"measurement failed ({type(exc).__name__}: {exc})")


def evaluate(
    analysis: AnalysisResult, alignment: AlignmentResult, render: RenderResult
) -> QualityReport:
    """Toutes les mesures et tous les contrôles d'entrée d'un assemblage rendu."""
    m08 = _guarded("QA-08", "Missing zone or duplicate", lambda: qa08(analysis, alignment, render))
    measures = (
        _guarded("QA-01", "Registration error", lambda: qa01(alignment)),
        _guarded("QA-02", "Scale uniformity", lambda: qa02(analysis, alignment)),
        *not_measured_with_chart(),
        _guarded("QA-06", "Luminance uniformity", lambda: qa06(render)),
        _guarded("QA-07", "Sharpness per view and zone", lambda: qa07(render)),
        m08,
        _guarded("QA-09", "Residual parallax at the joins", lambda: qa09(alignment)),
        _guarded("QA-10", "Photometric gap at the seams", lambda: qa10(render)),
    )
    checks = (
        _guarded("CT-01", "Setting changes and exposure drift", lambda: ct01(analysis, render)),
        _guarded("CT-02", "Links between views", lambda: ct02(analysis, alignment)),
        _guarded("CT-03", "Sharpness of each view", lambda: ct03(render)),
        _guarded("CT-04", "Burnt highlights", lambda: ct04(analysis)),
        _guarded("CT-05", "Duplicates and coverage holes", lambda: ct05(m08)),
        ct06(),
    )
    return QualityReport(measures, checks)
