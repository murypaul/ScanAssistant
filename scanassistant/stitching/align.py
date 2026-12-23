"""Ajustement global d'une série analysée : positions, modèle, distorsion, résidus, verdict.

Entrée : l'`AnalysisResult` du lot d'analyse (vues retenues, paires contrôlées, graphe,
positions provisoires) et son dossier de travail (correspondances rangées par l'analyse).
Sortie : `AlignmentResult`, écrit de façon atomique dans `alignment.json`.

Étapes : `load` (correspondances), `fit` (translation, similitude, affine, homographie
régularisée ; choix du plus simple qui explique les données), `islands` (placement, puis
ajustement final), `report`. Un résultat déjà calculé pour la même analyse, les mêmes
paramètres et les mêmes placements manuels est relu sans calcul ; un arrêt en cours de
`fit` reprend au dernier modèle terminé. Rien n'est écrit dans le dossier des vues.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from scanassistant.core.longtask import (
    Cancelled,
    CancelToken,
    ProgressChannel,
    TaskCancelled,
    TaskError,
    TaskEvent,
)
from scanassistant.imaging import radial
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.stitching import geometry, matching, sources
from scanassistant.stitching.adjust import (
    AdjustProblem,
    FitOutcome,
    PairData,
    ViewGeom,
    prune_incoherent,
    thin_points,
)
from scanassistant.stitching.align_model import (
    ALIGN_SCHEMA_VERSION,
    AlignmentResult,
    AlignStats,
    AlignVerdict,
    Disagreement,
    DisagreementCell,
    Distortion,
    Extent,
    ModelFit,
    PairResidual,
    ScaleInfo,
    Seam,
    Unplaced,
    UnplacedReason,
    ViewResidual,
    ViewTransform,
)
from scanassistant.stitching.geometry import ModelKind
from scanassistant.stitching.model import AnalysisResult, ProvisionalPosition
from scanassistant.stitching.params import AlignParams
from scanassistant.stitching.placement import Frames, IslandJob, place_island, predict_offset
from scanassistant.stitching.progress import (
    AdjustIteration,
    IslandPlaced,
    PositionsProvisional,
)
from scanassistant.utils.atomic import atomic_write_text
from scanassistant.utils.memory import PeakSampler
from scanassistant.utils.persistence import from_plain, to_plain
from scanassistant.utils.workcache import WorkCache, content_key

ALIGN_FILE = "alignment.json"
SINGLE_VIEW_MODELS = {"similarity": ModelKind.SIMILARITY, "affine": ModelKind.AFFINE}


@dataclass
class _Run:
    work: Path
    params: AlignParams
    cache: WorkCache
    channel: ProgressChannel
    cancel: CancelToken
    journal: Journal
    input_key: str
    last_positions: float = 0.0

    def tick(self) -> None:
        self.cancel.raise_if_cancelled()
        self.channel.beat()

    def stage(self, name: str, total: int) -> float:
        self.channel.start_stage(name, total)
        self.journal.log("STITCH", f"align_{name}_start", details={"total": total})
        return time.monotonic()

    def end(self, name: str, started: float, seconds: dict[str, float], **details: object) -> None:
        seconds[name] = round(time.monotonic() - started, 3)
        self.channel.finish_stage()
        self.journal.log(
            "STITCH", f"align_{name}_done", details={"seconds": seconds[name], **details}
        )

    def error(self, stage: str, item: str, message: str) -> None:
        first = message.splitlines()[0] if message else ""
        get_logger().error("stitching align %s %s: %s", stage, item, message)
        self.journal.log(
            "STITCH",
            f"align_{stage}_error",
            level="error",
            image=item,
            result="error",
            details={"error": first},
        )
        self.channel.emit(TaskError(f"align_{stage}", item, first))


# --- Point d'entrée ----------------------------------------------------------------------


def align(
    analysis: AnalysisResult,
    work: Path,
    params: AlignParams | None = None,
    *,
    manual: Mapping[str, tuple[float, float]] | None = None,
    previous: AlignmentResult | None = None,
    on_event: Callable[[TaskEvent], None] | None = None,
    cancel: CancelToken | None = None,
) -> AlignmentResult:
    """Ajuste les vues de `analysis` ; `work` est le dossier de travail de l'analyse.

    `manual` : position du centre de vues non reliées (îles, vues sans voisin), en pixels de
    l'image maître de `previous` (obligatoire avec `manual`) ; une position approximative
    suffit, la corrélation l'affine. Lève `Cancelled` si `cancel` est déclenché (le travail
    fait reste réutilisable) ; toute autre exception est journalisée, rapportée par
    `TaskError(fatal=True)` puis relevée.
    """
    params = params or AlignParams()
    work = Path(work).resolve()
    manual_fit: dict[str, tuple[float, float]] = (
        dict(previous.manual_placements) if previous else {}
    )
    if manual:
        if previous is None:
            raise ValueError("manual positions need the previous alignment (their frame)")
        ox, oy = previous.frame_origin
        manual_fit.update({v: (float(x) + ox, float(y) + oy) for v, (x, y) in manual.items()})
    key = _input_key(analysis, params, manual_fit)
    existing = _load_if_current(work, key)
    if existing is not None:
        return existing
    run = _Run(
        work=work,
        params=params,
        cache=WorkCache(work),
        channel=ProgressChannel(on_event),
        cancel=cancel or CancelToken(),
        journal=Journal(work / "LOGS"),
        input_key=key,
    )
    run.journal.log("STITCH", "align_start", details={"views": len(analysis.kept), "key": key})
    with PeakSampler() as sampler:
        try:
            result = _align(run, analysis, manual_fit)
        except Cancelled:
            run.channel.emit(TaskCancelled(run.channel.stage))
            run.journal.log("STITCH", "align_cancelled", details={"stage": run.channel.stage})
            raise
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            get_logger().exception("stitching alignment failed in stage %s", run.channel.stage)
            run.journal.log(
                "STITCH",
                "align_failed",
                level="error",
                result="error",
                details={"stage": run.channel.stage, "error": message},
            )
            run.channel.emit(TaskError(run.channel.stage, "", message, fatal=True))
            raise
    stats = AlignStats(**{**result.stats.__dict__, "peak_memory_bytes": sampler.peak_bytes})
    result = AlignmentResult(**{**result.__dict__, "stats": stats})
    atomic_write_text(work / ALIGN_FILE, json.dumps(to_plain(result), indent=1, ensure_ascii=False))
    run.journal.log(
        "STITCH",
        "align_done",
        details={
            "verdict": result.verdict.value,
            "model": result.model,
            "rms_px": result.rms_px,
            "views": len(result.views),
            "unplaced": len(result.unplaced),
            "seams": len(result.seams),
            "peak_memory_bytes": sampler.peak_bytes,
        },
    )
    return result


def load_alignment(work: Path) -> AlignmentResult:
    """Relit `alignment.json` d'un dossier de travail."""
    text = (Path(work) / ALIGN_FILE).read_text(encoding="utf-8")
    return from_plain(AlignmentResult, json.loads(text))


def _input_key(
    analysis: AnalysisResult, params: AlignParams, manual: Mapping[str, tuple[float, float]]
) -> str:
    signature = content_key(
        [v.fingerprint for v in analysis.views],
        [(p.view_a, p.view_b, p.points_key, p.verdict.value) for p in analysis.pairs],
        [(p.view_id, p.component, round(p.x, 3), round(p.y, 3)) for p in analysis.positions],
    )
    return content_key(signature, params.full_digest(), sorted(manual.items()))


def _load_if_current(work: Path, key: str) -> AlignmentResult | None:
    try:
        result = load_alignment(work)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if result.input_key != key or result.schema_version != ALIGN_SCHEMA_VERSION:
        return None
    stats = AlignStats(**{**result.stats.__dict__, "reused": True})
    return AlignmentResult(**{**result.__dict__, "stats": stats})


# --- Corps -------------------------------------------------------------------------------


def _load_pairs(
    run: _Run,
    analysis: AnalysisResult,
    index: dict[str, int],
    geoms: list[ViewGeom],
    source: str = "analysis",
) -> list[PairData]:
    """Correspondances des paires liées dont les deux vues sont dans `index`."""
    out = []
    for pair in analysis.pairs:
        if not pair.linked or pair.view_a not in index or pair.view_b not in index:
            continue
        loaded = matching.load_correspondences(run.cache, pair)
        if loaded is None:
            run.error(
                "load", f"{pair.view_a}-{pair.view_b}", "correspondences missing in the work folder"
            )
            continue
        pi, pj = loaded
        a, b = index[pair.view_a], index[pair.view_b]
        ca, cb = np.array(geoms[a].center), np.array(geoms[b].center)
        out.append(PairData(a, b, pi.astype(np.float64) - ca, pj.astype(np.float64) - cb, source))
    return out


def _stats_of(problem: AdjustProblem, outcome: FitOutcome) -> tuple[float, float, float]:
    scales, aniso = [], []
    for p in outcome.params:
        lp = geometry.linear_part(geometry.matrix(problem.kind, p))
        scales.append(lp.scale)
        aniso.append(lp.anisotropy)
    return min(scales), max(scales), max(aniso)


def _extent_mpx(problem: AdjustProblem, outcome: FitOutcome) -> float | None:
    """Emprise informative d'un modèle ajusté ; `None` si une vue passe l'horizon."""
    pts = []
    try:
        for g, p in zip(problem.views, outcome.params, strict=True):
            pts.append(
                geometry.footprint(geometry.matrix(problem.kind, p), g.width, g.height, outcome.b)
            )
    except ValueError:
        # Modèle dégénéré : il ne sera pas retenu, son emprise n'a pas de sens.
        return None
    allp = np.concatenate(pts)
    span = allp.max(axis=0) - allp.min(axis=0)
    return float(span[0] * span[1] / 1e6)


def _positions_event(
    ids: list[str], problem: AdjustProblem, x: np.ndarray, n_islands: int
) -> PositionsProvisional:
    params, _ = problem.unpack(x)
    t = problem.translations(params)
    return PositionsProvisional(
        tuple(ProvisionalPosition(v, 0, float(t[k, 0]), float(t[k, 1])) for k, v in enumerate(ids)),
        n_islands,
    )


def _checkpoint_key(run: _Run, kind: ModelKind) -> str:
    return content_key(run.input_key, "fit", kind.value)


def _save_checkpoint(run: _Run, kind: ModelKind, outcome: FitOutcome, rejected: list[int]) -> None:
    meta = {
        "b": outcome.b,
        "cost": outcome.cost,
        "rms": outcome.rms_px,
        "median": outcome.median_px,
        "iterations": outcome.iterations,
        "converged": outcome.converged,
        "reason": outcome.reason,
        "solver": outcome.solver,
        "rejected": rejected,
    }
    run.cache.write_npz("align", _checkpoint_key(run, kind), meta, params=outcome.params)


def _load_checkpoint(run: _Run, kind: ModelKind) -> tuple[FitOutcome, list[int]] | None:
    loaded = run.cache.read_npz("align", _checkpoint_key(run, kind))
    if loaded is None:
        return None
    meta, arrays = loaded
    outcome = FitOutcome(
        arrays["params"],
        meta["b"],
        meta["cost"],
        meta["rms"],
        meta["median"],
        meta["iterations"],
        meta["converged"],
        meta["reason"],
        meta["solver"],
    )
    return outcome, list(meta["rejected"])


def _choose_model(fits: list[ModelFit], params: AlignParams) -> int:
    """Indice du modèle retenu : le plus simple dont le suivant n'est ni mieux conditionné
    ni assez meilleur (gain relatif de RMS d'au moins `model_gain_min`)."""
    chosen = 0
    for k in range(1, len(fits)):
        gain = fits[k].gain_vs_previous
        if fits[k].well_conditioned and gain is not None and gain >= params.model_gain_min:
            chosen = k
        else:
            break
    return chosen


def _fit_models(
    run: _Run,
    problem: AdjustProblem,
    ids: list[str],
    translations: np.ndarray,
    seconds: dict[str, float],
) -> tuple[ModelKind, dict[ModelKind, FitOutcome], list[ModelFit], int]:
    params = run.params
    wanted = [ModelKind.SIMILARITY]
    if params.model in ("auto", "affine", "homography"):
        wanted.append(ModelKind.AFFINE)
    if params.model in ("auto", "homography"):
        wanted.append(ModelKind.HOMOGRAPHY)
    started = run.stage("fit", len(wanted) + 1)
    iterations = 0

    def on_iteration(it: int, x: np.ndarray, cost: float) -> None:
        run.tick()
        now = time.monotonic()
        run.channel.emit(AdjustIteration(problem.kind.value, it, cost))
        if now - run.last_positions >= params.progress_interval_s:
            run.last_positions = now
            run.channel.emit(_positions_event(ids, problem, x, 0))

    outcomes: dict[ModelKind, FitOutcome] = {}

    def reject(pair: PairData, median: float) -> None:
        run.journal.log(
            "STITCH",
            "align_pair_rejected",
            details={
                "a": ids[pair.a],
                "b": ids[pair.b],
                "median_px": round(median, 2),
                "points": pair.n_points,
            },
        )

    # translation seule, sans distorsion : départ solide pour la similitude
    problem.set_model(ModelKind.TRANSLATION, estimate_b=False)
    problem.fix_distortion(0.0)
    sim_ckpt = _load_checkpoint(run, ModelKind.SIMILARITY)
    if sim_ckpt is not None:
        for k in sim_ckpt[1]:
            problem.pairs[k].active = False
            problem.pairs[k].rejected_reason = "incoherent"
        problem.set_model(ModelKind.SIMILARITY, estimate_b=params.estimate_distortion)
        outcomes[ModelKind.SIMILARITY] = sim_ckpt[0]
        run.journal.log("STITCH", "align_resumed", details={"model": "similarity"})
        run.channel.advance()
    else:
        p0 = problem.identity_params(translations)
        out = problem.fit(p0, 0.0, max_iterations=25, on_iteration=on_iteration)
        iterations += out.iterations
        run.channel.advance()
        sim_start = problem.convert(out.params, ModelKind.SIMILARITY)
        problem.set_model(ModelKind.SIMILARITY, estimate_b=params.estimate_distortion)
        out = problem.fit(sim_start, 0.0, on_iteration=on_iteration)
        out = prune_incoherent(
            problem, out, params.prune_px, on_pruned=reject, on_iteration=on_iteration
        )
        iterations += out.iterations
        outcomes[ModelKind.SIMILARITY] = out
        _save_checkpoint(
            run, ModelKind.SIMILARITY, out, [k for k, p in enumerate(problem.pairs) if not p.active]
        )
        run.channel.advance()
    for kind in wanted[1:]:
        run.tick()
        prev_kind = wanted[wanted.index(kind) - 1]
        previous = outcomes[prev_kind]
        ckpt = _load_checkpoint(run, kind)
        if ckpt is not None:
            outcomes[kind] = ckpt[0]
            run.journal.log("STITCH", "align_resumed", details={"model": kind.value})
        else:
            problem.set_model(prev_kind)
            start = problem.convert(previous.params, kind)
            problem.set_model(kind)
            out = problem.fit(start, previous.b, on_iteration=on_iteration)
            iterations += out.iterations
            outcomes[kind] = out
            _save_checkpoint(run, kind, out, [])
        run.channel.advance()

    fits: list[ModelFit] = []
    before: float | None = None
    for kind in wanted:
        problem.set_model(kind)
        out = outcomes[kind]
        smin, smax, amax = _stats_of(problem, out)
        lo, hi = params.scale_plausible
        ok = lo <= smin and smax <= hi and amax <= params.anisotropy_max
        gain = None if before is None else (before - out.rms_px) / max(before, 1e-9)
        fits.append(
            ModelFit(
                kind.value,
                problem.m,
                out.rms_px,
                out.median_px,
                smin,
                smax,
                amax,
                ok,
                gain,
                extent_mpx=_extent_mpx(problem, out),
                iterations=out.iterations,
                converged=out.converged,
            )
        )
        before = out.rms_px
    if params.model in SINGLE_VIEW_MODELS:
        chosen = wanted.index(SINGLE_VIEW_MODELS[params.model])
    elif params.model == "homography":
        chosen = len(wanted) - 1
    else:
        chosen = _choose_model(fits, params)
    fits[chosen] = ModelFit(**{**fits[chosen].__dict__, "chosen": True})
    run.journal.log(
        "STITCH",
        "align_model_choice",
        details={
            "fits": [{k: v for k, v in f.__dict__.items()} for f in fits],
            "chosen": fits[chosen].model,
        },
    )
    run.end("fit", started, seconds, model=fits[chosen].model)
    return wanted[chosen], outcomes, fits, iterations


def _island_jobs(
    analysis: AnalysisResult,
    manual: Mapping[str, tuple[float, float]],
    place_auto: bool,
) -> list[IslandJob]:
    pos = {p.view_id: np.array([p.x, p.y]) for p in analysis.positions}
    jobs: list[IslandJob] = []
    covered: set[str] = set()
    for island in analysis.graph.islands:
        views = tuple(sorted(island.views))
        if place_auto or any(v in manual for v in views):
            jobs.append(IslandJob(views, {v: pos[v] for v in views}))
        covered.update(views)
    singles = [
        s.view_id for s in analysis.set_aside if s.view_id in manual and s.view_id not in covered
    ]
    for v in singles:
        jobs.append(IslandJob((v,), {v: np.zeros(2)}))
    for job in jobs:
        given = [np.array(manual[v]) - job.island_pos[v] for v in job.views if v in manual]
        if given:
            job.source = "manual"
            job.offset = np.mean(given, axis=0)
    return jobs


def _align(
    run: _Run, analysis: AnalysisResult, manual: Mapping[str, tuple[float, float]]
) -> AlignmentResult:
    params = run.params
    seconds: dict[str, float] = {}
    errors: list[str] = []
    views_by_id = {v.view_id: v for v in analysis.views}
    main_ids = sorted(analysis.graph.components[0]) if analysis.graph.components else []

    # --- 1. correspondances
    started = run.stage("load", 1)
    if len(main_ids) < 2:
        run.channel.advance()
        run.end("load", started, seconds)
        return _degenerate(run, analysis, main_ids, seconds, "fewer than two linked views")
    geoms = [ViewGeom(v, views_by_id[v].width, views_by_id[v].height) for v in main_ids]
    index = {v: k for k, v in enumerate(main_ids)}
    pairs = _load_pairs(run, analysis, index, geoms)
    thinned = thin_points(pairs, params.max_points)
    run.channel.advance()
    run.end(
        "load",
        started,
        seconds,
        pairs=len(pairs),
        points=sum(p.n_points for p in pairs),
        thinned=thinned,
    )
    if not pairs:
        return _degenerate(run, analysis, main_ids, seconds, "no usable correspondences")

    positions = {p.view_id: np.array([p.x, p.y]) for p in analysis.positions if p.component == 0}
    translations = np.array([positions[v] for v in main_ids])
    centroid = translations.mean(axis=0)
    reference = int(np.argmin(np.linalg.norm(translations - centroid, axis=1)))
    problem = AdjustProblem(geoms, pairs, reference, translations[reference], params, tick=run.tick)

    # --- 2. modèles
    kind, outcomes, fits, iterations = _fit_models(run, problem, main_ids, translations, seconds)
    problem.set_model(kind)
    outcome = outcomes[kind]
    problem.fix_distortion(outcome.b)
    solver = outcome.solver

    # --- 3. îles
    started = run.stage("islands", 1)
    jobs = _island_jobs(analysis, manual, params.place_islands)
    unplaced: list[Unplaced] = []
    placement_of = {v: "linked" for v in main_ids}
    final_views, final_pairs, final_params = list(geoms), list(pairs), [p for p in outcome.params]
    if jobs:
        cache = run.cache
        keys = analysis.view_keys

        def gray(view_id: str) -> np.ndarray | None:
            key = keys.get(view_id)
            return cache.read_npy("gray", key, mmap=True) if key else None

        frames = Frames(
            kind,
            outcome.b,
            {v.view_id: v for v in geoms}
            | {
                v: ViewGeom(v, views_by_id[v].width, views_by_id[v].height)
                for job in jobs
                for v in job.views
            },
            {v: outcome.params[k] for k, v in enumerate(main_ids)},
        )
        main_pos = {v: positions[v] for v in main_ids}
        order = {v: sources.capture_order_key(views_by_id[v]) for v in views_by_id}
        fixed = list(main_ids)
        for job in jobs:
            run.tick()
            if job.offset is None:
                job.offset = predict_offset(job, main_pos, lambda v: order[v])
            if job.offset is None:
                job.unplaced = Unplaced(
                    job.views[0],
                    UnplacedReason.NO_HINT,
                    job.views,
                    "no capture order to estimate a position",
                )
            else:
                try:
                    place_island(job, frames, fixed, gray, params, tick=run.tick)
                except Cancelled:
                    raise
                except Exception as exc:  # noqa: BLE001 - une île en échec reste signalée
                    message = f"{type(exc).__name__}: {exc}"
                    run.error("islands", ",".join(job.views), message)
                    job.unplaced = Unplaced(
                        job.views[0], UnplacedReason.NO_CORRELATION, job.views, message
                    )
            ok = job.unplaced is None
            run.channel.emit(IslandPlaced(job.views, ok, "" if ok else job.unplaced.reason.value))  # type: ignore[union-attr]
            run.journal.log(
                "STITCH",
                "align_island",
                details={
                    "views": list(job.views),
                    "placed": ok,
                    "source": job.source,
                    "reason": None if ok else job.unplaced.reason.value,  # type: ignore[union-attr]
                    "offset": None
                    if job.offset is None
                    else [round(float(x), 1) for x in job.offset],
                    "pairs": len(job.new_pairs),
                },
            )
            if not ok:
                unplaced.extend(
                    Unplaced(v, job.unplaced.reason, job.views, job.unplaced.detail)  # type: ignore[union-attr]
                    for v in job.views
                )
                continue
            fixed.extend(job.views)
            for v in job.views:
                placement_of[v] = "manual" if job.source == "manual" else "island"
            for v in job.views:
                final_views.append(frames.geoms[v])
                final_params.append(frames.params[v])
            index = {g.view_id: k for k, g in enumerate(final_views)}
            final_pairs.extend(
                _load_pairs(run, analysis, {v: index[v] for v in job.views}, final_views)
            )
            for u, w, pu, pw in job.new_pairs:
                a, b = index[u], index[w]
                final_pairs.append(
                    PairData(
                        a,
                        b,
                        pu - np.array(final_views[a].center),
                        pw - np.array(final_views[b].center),
                        "island",
                    )
                )
    listed = {u.view_id for u in unplaced} | set(placement_of)
    for island in analysis.graph.islands:
        unplaced.extend(
            Unplaced(v, UnplacedReason.NOT_REQUESTED, tuple(sorted(island.views)))
            for v in sorted(island.views)
            if v not in listed
        )
    run.channel.advance()
    run.end("islands", started, seconds, jobs=len(jobs), unplaced=len(unplaced))

    # --- 4. ajustement final
    started = run.stage("final", 1)
    ids = [g.view_id for g in final_views]
    final = AdjustProblem(
        final_views, final_pairs, reference, translations[reference], params, tick=run.tick
    )
    final.set_model(kind, estimate_b=params.estimate_distortion)
    final.fix_distortion(outcome.b)
    final_thinned = thin_points([p for p in final_pairs if p.source == "island"], params.max_points)

    def on_iteration(it: int, x: np.ndarray, cost: float) -> None:
        run.tick()
        run.channel.emit(AdjustIteration(kind.value, it, cost))
        now = time.monotonic()
        if now - run.last_positions >= params.progress_interval_s:
            run.last_positions = now
            run.channel.emit(_positions_event(ids, final, x, 0))

    start = np.array(final_params)
    final_out = final.fit(start, outcome.b, on_iteration=on_iteration)

    def reject(pair: PairData, median: float) -> None:
        run.journal.log(
            "STITCH",
            "align_pair_rejected",
            details={
                "a": ids[pair.a],
                "b": ids[pair.b],
                "median_px": round(median, 2),
                "points": pair.n_points,
            },
        )

    final_out = prune_incoherent(
        final, final_out, params.prune_px_final, on_pruned=reject, on_iteration=on_iteration
    )
    iterations += final_out.iterations
    solver = final_out.solver or solver
    run.channel.emit(
        _positions_event(ids, final, final.pack(final_out.params, final_out.b), len(jobs))
    )
    run.channel.advance()
    run.end("final", started, seconds, rms_px=round(final_out.rms_px, 3), views=len(ids))

    # --- 5. rapport
    started = run.stage("report", 1)
    result = _report(
        run,
        analysis,
        final,
        final_out,
        ids,
        reference,
        placement_of,
        fits,
        kind,
        unplaced,
        errors,
        manual,
        seconds,
        iterations,
        solver,
        sum(p.n_points for p in final_pairs),
        thinned + final_thinned,
    )
    run.channel.advance()
    run.end("report", started, seconds, verdict=result.verdict.value)
    stats = AlignStats(**{**result.stats.__dict__, "seconds_by_stage": dict(seconds)})
    return AlignmentResult(**{**result.__dict__, "stats": stats})


def _degenerate(
    run: _Run, analysis: AnalysisResult, main_ids: list[str], seconds: dict[str, float], reason: str
) -> AlignmentResult:
    """Rien à ajuster : résultat « mauvais » explicite, jamais une exception."""
    views_by_id = {v.view_id: v for v in analysis.views}
    transforms = tuple(
        ViewTransform(
            v,
            (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
            (0.0, 0.0),
            1.0,
            0.0,
            0.0,
            views_by_id[v].width,
            views_by_id[v].height,
        )
        for v in main_ids
    )
    return AlignmentResult(
        schema_version=ALIGN_SCHEMA_VERSION,
        input_key=run.input_key,
        folder=analysis.folder,
        model="none",
        reference_view=main_ids[0] if main_ids else "",
        frame_origin=(0.0, 0.0),
        distortion=Distortion(0.0, False),
        views=transforms,
        unplaced=(),
        model_fits=(),
        extent=None,
        rms_px=0.0,
        median_px=0.0,
        max_px=0.0,
        pairs=(),
        view_residuals=(),
        seams=(),
        verdict=AlignVerdict.BAD,
        verdict_reasons=(reason,),
        scale=ScaleInfo(run.params.px_per_mm, "declared" if run.params.px_per_mm else "none"),
        stats=AlignStats(seconds_by_stage=dict(seconds)),
        errors=(reason,),
    )


def _report(
    run: _Run,
    analysis: AnalysisResult,
    problem: AdjustProblem,
    outcome: FitOutcome,
    ids: list[str],
    reference: int,
    placement_of: dict[str, str],
    fits: list[ModelFit],
    kind: ModelKind,
    unplaced: list[Unplaced],
    errors: list[str],
    manual: Mapping[str, tuple[float, float]],
    seconds: dict[str, float],
    iterations: int,
    solver: str,
    n_points: int,
    thinned: int,
) -> AlignmentResult:
    params = run.params
    b = outcome.b
    polys = [
        geometry.footprint(geometry.matrix(kind, p), g.width, g.height, b)
        for g, p in zip(problem.views, outcome.params, strict=True)
    ]
    box, covered, rect, cell = geometry.coverage(polys, cell_px=params.coverage_cell_px)
    origin = np.array(box[:2])
    shift = np.eye(3)
    shift[:2, 2] = -origin
    width, height = int(np.ceil(box[2] - box[0])), int(np.ceil(box[3] - box[1]))
    px_mm = params.px_per_mm
    extent = Extent(
        width,
        height,
        width * height / 1e6,
        covered,
        None if rect is None else (rect.x - origin[0], rect.y - origin[1], rect.width, rect.height),
        None if rect is None else rect.width * rect.height / 1e6,
        cell,
    )

    transforms = []
    for g, p in zip(problem.views, outcome.params, strict=True):
        h = shift @ geometry.matrix(kind, p)
        lp = geometry.linear_part(geometry.matrix(kind, p))
        centre = geometry.apply(h, np.zeros((1, 2)))[0]
        transforms.append(
            ViewTransform(
                g.view_id,
                tuple(float(x) for x in h.ravel()),
                (float(centre[0]), float(centre[1])),
                lp.scale,
                lp.rotation_deg,
                lp.anisotropy,
                g.width,
                g.height,
                placement_of.get(g.view_id, "linked"),
            )
        )

    pair_rows: list[PairResidual] = []
    seams: list[Seam] = []
    per_view: dict[int, list[float]] = {}  # somme des carrés, nb de points, maximum
    all_norms: list[np.ndarray] = []
    cells: dict[tuple[int, int], list[float]] = {}  # n, maximum, écartés, au-delà du seuil
    for pair in problem.pairs:
        r, qa = problem.residuals(outcome.params, b, pair)
        norms = np.linalg.norm(r, axis=1)
        rms = float(np.sqrt(np.mean(norms**2)))
        med = float(np.median(norms))
        mx = float(norms.max())
        pair_rows.append(
            PairResidual(
                ids[pair.a],
                ids[pair.b],
                pair.n_points,
                rms,
                med,
                mx,
                float(r[:, 0].mean()),
                float(r[:, 1].mean()),
                pair.active,
                pair.source,
                pair.rejected_reason,
            )
        )
        _bin_disagreement(cells, qa - origin, norms, not pair.active, params)
        if pair.active:
            all_norms.append(norms)
            for v in (pair.a, pair.b):
                acc = per_view.setdefault(v, [0.0, 0.0, 0.0, 0.0])
                acc[0] += float(np.sum(norms**2))
                acc[1] += len(norms)
                acc[2] = max(acc[2], mx)
                acc[3] += 1
        reason = (
            "rejected"
            if not pair.active
            else "median"
            if med > params.seam_median_px
            else "rms"
            if rms > params.seam_rms_px
            else None
        )
        if reason:
            zone = qa - origin
            seams.append(
                Seam(
                    ids[pair.a],
                    ids[pair.b],
                    rms,
                    med,
                    mx,
                    reason,
                    float(zone[:, 0].min()),
                    float(zone[:, 1].min()),
                    float(zone[:, 0].max()),
                    float(zone[:, 1].max()),
                    pair.n_points,
                )
            )
    seams.sort(key=lambda s: (s.reason != "rejected", -s.rms_px))
    view_rows = tuple(
        ViewResidual(ids[v], int(acc[3]), int(acc[1]), float(np.sqrt(acc[0] / acc[1])), acc[2])
        for v, acc in sorted(per_view.items())
    )
    norms_all = np.concatenate(all_norms) if all_norms else np.zeros(1)
    rms = float(np.sqrt(np.mean(norms_all**2)))
    median, mx = float(np.median(norms_all)), float(norms_all.max())

    reasons: list[str] = []
    verdict = AlignVerdict.GOOD
    if not outcome.converged or not np.isfinite(rms):
        verdict = AlignVerdict.BAD
        reasons.append("fit did not converge")
    if rms > params.check_rms_px:
        verdict = AlignVerdict.BAD
        reasons.append(f"rms {rms:.2f} px above {params.check_rms_px:g}")
    elif rms > params.good_rms_px:
        verdict = max(verdict, AlignVerdict.TO_CHECK, key=_rank)
        reasons.append(f"rms {rms:.2f} px above {params.good_rms_px:g}")
    if seams and verdict is AlignVerdict.GOOD:
        verdict = AlignVerdict.TO_CHECK
    if seams:
        reasons.append(f"{len(seams)} seam(s) to check")
    if unplaced:
        if verdict is AlignVerdict.GOOD:
            verdict = AlignVerdict.TO_CHECK
        reasons.append(f"{len(unplaced)} view(s) not placed")
    chosen = next(f for f in fits if f.chosen)
    if not chosen.well_conditioned:
        if verdict is AlignVerdict.GOOD:
            verdict = AlignVerdict.TO_CHECK
        reasons.append("scales of the chosen model out of the plausible range")

    return AlignmentResult(
        schema_version=ALIGN_SCHEMA_VERSION,
        input_key=run.input_key,
        folder=analysis.folder,
        model=kind.value,
        reference_view=ids[reference],
        frame_origin=(float(origin[0]), float(origin[1])),
        distortion=Distortion(
            b,
            params.estimate_distortion,
            radial.normalisation_radius(problem.views[0].width, problem.views[0].height),
        ),
        views=tuple(transforms),
        unplaced=tuple(unplaced),
        model_fits=tuple(fits),
        extent=extent,
        rms_px=rms,
        median_px=median,
        max_px=mx,
        pairs=tuple(pair_rows),
        view_residuals=view_rows,
        seams=tuple(seams[: params.max_seams]),
        verdict=verdict,
        verdict_reasons=tuple(reasons),
        scale=ScaleInfo(
            px_mm,
            "declared" if px_mm else "none",
            width / px_mm if px_mm else None,
            height / px_mm if px_mm else None,
        ),
        stats=AlignStats(
            seconds_by_stage=dict(seconds),
            n_points=n_points,
            n_points_thinned=thinned,
            iterations=iterations,
            solver=solver,
        ),
        errors=tuple(errors),
        manual_placements={
            v: (float(x), float(y)) for v, (x, y) in manual.items() if v in placement_of
        },
        disagreement=_disagreement(cells, params),
    )


def _bin_disagreement(
    cells: dict[tuple[int, int], list[float]],
    positions: np.ndarray,
    norms: np.ndarray,
    rejected: bool,
    params: AlignParams,
) -> None:
    """Range les points d'une paire par case de `disagreement_cell_px` de l'image maître."""
    size = params.disagreement_cell_px
    ix = np.floor(positions[:, 0] / size).astype(np.int64)
    iy = np.floor(positions[:, 1] / size).astype(np.int64)
    key = iy * (1 << 20) + ix
    order = np.argsort(key, kind="stable")
    key, norms = key[order], norms[order]
    uniq, start = np.unique(key, return_index=True)
    over = norms > params.check_rms_px
    for u, lo, hi in zip(
        uniq.tolist(), start.tolist(), [*start[1:].tolist(), len(key)], strict=True
    ):
        cur = cells.setdefault((u & ((1 << 20) - 1), u >> 20), [0.0, 0.0, 0.0, 0.0])
        n = hi - lo
        cur[0] += n
        cur[1] = max(cur[1], float(norms[lo:hi].max()))
        cur[2] += n if rejected else 0
        cur[3] += int(over[lo:hi].sum())


def _disagreement(cells: dict[tuple[int, int], list[float]], params: AlignParams) -> Disagreement:
    rows = tuple(
        DisagreementCell(x, y, int(n), mx, int(rej), int(over))
        for (x, y), (n, mx, rej, over) in sorted(cells.items(), key=lambda kv: (kv[0][1], kv[0][0]))
    )
    return Disagreement(
        params.disagreement_cell_px,
        params.check_rms_px,
        rows,
        sum(c.n_points for c in rows),
        sum(c.rejected for c in rows),
        sum(c.over for c in rows),
    )


def _rank(v: AlignVerdict) -> int:
    return {AlignVerdict.GOOD: 0, AlignVerdict.TO_CHECK: 1, AlignVerdict.BAD: 2}[v]
