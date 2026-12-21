"""Résumé lisible d'une analyse (ligne de commande, rapport)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from scanassistant.stitching.align_model import AlignmentResult
from scanassistant.stitching.model import AnalysisResult


def summary_text(result: AnalysisResult) -> str:
    """Texte court : vues, mises de côté, liens, îles, grille, écarts de réglages."""
    r = result
    lines = [
        f"Views: {len(r.views)} found, {len(r.kept)} in the neighbour graph, "
        f"{len(r.set_aside)} set aside",
        f"Pairs: {r.stats.pairs_total} possible, {r.stats.pairs_candidate} tried on full views, "
        f"{sum(p.linked for p in r.pairs)} linked",
    ]
    for entry in r.set_aside:
        extra = f" (of {entry.duplicate_of})" if entry.duplicate_of else ""
        lines.append(
            f"  set aside: {entry.view_id}: {entry.reason.value}{extra} {entry.detail}".rstrip()
        )
    comps = [len(c) for c in r.graph.components]
    lines.append(f"Components: {comps}")
    for island in r.graph.islands:
        lines.append(
            f"  island: {len(island.views)} views ({island.views[0]} .. {island.views[-1]}), "
            f"best link outside {island.best_outside_inliers} matches"
        )
    fragile = sum(link.fragile for link in r.graph.links)
    lines.append(f"Links: {len(r.graph.links)}, {fragile} fragile")
    if r.grid:
        g = r.grid
        lines.append(
            f"Grid: {g.rows} rows x {g.cols} columns, {g.empty_cells} empty cells, "
            f"orientation {g.orientation_deg:.2f} deg, "
            f"steps {g.col_step_px:.0f} x {g.row_step_px:.0f} px "
            f"(spread {g.step_spread:.0%})"
        )
        lines.append(
            f"Shooting order: {g.pattern} (score {g.pattern_score:.0%}, "
            f"adjacent {g.adjacent_pct:.0f}%)"
        )
        for group in g.collisions:
            lines.append(f"  same cell: {', '.join(group)}")
    for gap in r.settings_gaps:
        lines.append(
            f"Setting differs: {gap.name}: "
            + "; ".join(f"{x.value} ({len(x.views)})" for x in gap.groups)
        )
    s = r.stats
    lines.append(
        "Time: "
        + ", ".join(f"{k} {v:.0f}s" for k, v in s.seconds_by_stage.items())
        + f"; workers {s.workers}"
        + (f"; peak memory {s.peak_memory_bytes / 2**30:.1f} GiB" if s.peak_memory_bytes else "")
    )
    for line in r.errors:
        lines.append(f"Error: {line}")
    return "\n".join(lines)


def alignment_text(result: AlignmentResult) -> str:
    """Texte court de l'ajustement : verdict, modèle, résidus, emprise, coutures, vues exclues."""
    r = result
    lines = [
        f"Alignment: {r.verdict.value}"
        + (f" ({'; '.join(r.verdict_reasons)})" if r.verdict_reasons else ""),
        f"Model: {r.model}, distortion b {r.distortion.b:+.5f}, reference view {r.reference_view}, "
        f"{len(r.views)} views placed",
        f"Residual: rms {r.rms_px:.2f} px, median {r.median_px:.2f}, max {r.max_px:.1f}",
    ]
    for f in r.model_fits:
        gain = "" if f.gain_vs_previous is None else f", gain {f.gain_vs_previous:+.1%}"
        extent = "" if f.extent_mpx is None else f", extent {f.extent_mpx:.0f} Mpx"
        lines.append(
            f"  {f.model}{' (chosen)' if f.chosen else ''}: rms {f.rms_px:.3f} px{gain}, scales "
            f"{f.scale_min:.4f} to {f.scale_max:.4f}, anisotropy {f.anisotropy_max:.2%}{extent}"
            + ("" if f.well_conditioned else ", ill-conditioned")
        )
    if r.extent:
        e = r.extent
        lines.append(
            f"Extent: {e.width} x {e.height} px = {e.megapixels:.1f} Mpx, "
            f"covered {e.covered_share:.1%}"
        )
        if e.full_rect:
            x, y, w, h = e.full_rect
            lines.append(
                f"Largest fully covered rectangle: x {x:.0f}, y {y:.0f}, {w:.0f} x {h:.0f} px "
                f"= {w * h / 1e6:.1f} Mpx"
            )
    if r.scale.px_per_mm:
        lines.append(
            f"Scale: {r.scale.px_per_mm:g} px/mm declared, master {r.scale.master_width_mm:.1f} x "
            f"{r.scale.master_height_mm:.1f} mm"
        )
    else:
        lines.append("Scale: none (no declared px/mm)")
    for u in r.unplaced:
        lines.append(f"  not placed: {u.view_id}: {u.reason.value} {u.detail}".rstrip())
    islands = [v.view_id for v in r.views if v.placement != "linked"]
    if islands:
        lines.append(f"Placed by correlation or by hand: {', '.join(islands)}")
    for s in r.seams:
        lines.append(
            f"  seam to check: {s.view_a} - {s.view_b}: rms {s.rms_px:.1f} px, "
            f"median {s.median_px:.1f}, "
            f"{s.reason}, zone x {s.x0:.0f}..{s.x1:.0f} y {s.y0:.0f}..{s.y1:.0f}"
        )
    st = r.stats
    lines.append(
        "Time: "
        + ", ".join(f"{k} {v:.0f}s" for k, v in st.seconds_by_stage.items())
        + f"; {st.n_points} points, {st.iterations} iterations, solver {st.solver}"
        + (f"; peak memory {st.peak_memory_bytes / 2**30:.1f} GiB" if st.peak_memory_bytes else "")
    )
    for line in r.errors:
        lines.append(f"Error: {line}")
    return "\n".join(lines)


def render_text(result: "RenderResult") -> str:  # noqa: UP037
    """Résumé lisible du rendu : taille, photométrie, coutures, durées, mémoire."""
    st = result.stats
    lines = [
        f"Master image: {result.out_path}",
        f"  {result.width} x {result.height} px ({result.megapixels:.1f} Mpx), "
        f"{result.file_bytes / 1024**3:.2f} GiB, {len(result.levels)} levels, "
        f"{len(result.views_rendered)} views",
    ]
    if result.full_rect:
        x, y, w, h = result.full_rect
        lines.append(
            f"  largest fully covered rectangle: x {x:.0f}, y {y:.0f}, {w:.0f} x {h:.0f} px"
        )
    if result.photometry:
        ph = result.photometry
        lines.append(
            f"Photometry: vignetting at the corner "
            f"{', '.join(f'{c:+.1f}' for c in ph.corner_pct)} % "
            f"(R, G, B, {ph.vignetting_source}); pair gap before {ph.before_median_pct:.2f} %, "
            f"after {ph.after_median_pct:.2f} %; mean |residual| per pair median "
            f"{ph.pair_median_pct:.2f} %, p95 {ph.pair_p95_pct:.2f} %; far end of the overlap "
            f"median {ph.pair_end_median_pct:.2f} %, p95 {ph.pair_end_p95_pct:.2f} %"
        )
        if ph.field_view:
            fv = ph.field_view
            lines.append(
                f"  field view {fv.view_id}: {'used' if fv.used else 'set aside'} ({fv.reason})"
            )
        lines.extend(f"  warning: {w}" for w in ph.warnings)
    if result.seams:
        sm = result.seams
        lines.append(
            f"Seams (flat content, {sm.segments} segments, {sm.pairs} pairs): level gap median "
            f"{sm.pair_median_pct:.2f} %, p95 {sm.pair_p95_pct:.2f} %, max {sm.pair_max_pct:.2f} % "
            f"(per segment: median {sm.segment_median_pct:.2f} %, p95 {sm.segment_p95_pct:.2f} %); "
            f"sharpness step median {sm.sharpness_step_median:.2f}, "
            f"p95 {sm.sharpness_step_p95:.2f} (log10)"
        )
    lines.append(
        f"Run: {sum(st.seconds_by_stage.values()):.0f} s ("
        + ", ".join(f"{k} {v:.0f}" for k, v in st.seconds_by_stage.items())
        + f"), {st.megapixels_per_second:.2f} Mpx/s; band {st.band_px} px, {st.workers} workers, "
        f"cache {st.cache_views} views, {st.mean_views_per_block:.1f} views/block; peak memory "
        f"{(st.peak_memory_bytes or 0) / 1024**3:.2f} GiB private "
        f"(planned {st.planned_bytes / 1024**3:.2f}), resident "
        f"{(st.peak_rss_bytes or 0) / 1024**3:.2f} GiB of which mapped files "
        f"{(st.peak_file_bytes or 0) / 1024**3:.2f} GiB"
    )
    lines.extend(f"error: {e}" for e in result.errors)
    return "\n".join(lines)


if TYPE_CHECKING:
    from scanassistant.stitching.render_model import RenderResult
