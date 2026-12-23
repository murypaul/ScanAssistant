"""Fiche de traitement jointe à l'image maître : ce qui a été fait, avec quelles mesures.

Écrite à côté de l'image maître : `<nom>_report.md` (lecture humaine, anglais) et
`<nom>_report.json` (même contenu pour les machines, schéma `SHEET_SCHEMA_VERSION`). Elle rapporte
ce que l'opérateur a déclaré (grille, échelle, vue de champ) sans le vérifier au-delà des données.
Les trois résumés d'étape (`report.py`) y sont repris tels quels : une seule logique de texte.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from scanassistant.stitching import quality, report
from scanassistant.stitching.align_model import AlignmentResult, Unplaced
from scanassistant.stitching.model import AnalysisResult, SetAside
from scanassistant.stitching.params import AlignParams, AnalysisParams, RenderParams
from scanassistant.stitching.quality import Measure, QualityReport
from scanassistant.stitching.render_model import RenderResult
from scanassistant.stitching.versions import software_versions
from scanassistant.utils.atomic import atomic_write_text
from scanassistant.utils.persistence import to_plain

SHEET_SCHEMA_VERSION = 1
SHEET_FORMAT = "scanassistant-processing-sheet"
REPORT_SUFFIX = "_report"


@dataclass(frozen=True)
class DeclaredGrid:
    """Grille déclarée par l'opérateur : un indice, jamais transmis au moteur."""

    rows: int
    cols: int
    pattern: str = "rows"


@dataclass(frozen=True)
class SheetView:
    view_id: str
    path: str
    sha256: str
    width: int
    height: int
    placement: str
    gains: tuple[float, float, float] | None = None
    softer_than_series: float | None = None
    """Retard de netteté relatif à la série (décades de S), positif : plus flou."""


@dataclass(frozen=True)
class ProcessingSheet:
    format: str
    schema_version: int
    created: str
    software: dict[str, str]
    master: dict[str, Any]
    views_folder: str
    views_found: int
    views_used: tuple[SheetView, ...]
    views_set_aside: tuple[SetAside, ...]
    views_not_placed: tuple[Unplaced, ...]
    views_not_rendered: tuple[str, ...]
    geometry: dict[str, Any]
    corrections: dict[str, Any]
    input_checks: tuple[Measure, ...]
    measures: tuple[Measure, ...]
    declared: dict[str, Any]
    run: dict[str, Any]
    files: dict[str, str] = field(default_factory=dict)
    stage_texts: dict[str, str] = field(default_factory=dict)


def sheet_paths(master: Path) -> tuple[Path, Path]:
    """`(<nom>_report.md, <nom>_report.json)` à côté de l'image maître."""
    base = Path(master)
    return (
        base.with_name(base.stem + REPORT_SUFFIX + ".md"),
        base.with_name(base.stem + REPORT_SUFFIX + ".json"),
    )


def build_sheet(
    analysis: AnalysisResult,
    alignment: AlignmentResult,
    render: RenderResult,
    *,
    analysis_params: AnalysisParams,
    align_params: AlignParams,
    render_params: RenderParams,
    declared_grid: DeclaredGrid | None = None,
    qa: QualityReport | None = None,
    files: dict[str, str] | None = None,
) -> ProcessingSheet:
    qa = qa or quality.evaluate(analysis, alignment, render)
    master = Path(render.out_path)
    by_id = {v.view_id: v for v in analysis.views}
    transforms = {v.view_id: v for v in alignment.views}
    gains = {v.view_id: v.gains for v in render.photometry.views} if render.photometry else {}
    softer = {v.view_id: v.relative for v in render.sharpness.views} if render.sharpness else {}
    used = tuple(
        SheetView(
            vid,
            by_id[vid].path,
            by_id[vid].fingerprint,
            by_id[vid].width,
            by_id[vid].height,
            transforms[vid].placement if vid in transforms else "linked",
            gains.get(vid),
            softer.get(vid),
        )
        for vid in render.views_rendered
        if vid in by_id
    )
    rendered = set(render.views_rendered)
    not_rendered = tuple(v.view_id for v in alignment.views if v.view_id not in rendered)
    return ProcessingSheet(
        format=SHEET_FORMAT,
        schema_version=SHEET_SCHEMA_VERSION,
        created=datetime.now().astimezone().isoformat(timespec="seconds"),
        software=software_versions(),
        master=_master_info(master, render, alignment, render_params),
        views_folder=analysis.folder,
        views_found=len(analysis.views),
        views_used=used,
        views_set_aside=analysis.set_aside,
        views_not_placed=alignment.unplaced,
        views_not_rendered=not_rendered,
        geometry=_geometry_info(analysis, alignment),
        corrections=_corrections_info(analysis, render, render_params),
        input_checks=qa.input_checks,
        measures=qa.measures,
        declared=declared_info(declared_grid, analysis, alignment, align_params, render_params),
        run=_run_info(analysis, alignment, render),
        files=files or {},
        stage_texts={
            "analysis": report.summary_text(analysis),
            "alignment": report.alignment_text(alignment),
            "render": report.render_text(render),
        },
    )


def _master_info(
    master: Path, render: RenderResult, alignment: AlignmentResult, params: RenderParams
) -> dict[str, Any]:
    scale = alignment.scale
    return {
        "file": master.name,
        "width": render.width,
        "height": render.height,
        "megapixels": round(render.megapixels, 2),
        "bytes": render.file_bytes,
        "levels": len(render.levels),
        "pixel_format": "RGBA, 16 bits per channel, sRGB profile embedded, unassociated alpha",
        "pixels_sha256": render.pixels_sha256,
        "resampling": "Lanczos (4 lobes), one resampling per view",
        "px_per_mm": scale.px_per_mm,
        "scale": "declared by the operator" if scale.px_per_mm else "none (no declared px/mm)",
        "sharpening": "none",
        "tile_px": params.tile_px,
        "compression": params.compression,
    }


def _geometry_info(analysis: AnalysisResult, alignment: AlignmentResult) -> dict[str, Any]:
    ext = alignment.extent
    chosen = next((f for f in alignment.model_fits if f.chosen), None)
    placement: dict[str, int] = {}
    for v in alignment.views:
        placement[v.placement] = placement.get(v.placement, 0) + 1
    out: dict[str, Any] = {
        "model": alignment.model,
        "model_fits": to_plain(alignment.model_fits),
        "scale_range": None if chosen is None else [chosen.scale_min, chosen.scale_max],
        "reference_view": alignment.reference_view,
        "distortion": {
            "b": alignment.distortion.b,
            "estimated": alignment.distortion.estimated,
            "kind": "radial, one coefficient shared by all views",
        },
        "adjustment": {
            "verdict": alignment.verdict.value,
            "reasons": list(alignment.verdict_reasons),
            "rms_px": alignment.rms_px,
            "median_px": alignment.median_px,
            "max_px": alignment.max_px,
            "points": alignment.stats.n_points,
            "solver": alignment.stats.solver,
        },
        "placement": placement,
        "canvas": None
        if ext is None
        else {
            "width": ext.width,
            "height": ext.height,
            "covered_share": ext.covered_share,
            "full_rect": ext.full_rect,
        },
        "grid": None,
    }
    g = analysis.grid
    if g is not None:
        out["grid"] = {
            "rows": g.rows,
            "cols": g.cols,
            "empty_cells": g.empty_cells,
            "orientation_deg": g.orientation_deg,
            "col_step_px": g.col_step_px,
            "row_step_px": g.row_step_px,
            "step_spread": g.step_spread,
            "shooting_order": g.pattern,
            "found_from": "the neighbour graph (never from file names)",
        }
    return out


def _corrections_info(
    analysis: AnalysisResult, render: RenderResult, params: RenderParams
) -> dict[str, Any]:
    ph = render.photometry
    out: dict[str, Any] = {
        "white_balance": None if analysis.white_balance is None else list(analysis.white_balance),
        "white_balance_source": "median of the camera white balances of the series, one for all",
        "gains": None,
        "vignetting": None,
        "field_view": None,
        "blend": {
            "feather_px": params.feather_px,
            "sharpness_exponent": params.sharp_kappa,
            "rule": "weight = edge ramp squared x 10^(kappa x min(S - S_max, 0)); "
            "no multiband blending, no local correction",
        },
    }
    if ph is None:
        return out
    out["gains"] = {
        "source": "estimated from the overlaps, one per view and channel (reference view = 1)",
        "reference_view": ph.reference_view,
        "pairs": ph.pair_count,
    }
    out["vignetting"] = {
        "source": (
            "measured on the field view" if ph.vignetting_source == "field_view" else "estimated"
        ),
        "terms": len(ph.vignetting[0]) if ph.vignetting else 0,
        "coefficients_rgb": [list(row) for row in ph.vignetting],
        "corner_pct_rgb": list(ph.corner_pct),
    }
    if ph.field_view is not None:
        out["field_view"] = to_plain(ph.field_view)
    out["warnings"] = list(ph.warnings)
    return out


def declared_info(
    grid: DeclaredGrid | None,
    analysis: AnalysisResult,
    alignment: AlignmentResult,
    align_params: AlignParams,
    render_params: RenderParams,
) -> dict[str, Any]:
    found = analysis.grid
    declared: dict[str, Any] = {
        "grid": None if grid is None else to_plain(grid),
        "px_per_mm": align_params.px_per_mm,
        "field_view": render_params.field_view,
        "field_mode": render_params.field_mode if render_params.field_view else None,
        "manual_placements": {k: list(v) for k, v in alignment.manual_placements.items()},
        "note": "Declared by the operator and reported as given; the grid is a hint that is never "
        "passed to the engine, the px/mm is not checked against a ruler.",
    }
    if grid is not None and found is not None:
        declared["grid_agrees"] = (grid.rows, grid.cols) in (
            (found.rows, found.cols),
            (found.cols, found.rows),
        )
    return declared


def _run_info(
    analysis: AnalysisResult, alignment: AlignmentResult, render: RenderResult
) -> dict[str, Any]:
    st = render.stats
    return {
        "seconds": {
            "analysis": dict(analysis.stats.seconds_by_stage),
            "alignment": dict(alignment.stats.seconds_by_stage),
            "render": dict(st.seconds_by_stage),
        },
        "render": {
            "band_px": st.band_px,
            "workers": st.workers,
            "megapixels_per_second": round(st.megapixels_per_second, 3),
            "peak_private_memory_bytes": st.peak_memory_bytes,
            "peak_resident_bytes": st.peak_rss_bytes,
            "reused_from_previous_run": st.reused,
        },
        "errors": {
            "analysis": list(analysis.errors),
            "alignment": list(alignment.errors),
            "render": list(render.errors),
        },
    }


# --- Markdown ------------------------------------------------------------------------------------


def _measure_md(m: Measure) -> list[str]:
    head = f"- **{m.id}** {m.name}: `{m.verdict}`"
    out = [head, f"  - {m.summary}"]
    if m.threshold and m.measured:
        out.append(f"  - Reference: {m.threshold}")
    elif m.threshold:
        out.append(f"  - Would be compared with: {m.threshold}")
    out.extend(f"  - {line}" for line in m.lines)
    return out


def sheet_markdown(sheet: ProcessingSheet) -> str:
    m = sheet.master
    lines = [f"# Processing sheet: {m['file']}", ""]
    lines.append(
        f"Written {sheet.created} by ScanAssistant {sheet.software.get('scanassistant', '?')}. "
        "Companion files: " + ", ".join(f"`{name}`" for name in sheet.files.values()) + "."
        if sheet.files
        else f"Written {sheet.created}."
    )
    lines += ["", "## Master image", ""]
    lines.append(
        f"- {m['width']} x {m['height']} px ({m['megapixels']} Mpx), "
        f"{m['bytes'] / 1024**3:.2f} GiB, "
        f"{m['levels']} pyramid levels, {m['pixel_format']}"
    )
    lines.append(f"- Resampling: {m['resampling']}; sharpening: {m['sharpening']}")
    lines.append(
        f"- Scale: {m['scale']}" + (f" ({m['px_per_mm']:g} px/mm)" if m["px_per_mm"] else "")
    )
    lines.append(f"- Pixel SHA-256 (level 0): `{m['pixels_sha256']}`")

    lines += ["", "## Views", ""]
    lines.append(
        f"- Folder: `{sheet.views_folder}`; {sheet.views_found} views found, "
        f"{len(sheet.views_used)} used, {len(sheet.views_set_aside)} set aside, "
        f"{len(sheet.views_not_placed)} not placed, {len(sheet.views_not_rendered)} not rendered"
    )
    for s in sheet.views_set_aside:
        extra = f" (of {s.duplicate_of})" if s.duplicate_of else ""
        lines.append(f"- Set aside: `{s.view_id}`: {s.reason.value}{extra} {s.detail}".rstrip())
    for u in sheet.views_not_placed:
        lines.append(f"- Not placed: `{u.view_id}`: {u.reason.value} {u.detail}".rstrip())
    for vid in sheet.views_not_rendered:
        lines.append(f"- Placed but not rendered: `{vid}` (see the run errors)")
    lines += [
        "",
        "| View | File | Placement | Gain R / G / B | Softer than series |",
        "|---|---|---|---|---|",
    ]
    for v in sheet.views_used:
        gains = "-" if v.gains is None else " / ".join(f"{g:.4f}" for g in v.gains)
        soft = "-" if v.softer_than_series is None else f"{v.softer_than_series:+.3f}"
        lines.append(f"| {v.view_id} | {v.path} | {v.placement} | {gains} | {soft} |")

    g = sheet.geometry
    adj = g["adjustment"]
    lines += ["", "## Geometry", ""]
    lines.append(
        f"- Model: {g['model']}; reference view `{g['reference_view']}`; placement "
        + ", ".join(f"{k} {n}" for k, n in g["placement"].items())
    )
    lines.append(
        f"- Distortion: radial, b {g['distortion']['b']:+.5f} "
        f"({'estimated' if g['distortion']['estimated'] else 'not estimated'}), shared by all views"
    )
    lines.append(
        f"- Adjustment: {adj['verdict']}; residual rms {adj['rms_px']:.2f} px, median "
        f"{adj['median_px']:.2f}, max {adj['max_px']:.1f} ({adj['points']} points)"
        + (f"; {'; '.join(adj['reasons'])}" if adj["reasons"] else "")
    )
    if g["canvas"]:
        c = g["canvas"]
        lines.append(f"- Canvas {c['width']} x {c['height']} px, covered {c['covered_share']:.1%}")
    if g["grid"]:
        gr = g["grid"]
        lines.append(
            f"- Grid found: {gr['rows']} rows x {gr['cols']} columns, {gr['empty_cells']} empty, "
            f"orientation {gr['orientation_deg']:.2f} deg, steps {gr['col_step_px']:.0f} x "
            f"{gr['row_step_px']:.0f} px, shooting order {gr['shooting_order']}"
        )
    for f in g["model_fits"]:
        lines.append(
            f"  - {f['model']}{' (chosen)' if f['chosen'] else ''}: rms {f['rms_px']:.3f} px, "
            f"scales {f['scale_min']:.4f} to {f['scale_max']:.4f}"
        )

    c = sheet.corrections
    lines += ["", "## Corrections applied", ""]
    wb = c["white_balance"]
    lines.append(
        "- White balance: "
        + ("none" if wb is None else ", ".join(f"{x:.3f}" for x in wb))
        + f" ({c['white_balance_source']})"
    )
    if c["gains"]:
        lines.append(f"- Gains: {c['gains']['source']}; {c['gains']['pairs']} overlapping pairs")
    else:
        lines.append("- Gains: none")
    if c["vignetting"]:
        v = c["vignetting"]
        lines.append(
            f"- Vignetting: {v['source']}, {v['terms']} radial terms per channel, corner "
            + ", ".join(f"{x:+.1f}" for x in v["corner_pct_rgb"])
            + " % (R, G, B)"
        )
    fv = c.get("field_view")
    if fv:
        lines.append(
            f"- Field view `{fv['view_id']}`: {'used' if fv['used'] else 'set aside'} "
            f"({fv['reason']})"
        )
    lines.append(
        f"- Blend: edge ramp {c['blend']['feather_px']:g} px, sharpness exponent "
        f"{c['blend']['sharpness_exponent']:g}; {c['blend']['rule']}"
    )
    lines.extend(f"- Warning: {w}" for w in c.get("warnings", []))

    lines += ["", "## Input checks", ""]
    for m_ in sheet.input_checks:
        lines += _measure_md(m_)
    lines += ["", "## Quality measures", ""]
    for m_ in sheet.measures:
        lines += _measure_md(m_)

    d = sheet.declared
    lines += ["", "## Declared by the operator", ""]
    if d["grid"]:
        agree = d.get("grid_agrees")
        lines.append(
            f"- Grid: {d['grid']['rows']} rows x {d['grid']['cols']} columns, order "
            f"{d['grid']['pattern']}"
            + (
                ""
                if agree is None
                else " (agrees with the grid found)"
                if agree
                else " (differs from the grid found)"
            )
        )
    else:
        lines.append("- Grid: none declared")
    lines.append(
        f"- Scale: {d['px_per_mm']:g} px/mm" if d["px_per_mm"] else "- Scale: none declared"
    )
    if d["field_view"]:
        lines.append(f"- Field view: `{d['field_view']}` ({d['field_mode']})")
    for vid, pos in d["manual_placements"].items():
        lines.append(f"- Placed by hand: `{vid}` at x {pos[0]:.0f}, y {pos[1]:.0f}")
    lines.append(f"- {d['note']}")

    r = sheet.run
    lines += ["", "## Run", ""]
    for stage in ("analysis", "alignment", "render"):
        secs = r["seconds"][stage]
        if secs:
            lines.append(f"- {stage}: " + ", ".join(f"{k} {v:.0f} s" for k, v in secs.items()))
    rr = r["render"]
    mem = rr["peak_private_memory_bytes"]
    lines.append(
        f"- Render: band {rr['band_px']} px, {rr['workers']} workers, "
        f"{rr['megapixels_per_second']} Mpx/s"
        + (f", peak private memory {mem / 1024**3:.1f} GiB" if mem else "")
        + ("; reused from a previous run" if rr["reused_from_previous_run"] else "")
    )
    for stage, errs in r["errors"].items():
        lines.extend(f"- Error ({stage}): {e}" for e in errs)
    lines.append("- Software: " + ", ".join(f"{k} {v}" for k, v in sheet.software.items()))

    lines += ["", "## Stage summaries", ""]
    for name, text in sheet.stage_texts.items():
        lines += [f"### {name.capitalize()}", "", "```text", text, "```", ""]
    return "\n".join(lines).rstrip() + "\n"


def write_sheet(sheet: ProcessingSheet, master: Path) -> tuple[Path, Path]:
    """Écrit `<nom>_report.md` puis `<nom>_report.json`, chacun de façon atomique."""
    md, js = sheet_paths(master)
    atomic_write_text(md, sheet_markdown(sheet))
    atomic_write_text(js, json.dumps(to_plain(sheet), indent=1, ensure_ascii=False) + "\n")
    return md, js
