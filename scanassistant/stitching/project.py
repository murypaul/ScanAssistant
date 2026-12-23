"""Projet rejouable d'un assemblage : format JSON ouvert, écriture et rejeu.

Le projet (`<nom>_project.json`, à côté de l'image maître) garde de quoi régénérer l'image maître
à l'identique sans réanalyse ni réajustement : les vues sources avec leur empreinte SHA-256, la
balance des blancs, la géométrie (matrice de chaque vue, distorsion, taille du canevas), la
photométrie (gain de chaque vue, vignetage), les paramètres de rendu, les versions du logiciel et
des bibliothèques. Il se lit sans ScanAssistant (format décrit dans `PROJECT_DESCRIPTION`, copié
dans le fichier). Le rejeu vérifie les empreintes, rend avec les valeurs enregistrées et compare
l'empreinte des pixels du résultat à celle de l'original.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from scanassistant.core.longtask import CancelToken, TaskEvent
from scanassistant.stitching.align_model import (
    ALIGN_SCHEMA_VERSION,
    AlignmentResult,
    AlignVerdict,
    Distortion,
    Extent,
    ScaleInfo,
    ViewTransform,
)
from scanassistant.stitching.model import (
    SCHEMA_VERSION,
    AnalysisResult,
    NeighbourGraph,
    ViewSource,
)
from scanassistant.stitching.params import AlignParams, AnalysisParams, RenderParams
from scanassistant.stitching.render import render
from scanassistant.stitching.render_model import PhotometrySummary, RenderResult
from scanassistant.stitching.versions import software_versions, version_differences
from scanassistant.utils.atomic import atomic_write_text
from scanassistant.utils.persistence import from_plain, to_plain
from scanassistant.utils.workcache import file_fingerprint

PROJECT_FORMAT = "scanassistant-stitch-project"
PROJECT_VERSION = 1
PROJECT_SUFFIX = "_project.json"

PROJECT_DESCRIPTION = (
    "Replayable stitching project. 'views' lists the source files (path relative to the views "
    "folder, SHA-256 of the file). 'geometry.views[].matrix' is the 3 x 3 matrix, row by row, "
    "that sends the distortion-corrected, centred pixel of a view to the master image; "
    "'geometry.distortion.b' is the shared radial coefficient. 'photometry' holds one gain per "
    "view and channel and the radial vignetting coefficients (exp(v2 r^2 + v4 r^4 + ...), r in "
    "half-diagonals). 'output.pixels_sha256' is the SHA-256 of the master level-0 pixels (RGBA, "
    "16 bits little-endian, rows from top to bottom, no header). Replaying renders the same views "
    "with these values and checks that hash."
)


class ProjectError(Exception):
    """Projet illisible, vue modifiée ou absente, destination refusée : message court, clair."""


@dataclass(frozen=True)
class ProjectView:
    view_id: str
    path: str
    sha256: str
    size_bytes: int
    width: int
    height: int
    kind: str


@dataclass(frozen=True)
class ProjectGeometry:
    model: str
    reference_view: str
    input_key: str
    frame_origin: tuple[float, float]
    distortion: Distortion
    extent: Extent
    scale: ScaleInfo
    views: tuple[ViewTransform, ...]


@dataclass(frozen=True)
class ProjectOutput:
    file: str
    width: int
    height: int
    pixels_sha256: str
    pixel_format: str = "RGBA 16 bits little-endian, rows top to bottom, level 0"


@dataclass(frozen=True)
class Project:
    format: str
    format_version: int
    description: str
    created: str
    software: dict[str, str]
    views_folder: str
    views: tuple[ProjectView, ...]
    white_balance: tuple[float, ...] | None
    geometry: ProjectGeometry
    photometry: PhotometrySummary
    render_params: RenderParams
    output: ProjectOutput
    analysis_params: dict[str, Any] = field(default_factory=dict)
    align_params: dict[str, Any] = field(default_factory=dict)
    """Paramètres de l'analyse et de l'ajustement : gardés pour mémoire, le rejeu n'en use pas."""
    declared: dict[str, Any] = field(default_factory=dict)


def project_path(master: Path) -> Path:
    base = Path(master)
    return base.with_name(base.stem + PROJECT_SUFFIX)


def build_project(
    analysis: AnalysisResult,
    alignment: AlignmentResult,
    result: RenderResult,
    *,
    analysis_params: AnalysisParams,
    align_params: AlignParams,
    render_params: RenderParams,
    declared: dict[str, Any] | None = None,
) -> Project:
    """Projet d'un rendu terminé. `ProjectError` si le rendu n'a pas gardé tout le nécessaire."""
    if result.photometry is None or not result.pixels_sha256 or alignment.extent is None:
        raise ProjectError("the render result lacks the photometry or the pixel hash")
    by_id = {v.view_id: v for v in analysis.views}
    rendered = set(result.views_rendered)
    transforms = tuple(v for v in alignment.views if v.view_id in rendered)
    missing = [vid for vid in result.views_rendered if vid not in by_id]
    if missing or not all(by_id[vid].fingerprint for vid in result.views_rendered):
        raise ProjectError("a rendered view has no fingerprint")
    views = tuple(
        ProjectView(
            vid,
            by_id[vid].path,
            by_id[vid].fingerprint,
            by_id[vid].size_bytes,
            by_id[vid].width,
            by_id[vid].height,
            by_id[vid].kind,
        )
        for vid in result.views_rendered
    )
    return Project(
        format=PROJECT_FORMAT,
        format_version=PROJECT_VERSION,
        description=PROJECT_DESCRIPTION,
        created=datetime.now().astimezone().isoformat(timespec="seconds"),
        software=software_versions(),
        views_folder=analysis.folder,
        views=views,
        white_balance=analysis.white_balance,
        geometry=ProjectGeometry(
            alignment.model,
            alignment.reference_view,
            alignment.input_key,
            alignment.frame_origin,
            alignment.distortion,
            alignment.extent,
            alignment.scale,
            transforms,
        ),
        photometry=result.photometry,
        render_params=render_params,
        output=ProjectOutput(
            Path(result.out_path).name, result.width, result.height, result.pixels_sha256
        ),
        analysis_params=to_plain(analysis_params),
        align_params=to_plain(align_params),
        declared=declared or {},
    )


def write_project(project: Project, master: Path) -> Path:
    """Écrit `<nom>_project.json` de façon atomique."""
    path = project_path(master)
    atomic_write_text(path, json.dumps(to_plain(project), indent=1, ensure_ascii=False) + "\n")
    return path


def load_project(path: Path) -> Project:
    """Relit un projet ; `ProjectError` s'il n'est pas lisible par cette version."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProjectError(f"cannot read the project {Path(path).name}: {exc}") from exc
    if not isinstance(data, dict) or data.get("format") != PROJECT_FORMAT:
        raise ProjectError(f"{Path(path).name} is not a ScanAssistant stitching project")
    version = data.get("format_version")
    if not isinstance(version, int) or version > PROJECT_VERSION:
        raise ProjectError(
            f"project format version {version} is newer than {PROJECT_VERSION}, "
            "the one this version reads"
        )
    try:
        return from_plain(Project, data)
    except (KeyError, TypeError, ValueError) as exc:
        raise ProjectError(f"the project {Path(path).name} is incomplete: {exc!r}") from exc


def verify_views(
    project: Project,
    folder: Path,
    *,
    workers: int = 8,
    cancel: CancelToken | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[str]:
    """Constats d'écart entre les vues du dossier et celles du projet (liste vide : tout concorde).

    Une vue absente ou de taille différente est signalée sans calcul ; le reste est comparé par
    SHA-256."""
    folder = Path(folder)
    problems: list[str] = []
    to_hash: list[ProjectView] = []
    for view in project.views:
        path = folder / view.path
        if not path.is_file():
            problems.append(f"missing: {view.path}")
        elif path.stat().st_size != view.size_bytes:
            problems.append(
                f"modified: {view.path} (size {path.stat().st_size} bytes, "
                f"recorded {view.size_bytes})"
            )
        else:
            to_hash.append(view)
    done = 0

    def check(view: ProjectView) -> str | None:
        if cancel is not None:
            cancel.raise_if_cancelled()
        return None if file_fingerprint(folder / view.path) == view.sha256 else view.path

    with ThreadPoolExecutor(max_workers=max(workers, 1)) as pool:
        for view, bad in zip(to_hash, pool.map(check, to_hash), strict=True):
            done += 1
            if on_progress is not None:
                on_progress(done, len(to_hash))
            if bad is not None:
                problems.append(f"modified: {view.path} (SHA-256 differs from the project)")
    return problems


@dataclass(frozen=True)
class ReplayResult:
    render: RenderResult
    identical: bool
    expected_sha256: str
    version_differences: tuple[str, ...] = ()


def _analysis_of(project: Project, folder: Path) -> AnalysisResult:
    views = tuple(
        ViewSource(v.view_id, v.path, v.kind, v.width, v.height, v.size_bytes, 0, v.sha256)
        for v in project.views
    )
    ids = tuple(v.view_id for v in project.views)
    return AnalysisResult(
        schema_version=SCHEMA_VERSION,
        folder=str(folder),
        white_balance=project.white_balance,
        views=views,
        view_stats=(),
        kept=ids,
        set_aside=(),
        pairs=(),
        graph=NeighbourGraph(ids, (), (ids,), ()),
        positions=(),
        grid=None,
        settings_gaps=(),
    )


def _alignment_of(project: Project, folder: Path) -> AlignmentResult:
    g = project.geometry
    return AlignmentResult(
        schema_version=ALIGN_SCHEMA_VERSION,
        input_key=g.input_key,
        folder=str(folder),
        model=g.model,
        reference_view=g.reference_view,
        frame_origin=g.frame_origin,
        distortion=g.distortion,
        views=g.views,
        unplaced=(),
        model_fits=(),
        extent=g.extent,
        rms_px=0.0,
        median_px=0.0,
        max_px=0.0,
        pairs=(),
        view_residuals=(),
        seams=(),
        verdict=AlignVerdict.GOOD,
        verdict_reasons=(),
        scale=g.scale,
    )


def replay(
    project: Project,
    out: Path,
    *,
    folder: Path | None = None,
    work: Path | None = None,
    workers: int | None = None,
    band_px: int | None = None,
    memory_target_gib: float | None = None,
    overwrite: bool = False,
    on_event: Callable[[TaskEvent], None] | None = None,
    cancel: CancelToken | None = None,
) -> ReplayResult:
    """Régénère l'image maître `out` depuis `project` : aucune analyse, aucun ajustement.

    `folder` : dossier des vues (par défaut celui du projet). `work` : dossier de travail (par
    défaut un dossier temporaire à côté de `out`, supprimé à la fin). Lève `ProjectError` si une
    vue est absente ou modifiée, ou si la destination est refusée. Les réglages de mémoire, de
    fils et de bande ne changent pas les pixels : ils viennent des arguments, non du projet. Un
    fichier de sortie existant n'est remplacé que si `overwrite`."""
    folder = Path(folder or project.views_folder).resolve()
    out = Path(out).resolve()
    if not folder.is_dir():
        raise ProjectError(f"views folder not found: {folder}")
    if out == folder or folder in out.parents:
        raise ProjectError("the output must not be inside the views folder")
    if any((folder / v.path).resolve() == out for v in project.views):
        raise ProjectError("the output file would overwrite a view")
    if out.exists() and not overwrite:
        raise ProjectError(f"{out.name} already exists: choose another name or allow overwriting")
    problems = verify_views(project, folder, cancel=cancel)
    if problems:
        shown = "; ".join(problems[:5]) + (
            f"; and {len(problems) - 5} more" if len(problems) > 5 else ""
        )
        raise ProjectError(f"the views do not match the project: {shown}")
    out.parent.mkdir(parents=True, exist_ok=True)
    own_work = work is None
    work_dir = (
        Path(tempfile.mkdtemp(prefix=f".{out.stem}_replay_", dir=out.parent))
        if own_work
        else Path(work)
    )
    if work_dir.resolve() == folder or folder in work_dir.resolve().parents:
        raise ProjectError("the work folder must be outside the views folder")
    params = replace(
        project.render_params,
        workers=workers,
        band_px=band_px,
        cache_views=None,
        memory_target_gib=memory_target_gib,
    )
    try:
        result = render(
            _analysis_of(project, folder),
            _alignment_of(project, folder),
            work_dir,
            out,
            params,
            folder=folder,
            on_event=on_event,
            cancel=cancel,
            photometry_fixed=project.photometry,
        )
    finally:
        if own_work:
            shutil.rmtree(work_dir, ignore_errors=True)
    return ReplayResult(
        result,
        result.pixels_sha256 == project.output.pixels_sha256,
        project.output.pixels_sha256,
        tuple(version_differences(project.software)),
    )
