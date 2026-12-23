"""Un assemblage de bout en bout : analyse, ajustement, rendu, avec reprise.

Chaque étape reprend son travail rangé dans le dossier de travail ; une annulation le garde. Les
événements des trois moteurs passent tels quels à `on_event`, plus `AnalysisFinished` et
`AlignmentFinished` qui portent les résultats. Le rendu terminé, la fiche de traitement et le
projet rejouable sont écrits à côté de l'image maître. Aucune dépendance à Qt : l'écran Stitching
et la ligne de commande s'en servent.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from scanassistant.core.longtask import CancelToken, TaskError, TaskEvent
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.stitching.align import align
from scanassistant.stitching.align_model import AlignmentResult
from scanassistant.stitching.deliverables import Deliverables, write_deliverables
from scanassistant.stitching.model import AnalysisResult
from scanassistant.stitching.params import AlignParams, AnalysisParams, RenderParams
from scanassistant.stitching.pipeline import analyse
from scanassistant.stitching.progress import AlignmentFinished, AnalysisFinished
from scanassistant.stitching.render import render
from scanassistant.stitching.render_model import RenderResult
from scanassistant.stitching.sheet import DeclaredGrid

MASTER_SUFFIX = "_stitched.tif"


@dataclass(frozen=True)
class StitchJob:
    folder: Path
    work: Path
    out: Path
    analysis_params: AnalysisParams = field(default_factory=AnalysisParams)
    align_params: AlignParams = field(default_factory=AlignParams)
    render_params: RenderParams = field(default_factory=RenderParams)
    manual: Mapping[str, tuple[float, float]] = field(default_factory=dict)
    """Centres de vues non reliées, en pixels de l'image maître de `previous`."""
    previous: AlignmentResult | None = None
    declared_grid: DeclaredGrid | None = None
    """Grille déclarée par l'opérateur : rapportée dans la fiche, jamais transmise au moteur."""


@dataclass(frozen=True)
class JobOutcome:
    analysis: AnalysisResult
    alignment: AlignmentResult
    render: RenderResult
    deliverables: Deliverables | None = None
    deliverables_error: str = ""
    """Fiche ou projet non écrits : l'image maître existe, la raison est ici et au journal."""


class OutputInsideViews(ValueError):
    """La sortie est le dossier des vues ou dedans : l'image maître y serait relue comme une vue."""


def default_locations(folder: Path, output: Path | None = None) -> tuple[Path, Path]:
    """`(image maître, dossier de travail)` pour un dossier de vues.

    Sans dossier de sortie choisi : un dossier voisin des vues (`<nom>_stitched`), propre à la
    série, dont `work/` est le dossier de travail. Avec une sortie choisie, que d'autres séries
    peuvent partager : `<sortie>/work/<nom>`, un dossier de travail par série (deux séries ne
    reprennent jamais le travail l'une de l'autre). Si ce dossier de travail contenait le dossier
    des vues ou y était contenu, le travail est voisin des vues (`<nom>_work`). Rien ne va jamais
    dans le dossier des vues : lève `OutputInsideViews` si la sortie choisie est ce dossier ou
    l'un de ses sous-dossiers.
    """
    folder = Path(folder).resolve()
    chosen = Path(output).resolve() if output else None
    if chosen is not None and output_inside_views(folder, chosen):
        raise OutputInsideViews(
            f"the output folder must not be the views folder or inside it: {chosen}"
        )
    output = chosen or folder.parent / f"{folder.name}_stitched"
    work = output / "work" / folder.name if chosen else output / "work"
    if work == folder or folder in work.parents or work in folder.parents:
        work = folder.parent / f"{folder.name}_work"
    return output / f"{folder.name}{MASTER_SUFFIX}", work


def output_inside_views(folder: Path, output: Path) -> bool:
    """Vrai si `output` est le dossier des vues ou dedans : l'image maître serait relue comme
    une vue à l'assemblage suivant."""
    folder, output = Path(folder).resolve(), Path(output).resolve()
    return output == folder or folder in output.parents


def run_job(
    job: StitchJob,
    *,
    on_event: Callable[[TaskEvent], None] | None = None,
    cancel: CancelToken | None = None,
) -> JobOutcome:
    """Lève `Cancelled` si `cancel` est déclenché (le travail fait est gardé) ; toute autre
    exception est déjà journalisée et rapportée par le moteur fautif, puis relevée."""
    if output_inside_views(job.folder, job.out.parent):
        raise OutputInsideViews(
            f"the master image must not be written in the views folder: {job.out}"
        )
    cancel = cancel or CancelToken()
    emit = on_event or (lambda _event: None)
    journal = Journal(job.work / "LOGS")
    journal.log(
        "STITCH",
        "job_start",
        details={"folder": str(job.folder), "out": str(job.out), "manual": sorted(job.manual)},
    )
    analysis = analyse(job.folder, job.work, job.analysis_params, on_event=on_event, cancel=cancel)
    emit(AnalysisFinished(analysis))
    alignment = align(
        analysis,
        job.work,
        job.align_params,
        manual=job.manual or None,
        previous=job.previous,
        on_event=on_event,
        cancel=cancel,
    )
    emit(AlignmentFinished(alignment))
    result = render(
        analysis,
        alignment,
        job.work,
        job.out,
        job.render_params,
        folder=job.folder,
        on_event=on_event,
        cancel=cancel,
    )
    journal.log("STITCH", "job_done", details={"out": str(job.out)})
    delivered: Deliverables | None = None
    problem = ""
    try:
        delivered = write_deliverables(
            analysis,
            alignment,
            result,
            analysis_params=job.analysis_params,
            align_params=job.align_params,
            render_params=job.render_params,
            declared_grid=job.declared_grid,
            journal=journal,
        )
    except Exception as exc:  # noqa: BLE001 - l'image maître est écrite : on le dit, on ne s'arrête pas
        problem = f"{type(exc).__name__}: {exc}"
        get_logger().exception("stitching deliverables failed")
        journal.log(
            "STITCH",
            "deliverables_failed",
            level="error",
            result="error",
            details={"error": problem},
        )
        emit(TaskError("deliverables", "", problem))
    return JobOutcome(analysis, alignment, result, delivered, problem)
