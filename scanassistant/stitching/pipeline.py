"""Analyse d'une série de vues : inventaire, lecture, présélection, appariement, graphe, grille.

Chaque étape range ses résultats dans le dossier de travail (clés : empreinte
des sources et paramètres) : une relance reprend sans recalcul et une
annulation laisse un état réutilisable. Rien n'est écrit dans le dossier des
vues. Chaque étape est journalisée en JSONL, chaque exception rattrapée est
rapportée par un événement d'erreur.
"""

from __future__ import annotations

import itertools
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from scanassistant.core.fs import FileSystem, RealFileSystem
from scanassistant.core.longtask import (
    Cancelled,
    CancelToken,
    ProgressChannel,
    TaskCancelled,
    TaskError,
    TaskEvent,
    parallel_map,
)
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.stitching import features, matching, sources
from scanassistant.stitching.graph import build_graph
from scanassistant.stitching.grid import find_grid
from scanassistant.stitching.model import (
    SCHEMA_VERSION,
    AnalysisResult,
    AnalysisStats,
    GridLayout,
    PairMatch,
    SetAside,
    SetAsideReason,
    ViewSource,
    ViewStats,
)
from scanassistant.stitching.params import AnalysisParams
from scanassistant.stitching.progress import (
    FeaturesFound,
    PairEvaluated,
    PositionsProvisional,
    ViewInspected,
    ViewSetAside,
)
from scanassistant.utils.atomic import atomic_write_text
from scanassistant.utils.memory import GIB, PeakSampler, current_budget, workers_for
from scanassistant.utils.persistence import to_plain
from scanassistant.utils.workcache import AppendOnlyIndex, WorkCache

# Mémoire de pointe estimée d'un travailleur, d'après la série réelle (vue de 24 Mpx).
READ_WORKER_BYTES = int(1.6 * GIB)
MATCH_WORKER_BYTES = int(0.5 * GIB)
PRESELECT_BATCH = 64
RESULT_FILE = "analysis.json"


@dataclass
class _Run:
    folder: Path
    work: Path
    params: AnalysisParams
    cache: WorkCache
    channel: ProgressChannel
    cancel: CancelToken
    journal: Journal
    workers: int


def analyse(
    folder: Path,
    work: Path,
    params: AnalysisParams | None = None,
    *,
    on_event: Callable[[TaskEvent], None] | None = None,
    cancel: CancelToken | None = None,
    fs: FileSystem | None = None,
) -> AnalysisResult:
    """Analyse les vues de `folder` ; `work` reçoit résultats intermédiaires et `analysis.json`.

    Lève `Cancelled` si `cancel` est déclenché (le travail fait est gardé) ; toute autre
    exception est journalisée, rapportée par `TaskError(fatal=True)` puis relevée.
    """
    params = params or AnalysisParams()
    folder, work = Path(folder).resolve(), Path(work).resolve()
    if not folder.is_dir():
        raise NotADirectoryError(str(folder))
    if work == folder or folder in work.parents:
        raise ValueError("the work folder must be outside the views folder")
    work.mkdir(parents=True, exist_ok=True)
    budget = current_budget(
        reserve_bytes=int(params.memory_reserve_gib * GIB),
        target_bytes=_target_bytes(params.memory_target_gib),
    )
    run = _Run(
        folder=folder,
        work=work,
        params=params,
        cache=WorkCache(work),
        channel=ProgressChannel(on_event),
        cancel=cancel or CancelToken(),
        journal=Journal(work / "LOGS"),
        workers=workers_for(READ_WORKER_BYTES, budget=budget, cpu_limit=params.workers),
    )
    run.journal.log(
        "STITCH", "analysis_start", details={"folder": str(folder), "workers": run.workers}
    )
    with PeakSampler() as sampler:
        try:
            result = _analyse(run, fs or RealFileSystem(), budget)
        except Cancelled:
            run.channel.emit(TaskCancelled(run.channel.stage))
            run.journal.log("STITCH", "analysis_cancelled", details={"stage": run.channel.stage})
            raise
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            get_logger().exception("stitching analysis failed in stage %s", run.channel.stage)
            run.journal.log(
                "STITCH",
                "analysis_failed",
                level="error",
                result="error",
                details={"stage": run.channel.stage, "error": message},
            )
            run.channel.emit(TaskError(run.channel.stage, "", message, fatal=True))
            raise
    peak = sampler.peak_bytes
    stats = AnalysisStats(
        seconds_by_stage=result.stats.seconds_by_stage,
        peak_memory_bytes=peak,
        workers=run.workers,
        pairs_candidate=result.stats.pairs_candidate,
        pairs_total=result.stats.pairs_total,
        reused_from_cache=result.stats.reused_from_cache,
    )
    result = AnalysisResult(**{**result.__dict__, "stats": stats})
    atomic_write_text(work / RESULT_FILE, _dump(result))
    run.journal.log(
        "STITCH",
        "analysis_done",
        details={
            "kept": len(result.kept),
            "set_aside": len(result.set_aside),
            "peak_memory_bytes": peak,
        },
    )
    return result


def _target_bytes(gib: float | None) -> int | None:
    return None if gib is None else int(gib * GIB)


def _dump(result: AnalysisResult) -> str:
    import json

    return json.dumps(to_plain(result), indent=1, ensure_ascii=False)


def load_result(work: Path) -> AnalysisResult:
    """Relit `analysis.json` d'un dossier de travail."""
    import json

    from scanassistant.utils.persistence import from_plain

    return from_plain(
        AnalysisResult, json.loads((Path(work) / RESULT_FILE).read_text(encoding="utf-8"))
    )


def _stage(run: _Run, name: str, total: int) -> float:
    run.channel.start_stage(name, total)
    run.journal.log("STITCH", f"stage_{name}_start", details={"total": total})
    return time.monotonic()


def _end_stage(
    run: _Run, name: str, started: float, seconds: dict[str, float], **details: object
) -> None:
    seconds[name] = round(time.monotonic() - started, 3)
    run.channel.finish_stage()
    run.journal.log("STITCH", f"stage_{name}_done", details={"seconds": seconds[name], **details})


def _error(run: _Run, stage: str, item: str, message: str) -> None:
    first_line = message.splitlines()[0] if message else ""
    get_logger().error("stitching %s %s: %s", stage, item, message)
    run.journal.log(
        "STITCH",
        f"{stage}_error",
        level="error",
        image=item,
        result="error",
        details={"error": first_line},
    )
    run.channel.emit(TaskError(stage, item, first_line))


def _analyse(run: _Run, fs: FileSystem, budget) -> AnalysisResult:  # noqa: ANN001
    params, cache, channel = run.params, run.cache, run.channel
    seconds: dict[str, float] = {}
    reused: dict[str, int] = {}
    set_aside: dict[str, SetAside] = {}

    def put_aside(entry: SetAside) -> None:
        set_aside[entry.view_id] = entry
        channel.emit(ViewSetAside(entry))
        run.journal.log(
            "STITCH",
            "view_set_aside",
            image=entry.view_id,
            details={"reason": entry.reason.value, "detail": entry.detail},
        )

    # --- 1. inventaire
    files = sources.list_view_files(run.folder, fs=fs, recursive=params.recursive)
    ids = sources.assign_ids(run.folder, files)
    started = _stage(run, "inventory", len(files))
    views: dict[str, ViewSource] = {}

    def inspected(task: sources.InspectTask, value: tuple[ViewSource, bool]) -> None:
        view, was_cached = value
        views[view.view_id] = view
        reused["inventory"] = reused.get("inventory", 0) + int(was_cached)
        channel.advance()
        channel.emit(ViewInspected(view, sources.load_thumbnail(cache, view), was_cached))

    def inspect_failed(task: sources.InspectTask, message: str) -> None:
        channel.advance()
        _error(run, "inventory", task.view_id, message)
        put_aside(SetAside(task.view_id, SetAsideReason.UNREADABLE, message.splitlines()[0]))

    tasks = [sources.InspectTask(str(run.folder), str(f), ids[f], str(run.work)) for f in files]
    parallel_map(
        sources.inspect_view,
        tasks,
        workers=min(run.workers, 4),
        on_result=inspected,
        on_error=inspect_failed,
        cancel=run.cancel,
        idle=channel.beat,
    )
    _end_stage(run, "inventory", started, seconds, views=len(views))
    ordered_views = sorted(views.values(), key=lambda v: v.view_id)
    wb = sources.fixed_white_balance(ordered_views)

    # --- 2. lecture : développement, points, vignettes de présélection
    started = _stage(run, "read", len(ordered_views))
    keys = {v.view_id: features.view_key(v.fingerprint, params, wb) for v in ordered_views}
    stats: dict[str, ViewStats] = {}
    todo: list[features.ReadTask] = []
    for v in ordered_views:
        done = features.cached_read(cache, keys[v.view_id], v.view_id)
        if done is not None and (not params.refine or cache.has("gray", keys[v.view_id], "npy")):
            stats[v.view_id] = done
            reused["read"] = reused.get("read", 0) + 1
            channel.advance()
            channel.emit(FeaturesFound(v.view_id, done.n_points, cached=True))
        else:
            todo.append(
                features.ReadTask(
                    str(run.folder / v.path), v.view_id, keys[v.view_id], str(run.work), wb, params
                )
            )

    def read_done(task: features.ReadTask, result: features.ReadResult) -> None:
        stats[task.view_id] = result.stats
        channel.advance()
        channel.emit(FeaturesFound(task.view_id, result.stats.n_points))

    def read_failed(task: features.ReadTask, message: str) -> None:
        channel.advance()
        _error(run, "read", task.view_id, message)
        put_aside(SetAside(task.view_id, SetAsideReason.UNREADABLE, message.splitlines()[0]))

    parallel_map(
        features.read_view,
        todo,
        workers=min(run.workers, max(len(todo), 1)),
        on_result=read_done,
        on_error=read_failed,
        cancel=run.cancel,
        idle=channel.beat,
    )
    _end_stage(run, "read", started, seconds, read=len(stats))

    usable: list[str] = []
    for v in ordered_views:
        s = stats.get(v.view_id)
        if s is None:
            continue
        clipped = max(s.saturated_share, s.sensor_clipped_share or 0.0)
        if clipped >= params.saturated_share:
            put_aside(
                SetAside(
                    v.view_id, SetAsideReason.SATURATED, f"{clipped:.0%} of the view is clipped"
                )
            )
        elif s.n_points < params.min_features:
            put_aside(SetAside(v.view_id, SetAsideReason.FEATURELESS, f"{s.n_points} points found"))
        else:
            usable.append(v.view_id)

    # --- 3. présélection sur vignettes
    all_pairs = list(itertools.combinations(usable, 2))
    started = _stage(run, "preselect", len(all_pairs))
    index = AppendOnlyIndex(run.work / "preselect.jsonl")
    todo_pairs: list[tuple[str, str, str]] = []
    scores: dict[tuple[str, str], int] = {}
    for a, b in all_pairs:
        pkey = matching.preselect_key(keys[a], keys[b], params)
        if pkey in index:
            scores[(a, b)] = int(index.get(pkey))
            reused["preselect"] = reused.get("preselect", 0) + 1
            channel.advance()
        else:
            todo_pairs.append((pkey, keys[a], keys[b]))
    names = {
        pkey: pair
        for pkey, pair in (
            (matching.preselect_key(keys[a], keys[b], params), (a, b)) for a, b in all_pairs
        )
    }
    batches = [
        matching.PreselectBatch(str(run.work), tuple(todo_pairs[i : i + PRESELECT_BATCH]), params)
        for i in range(0, len(todo_pairs), PRESELECT_BATCH)
    ]

    def pre_done(batch: matching.PreselectBatch, out: list[tuple[str, int]]) -> None:
        for pkey, inliers in out:
            index.put(pkey, inliers)
            scores[names[pkey]] = inliers
        channel.advance(len(out))

    def pre_failed(batch: matching.PreselectBatch, message: str) -> None:
        channel.advance(len(batch.pairs))
        _error(run, "preselect", f"{len(batch.pairs)} pairs", message)

    parallel_map(
        matching.preselect_batch,
        batches,
        workers=run.workers,
        on_result=pre_done,
        on_error=pre_failed,
        cancel=run.cancel,
        idle=channel.beat,
    )
    candidates = [p for p in all_pairs if scores.get(p, 0) >= params.preselect_min_inliers]
    _end_stage(run, "preselect", started, seconds, candidates=len(candidates))

    # --- 4. appariement des paires candidates
    started = _stage(run, "match", len(candidates))
    pairs: dict[tuple[str, str], PairMatch] = {}
    match_tasks: list[matching.PairTask] = []
    for a, b in candidates:
        pkey = matching.pair_key(keys[a], keys[b], params)
        found = matching.load_pair(cache, pkey)
        if found is not None:
            pairs[(a, b)] = found
            reused["match"] = reused.get("match", 0) + 1
            channel.advance()
            channel.emit(PairEvaluated(found, cached=True))
        else:
            match_tasks.append(
                matching.PairTask(
                    a, b, keys[a], keys[b], views[a].width, views[a].height, str(run.work), params
                )
            )

    def match_done(task: matching.PairTask, pair: PairMatch) -> None:
        pairs[(task.view_a, task.view_b)] = pair
        channel.advance()
        channel.emit(PairEvaluated(pair))

    def match_failed(task: matching.PairTask, message: str) -> None:
        channel.advance()
        _error(run, "match", f"{task.view_a}-{task.view_b}", message)

    match_workers = workers_for(MATCH_WORKER_BYTES, budget=budget, cpu_limit=params.workers)
    parallel_map(
        matching.match_pair,
        match_tasks,
        workers=min(match_workers, max(len(match_tasks), 1)),
        on_result=match_done,
        on_error=match_failed,
        cancel=run.cancel,
        idle=channel.beat,
    )
    pair_list = sorted(pairs.values(), key=lambda p: (p.view_a, p.view_b))
    _end_stage(run, "match", started, seconds, linked=sum(p.linked for p in pair_list))

    # --- 5. graphe, doublons, îles, positions provisoires
    started = _stage(run, "graph", len(usable))
    sizes = {v.view_id: (v.width, v.height) for v in ordered_views}
    built = build_graph(usable, stats, sizes, pair_list, params)
    for entry in built.set_aside:
        put_aside(entry)
    channel.emit(PositionsProvisional(built.positions, len(built.graph.islands)))
    for isl in built.graph.islands:
        run.journal.log(
            "STITCH",
            "island",
            details={"views": list(isl.views), "best_outside": isl.best_outside_inliers},
        )
    _end_stage(run, "graph", started, seconds, components=len(built.graph.components))

    # --- 6. grille de la composante principale
    started = _stage(run, "grid", 1)
    grid: GridLayout | None = None
    if built.graph.components:
        main = list(built.graph.components[0])
        weights = {(p.view_a, p.view_b): float(p.inliers) ** 0.5 for p in pair_list if p.linked}
        by_id = views
        grid = find_grid(main, built.shifts, weights, lambda v: sources.capture_order_key(by_id[v]))
    channel.advance()
    _end_stage(run, "grid", started, seconds)

    gaps = sources.settings_gaps(ordered_views)
    return AnalysisResult(
        schema_version=SCHEMA_VERSION,
        folder=str(run.folder),
        white_balance=wb,
        views=tuple(ordered_views),
        view_stats=tuple(stats[v.view_id] for v in ordered_views if v.view_id in stats),
        kept=tuple(built.graph.views),
        set_aside=tuple(sorted(set_aside.values(), key=lambda s: s.view_id)),
        pairs=tuple(pair_list),
        graph=built.graph,
        positions=built.positions,
        grid=grid,
        settings_gaps=gaps,
        stats=AnalysisStats(
            seconds_by_stage=seconds,
            pairs_candidate=len(candidates),
            pairs_total=len(all_pairs),
            reused_from_cache=reused,
        ),
        view_keys=dict(keys),
    )
