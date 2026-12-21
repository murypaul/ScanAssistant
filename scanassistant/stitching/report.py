"""Résumé lisible d'une analyse (ligne de commande, rapport)."""

from __future__ import annotations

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
