"""Livrables écrits à côté de l'image maître : fiche de traitement et projet rejouable.

Un seul point d'entrée pour l'écran et la ligne de commande : le même texte, les mêmes mesures.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from scanassistant.journal.journal import Journal
from scanassistant.stitching import project as project_mod
from scanassistant.stitching import sheet as sheet_mod
from scanassistant.stitching.align_model import AlignmentResult
from scanassistant.stitching.model import AnalysisResult
from scanassistant.stitching.params import AlignParams, AnalysisParams, RenderParams
from scanassistant.stitching.render_model import RenderResult
from scanassistant.stitching.sheet import DeclaredGrid


@dataclass(frozen=True)
class Deliverables:
    report_md: Path
    report_json: Path
    project: Path
    seconds: float


def write_deliverables(
    analysis: AnalysisResult,
    alignment: AlignmentResult,
    render: RenderResult,
    *,
    analysis_params: AnalysisParams,
    align_params: AlignParams,
    render_params: RenderParams,
    declared_grid: DeclaredGrid | None = None,
    journal: Journal | None = None,
) -> Deliverables:
    """Écrit `<nom>_project.json`, puis `<nom>_report.md` et `<nom>_report.json` à côté de l'image
    maître, chacun de façon atomique : le projet, de quoi rejouer l'image, passe en premier. Lève
    `OSError` ou `ProjectError` : l'appelant décide si l'absence d'un livrable arrête le travail
    (l'image maître est déjà écrite)."""
    t0 = time.monotonic()
    master = Path(render.out_path)
    md, js = sheet_mod.sheet_paths(master)
    proj = project_mod.project_path(master)
    files = {"report": md.name, "report_json": js.name, "project": proj.name}
    if render.joints_path:
        files["joints"] = Path(render.joints_path).name
    if render.preview_path:
        files["preview"] = Path(render.preview_path).name
    project = project_mod.build_project(
        analysis,
        alignment,
        render,
        analysis_params=analysis_params,
        align_params=align_params,
        render_params=render_params,
        declared=sheet_mod.declared_info(
            declared_grid, analysis, alignment, align_params, render_params
        ),
    )
    project_mod.write_project(project, master)
    sheet = sheet_mod.build_sheet(
        analysis,
        alignment,
        render,
        analysis_params=analysis_params,
        align_params=align_params,
        render_params=render_params,
        declared_grid=declared_grid,
        files=files,
    )
    sheet_mod.write_sheet(sheet, master)
    seconds = time.monotonic() - t0
    if journal is not None:
        journal.log(
            "STITCH",
            "deliverables_written",
            details={"report": md.name, "project": proj.name, "seconds": round(seconds, 2)},
        )
    return Deliverables(md, js, proj, seconds)
