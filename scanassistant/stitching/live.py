"""État affiché d'un assemblage en cours, tenu à jour par les événements du moteur.

Sans Qt : `LiveState.apply` range chaque événement et dit quelles parties de l'écran changent ;
l'écran n'a qu'à les redessiner, une fois par lot. Rien de calculé ici n'est un chiffre
inventé : un temps restant inconnu reste `None`.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from scanassistant.core.longtask import (
    Heartbeat,
    StageFinished,
    StageStarted,
    TaskCancelled,
    TaskError,
    TaskEvent,
)
from scanassistant.stitching.align_model import AlignmentResult, Unplaced, UnplacedReason
from scanassistant.stitching.model import (
    AnalysisResult,
    GridLayout,
    SetAsideReason,
    ViewSource,
)
from scanassistant.stitching.progress import (
    AdjustIteration,
    AlignmentFinished,
    AnalysisFinished,
    BandRendered,
    FeaturesFound,
    IslandPlaced,
    PairEvaluated,
    PhotometryEstimated,
    PositionsProvisional,
    PreviewReady,
    ViewInspected,
    ViewSetAside,
)

STEPS = ("read", "overlaps", "placing", "aligning", "developing", "rendering", "levels")
STAGE_STEP = {
    "inventory": "read",
    "read": "read",
    "preselect": "overlaps",
    "match": "overlaps",
    "graph": "placing",
    "grid": "placing",
    "load": "aligning",
    "fit": "aligning",
    "islands": "aligning",
    "final": "aligning",
    "report": "aligning",
    "develop": "developing",
    "photometry": "developing",
    "render": "rendering",
    "outputs": "levels",
}
SET_ASIDE_WORDS = {
    SetAsideReason.DUPLICATE: "duplicate",
    SetAsideReason.FEATURELESS: "blank",
    SetAsideReason.SATURATED: "saturated",
    SetAsideReason.NO_NEIGHBOUR: "unlinked",
    SetAsideReason.UNREADABLE: "unreadable",
}
MIN_ETA_ELAPSED_S = 3.0
MIN_ETA_SHARE = 0.03
_PLACEABLE = {UnplacedReason.NO_OVERLAP, UnplacedReason.NO_CORRELATION, UnplacedReason.NO_HINT}
_TRANSPOSE = {
    "rows": "columns",
    "columns": "rows",
    "serpentine_rows": "serpentine_columns",
    "serpentine_columns": "serpentine_rows",
    "free": "free",
}

# Change à l'écran : parties à redessiner après un lot d'événements.
BAR, STEPS_LIST, TILES, POSITIONS, LINKS, ASIDE, INFO, PREVIEW, BANDS, ERROR = (
    "bar",
    "steps",
    "tiles",
    "positions",
    "links",
    "aside",
    "info",
    "preview",
    "bands",
    "error",
)


@dataclass
class StepInfo:
    status: str = "todo"  # todo, now, done
    seconds: float = 0.0
    reused: bool = False


@dataclass(frozen=True)
class PlacementGroup:
    """Vues que l'ajustement n'a pas pu placer, et pourquoi."""

    views: tuple[str, ...]
    reason: UnplacedReason

    @property
    def placeable(self) -> bool:
        return self.reason in _PLACEABLE


@dataclass
class LiveState:
    clock: Callable[[], float] = time.monotonic
    views: dict[str, ViewSource] = field(default_factory=dict)
    ready: set[str] = field(default_factory=set)
    aside: dict[str, tuple[str, str]] = field(default_factory=dict)
    links: set[tuple[str, str]] = field(default_factory=set)
    pairs_seen: int = 0
    positions: dict[str, tuple[float, float]] = field(default_factory=dict)
    steps: dict[str, StepInfo] = field(default_factory=lambda: {s: StepInfo() for s in STEPS})
    stage: str = ""
    done: int = 0
    total: int = 0
    eta_s: float | None = None
    analysis: AnalysisResult | None = None
    alignment: AlignmentResult | None = None
    model: str = ""
    preview_size: tuple[int, int] | None = None
    preview_scale: float | None = None
    band: tuple[int, int] = (0, 0)
    photometry: PhotometryEstimated | None = None
    errors: list[TaskError] = field(default_factory=list)
    cancelled_stage: str | None = None
    left_out: set[str] = field(default_factory=set)
    cached: dict[str, int] = field(default_factory=dict)
    _counted: int = 0
    _stage_started: float = 0.0

    # --- événements --------------------------------------------------------------------------

    def apply(self, event: TaskEvent) -> set[str]:
        handler = _HANDLERS.get(type(event))
        return handler(self, event) if handler is not None else set()

    def apply_all(self, events: list[TaskEvent]) -> set[str]:
        changed: set[str] = set()
        for event in events:
            changed |= self.apply(event)
        return changed

    def _stage_started_event(self, event: StageStarted) -> set[str]:
        self.stage, self.done, self.total = event.stage, 0, event.total
        self.eta_s, self._counted = None, 0
        self._stage_started = self.clock()
        step = STAGE_STEP.get(event.stage)
        if step is not None:
            for name in STEPS[: STEPS.index(step)]:
                self.steps[name].status = "done"
            self.steps[step].status = "now"
        return {BAR, STEPS_LIST}

    def _stage_finished(self, event: StageFinished) -> set[str]:
        step = STAGE_STEP.get(event.stage)
        if step is not None:
            self.steps[step].seconds += event.seconds
        if event.stage == self.stage:
            self.done = max(self.done, event.done, self.total if self.total else 0)
            self.eta_s = None
        return {BAR, STEPS_LIST}

    def _heartbeat(self, event: Heartbeat) -> set[str]:
        if event.stage != self.stage:
            return set()
        self.done = max(event.done, self._counted)
        self.total = event.total
        self.eta_s = event.eta_s if self._eta_reliable(event) else None
        return {BAR}

    def _eta_reliable(self, event: Heartbeat) -> bool:
        return (
            event.eta_s is not None
            and event.elapsed_s >= MIN_ETA_ELAPSED_S
            and event.total > 0
            and event.done / event.total >= MIN_ETA_SHARE
        )

    def _count(self, stage: str, cached: bool = False) -> set[str]:
        if self.stage == stage:
            self._counted += 1
            self.done = max(self.done, self._counted)
        if cached:
            self.cached[stage] = self.cached.get(stage, 0) + 1
        return {BAR}

    def _inspected(self, event: ViewInspected) -> set[str]:
        self.views[event.view.view_id] = event.view
        return self._count("inventory", event.cached) | {TILES, INFO}

    def _features(self, event: FeaturesFound) -> set[str]:
        self.ready.add(event.view_id)
        return self._count("read", event.cached) | {TILES}

    def _pair(self, event: PairEvaluated) -> set[str]:
        self.pairs_seen += 1
        changed = self._count("match", event.cached)
        if event.pair.linked:
            self.links.add((event.pair.view_a, event.pair.view_b))
            changed |= {LINKS, INFO}
        return changed

    def _set_aside(self, event: ViewSetAside) -> set[str]:
        entry = event.entry
        self.aside[entry.view_id] = (
            SET_ASIDE_WORDS.get(entry.reason, entry.reason.value),
            entry.detail,
        )
        return {ASIDE, TILES, INFO}

    def _positions(self, event: PositionsProvisional) -> set[str]:
        sizes = {v: (s.width, s.height) for v, s in self.views.items()}
        self.positions = components_layout(event.positions, sizes)
        return {POSITIONS, INFO}

    def _iteration(self, event: AdjustIteration) -> set[str]:
        self.model = event.model
        return {INFO}

    def _analysis_done(self, event: AnalysisFinished) -> set[str]:
        self.analysis = event.result
        for view in event.result.views:
            self.views.setdefault(view.view_id, view)
        for entry in event.result.set_aside:
            self.aside.setdefault(
                entry.view_id,
                (SET_ASIDE_WORDS.get(entry.reason, entry.reason.value), entry.detail),
            )
        self.links = {(p.view_a, p.view_b) for p in event.result.pairs if p.linked}
        return {INFO, LINKS, ASIDE, TILES}

    def _alignment_done(self, event: AlignmentFinished) -> set[str]:
        self.alignment = event.result
        self.model = event.result.model
        return {INFO, POSITIONS, ASIDE, TILES}

    def _island(self, event: IslandPlaced) -> set[str]:
        return {INFO}

    def _photometry(self, event: PhotometryEstimated) -> set[str]:
        self.photometry = event
        return {INFO, STEPS_LIST}

    def _preview(self, event: PreviewReady) -> set[str]:
        height, width = event.image.shape[:2]
        self.preview_size, self.preview_scale = (width, height), event.scale
        return {PREVIEW, INFO}

    def _band(self, event: BandRendered) -> set[str]:
        self.band = (event.index + 1, event.n_bands)
        self.done, self.total = event.index + 1, event.n_bands
        if event.index >= 1 and event.eta_s is not None:
            self.eta_s = event.eta_s
        return {BANDS, BAR, STEPS_LIST}

    def _error(self, event: TaskError) -> set[str]:
        self.errors.append(event)
        return {ERROR}

    def _cancelled(self, event: TaskCancelled) -> set[str]:
        self.cancelled_stage = event.stage
        return {BAR}

    # --- lecture -----------------------------------------------------------------------------

    @property
    def fatal_error(self) -> TaskError | None:
        return next((e for e in reversed(self.errors) if e.fatal), None)

    @property
    def step_now(self) -> str | None:
        return next((s for s in STEPS if self.steps[s].status == "now"), None)

    @property
    def progress(self) -> float | None:
        """Part faite de l'étape en cours, ou `None` si le total est inconnu."""
        if self.total <= 0:
            return None
        return min(max(self.done / self.total, 0.0), 1.0)

    @property
    def grid(self) -> GridLayout | None:
        return self.analysis.grid if self.analysis is not None else None

    def finish_all(self) -> None:
        for info in self.steps.values():
            info.status = "done"

    def placement_groups(self) -> list[PlacementGroup]:
        """Vues non placées par l'ajustement, groupées par île, sans celles laissées de côté."""
        if self.alignment is None:
            return []
        groups: dict[tuple[str, ...], Unplaced] = {}
        for entry in self.alignment.unplaced:
            if entry.view_id in self.left_out:
                continue
            members = tuple(sorted(entry.island or (entry.view_id,)))
            groups.setdefault(members, entry)
        return [PlacementGroup(views, entry.reason) for views, entry in groups.items()]

    def kept_count(self) -> int | None:
        """Vues retenues pour l'assemblage, connues à la fin de l'analyse."""
        return len(self.analysis.kept) if self.analysis is not None else None


_HANDLERS: dict[type, Callable[[LiveState, TaskEvent], set[str]]] = {
    StageStarted: LiveState._stage_started_event,  # type: ignore[dict-item]
    StageFinished: LiveState._stage_finished,  # type: ignore[dict-item]
    Heartbeat: LiveState._heartbeat,  # type: ignore[dict-item]
    ViewInspected: LiveState._inspected,  # type: ignore[dict-item]
    FeaturesFound: LiveState._features,  # type: ignore[dict-item]
    PairEvaluated: LiveState._pair,  # type: ignore[dict-item]
    ViewSetAside: LiveState._set_aside,  # type: ignore[dict-item]
    PositionsProvisional: LiveState._positions,  # type: ignore[dict-item]
    AdjustIteration: LiveState._iteration,  # type: ignore[dict-item]
    AnalysisFinished: LiveState._analysis_done,  # type: ignore[dict-item]
    AlignmentFinished: LiveState._alignment_done,  # type: ignore[dict-item]
    IslandPlaced: LiveState._island,  # type: ignore[dict-item]
    PhotometryEstimated: LiveState._photometry,  # type: ignore[dict-item]
    PreviewReady: LiveState._preview,  # type: ignore[dict-item]
    BandRendered: LiveState._band,  # type: ignore[dict-item]
    TaskError: LiveState._error,  # type: ignore[dict-item]
    TaskCancelled: LiveState._cancelled,  # type: ignore[dict-item]
}


# --- Disposition -----------------------------------------------------------------------------


def components_layout(
    positions: tuple, sizes: dict[str, tuple[int, int]]
) -> dict[str, tuple[float, float]]:
    """Centres des vues ; chaque composante hors la première est posée à droite de la précédente."""
    by_component: dict[int, list] = {}
    for p in positions:
        by_component.setdefault(p.component, []).append(p)
    out: dict[str, tuple[float, float]] = {}
    shift = 0.0
    for component in sorted(by_component):
        members = by_component[component]
        half_w = {p.view_id: sizes.get(p.view_id, (0, 0))[0] / 2 for p in members}
        left = min(p.x - half_w[p.view_id] for p in members)
        right = max(p.x + half_w[p.view_id] for p in members)
        offset = shift - left if component != min(by_component) else 0.0
        for p in members:
            out[p.view_id] = (p.x + offset, p.y)
        shift = right + offset + (max(half_w.values(), default=0.0) or 100.0)
    return out


def slot_layout(
    ids: list[str],
    sizes: dict[str, tuple[int, int]],
    *,
    cols: int | None = None,
    pattern: str = "rows",
    aspect: float = 1.6,
) -> dict[str, tuple[float, float]]:
    """Centres sur une grille régulière dans l'ordre donné : mosaïque d'attente avant les positions
    trouvées. `cols` et `pattern` viennent de la grille déclarée, sinon grille proche de l'écran."""
    if not ids:
        return {}
    w = max((sizes.get(v, (0, 0))[0] for v in ids), default=0) or 300
    h = max((sizes.get(v, (0, 0))[1] for v in ids), default=0) or 200
    by_columns = pattern.endswith("columns")
    if cols is None:
        cols = max(1, math.ceil(math.sqrt(len(ids) * aspect * h / w)))
    out: dict[str, tuple[float, float]] = {}
    for index, view_id in enumerate(ids):
        line, pos = divmod(index, cols)
        if pattern.startswith("serpentine") and line % 2 == 1:
            pos = cols - 1 - pos
        col, row = (line, pos) if by_columns else (pos, line)
        out[view_id] = ((col + 0.5) * w * 1.04, (row + 0.5) * h * 1.04)
    return out


def grids_agree(declared: tuple[int, int, str], found: GridLayout) -> bool:
    """La grille trouvée est celle qui a été déclarée (lignes, colonnes, ordre ; transposée ok)."""
    rows, cols, pattern = declared
    same = (rows, cols) == (found.rows, found.cols) and (found.pattern in (pattern, "free"))
    flipped = (cols, rows) == (found.rows, found.cols) and (
        found.pattern in (_TRANSPOSE.get(pattern, pattern), "free")
    )
    return same or flipped
