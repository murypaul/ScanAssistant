"""Étape Stitching de l'outil : le calcul se regarde pendant qu'il se fait.

Le moteur tourne dans un fil de travail (`gui.task_runner`) ; ses événements arrivent par lots, au
plus 20 fois par seconde, et `stitching.live.LiveState` en tient l'état. Cet écran ne fait que
dessiner : mosaïque qui se place, vues mises de côté, aperçu puis bandes rendues, une barre
d'avancement, un panneau d'information. Une erreur est dite dans le bandeau, jamais dans une
fenêtre ; tout slot rattrape et journalise ses exceptions.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from scanassistant.core.longtask import (
    CancelToken,
    Heartbeat,
    TaskEvent,
)
from scanassistant.gui.postprocessing.stitching_image_step import (
    PANEL_WIDTH,
    StepSettings,
    _mpx_value,
    _set_role,
    _short_id,
)
from scanassistant.gui.postprocessing.stitching_views_step import StitchRequest
from scanassistant.gui.task_runner import TaskRunner
from scanassistant.gui.theme import (
    ACCENT,
    ACCENT_OK,
    BORDER,
    PREVIEW_BACKGROUND,
    TEXT_SECONDARY,
)
from scanassistant.gui.widgets.mosaic_view import MosaicStyle, MosaicView
from scanassistant.gui.widgets.tiled_image_view import tile_to_image
from scanassistant.i18n import display_key, format_number, t
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.stitching import live
from scanassistant.stitching.align_model import AlignmentResult
from scanassistant.stitching.job import JobOutcome, StitchJob, run_job
from scanassistant.stitching.params import AlignParams, AnalysisParams, RenderParams
from scanassistant.stitching.progress import (
    AdjustIteration,
    BandRendered,
    PositionsProvisional,
    PreviewReady,
    ViewInspected,
)

log = logging.getLogger(__name__)

STRIP_WIDTH = 200
STRIP_THUMB = (38, 26)
IDLE, RUNNING, STOPPING, STOPPED, FAILED, PLACING, DONE = (
    "idle",
    "running",
    "stopping",
    "stopped",
    "failed",
    "placing",
    "done",
)
_STEP_KEYS = {step: f"stitch.step_{step}" for step in live.STEPS}
_REASON_KEYS = {
    "no_overlap": "stitch.unplaced_no_overlap",
    "no_correlation": "stitch.unplaced_no_correlation",
    "no_hint": "stitch.unplaced_no_hint",
    "no_image": "stitch.unplaced_no_image",
    "not_requested": "stitch.unplaced_not_requested",
}


def fit_word(rms_px: float, params: AlignParams | None = None) -> str:
    """Résidu en un mot, selon les seuils de l'ajustement (1 px et 3 px par défaut)."""
    params = params or AlignParams()
    if rms_px <= params.good_rms_px:
        return t("stitch.fit_good")
    return t("stitch.fit_check") if rms_px <= params.check_rms_px else t("stitch.fit_bad")


def merge_key(event: TaskEvent) -> str | None:
    """Les événements dont seul le dernier compte (avancement, positions, aperçu)."""
    if isinstance(event, Heartbeat):
        return "beat"
    if isinstance(event, AdjustIteration):
        return "iteration"
    if isinstance(event, PositionsProvisional):
        return "positions"
    if isinstance(event, PreviewReady):
        return "preview"
    return None


def format_duration(seconds: float) -> str:
    """`35 s`, `6 min`, `1 h 12 min` : arrondi à ce que l'oeil lit, jamais au-dessous de 5 s."""
    s = max(round(seconds), 1)
    if s < 60:
        return t("stitch.seconds", n=s if s < 10 else max(5 * round(s / 5), 5))
    if s < 3600:
        return t("stitch.minutes", n=round(s / 60))
    return t("stitch.hours_minutes", h=s // 3600, m=s % 3600 // 60)


def _exact(seconds: float) -> str:
    s = max(int(round(seconds)), 0)
    if s < 60:
        return t("stitch.seconds", n=s)
    if s < 3600:
        return t("stitch.minutes_seconds", m=s // 60, s=s % 60)
    return t("stitch.hours_minutes", h=s // 3600, m=s % 3600 // 60)


@dataclass
class _StepRow:
    dot: QLabel
    name: QLabel
    detail: QLabel
    time: QLabel


class StitchingProgressStep(QWidget):
    status_message = Signal(str)
    progress_changed = Signal(int)  # 0..100 ; -1 : aucun calcul en cours
    outcome_ready = Signal(object)  # JobOutcome
    running_changed = Signal(bool)

    def __init__(self, settings: StepSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings or StepSettings()
        self.state = live.LiveState()
        self.mode = IDLE
        self._request: StitchRequest | None = None
        self._job: StitchJob | None = None
        self._previous: AlignmentResult | None = None
        self._after_stop: str | None = None
        self._placing: live.PlacementGroup | None = None
        self._images: dict[str, QImage] = {}
        self._thumbs: dict[str, QPixmap] = {}
        self._closed = False
        self._last_percent = -1
        self._master_frame = False
        self._refreshes = 0
        self._failures_logged: set[tuple[str, str]] = set()

        self._runner = TaskRunner(self._work, merge=merge_key, parent=self)
        self._runner.events.connect(self._on_events)
        self._runner.finished.connect(self._on_finished)

        self.mosaic = MosaicView(
            MosaicStyle(
                background=QColor(PREVIEW_BACKGROUND),
                link=_alpha(ACCENT, 90),
                marker=QColor(ACCENT),
                outline=QColor(BORDER),
                edge=_alpha(TEXT_SECONDARY, 120),
            )
        )
        self.mosaic.movable_group_moved.connect(lambda: None)
        self.hint = QLabel(self.mosaic.viewport())
        self.hint.setProperty("role", "hint-overlay")
        self.hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hint.hide()
        self.banner = self._build_banner()
        self.strip = self._build_strip()
        self.bar_row = self._build_bar_row()
        self.panel = self._build_panel()

        stage = QHBoxLayout()
        stage.setContentsMargins(0, 0, 0, 0)
        stage.setSpacing(0)
        stage.addWidget(self.mosaic, stretch=1)
        stage.addWidget(self.strip)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(0)
        left.addWidget(self.banner)
        left.addLayout(stage, stretch=1)
        left.addWidget(self.bar_row)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(left, stretch=1)
        layout.addWidget(self.panel)
        for sequence, slot in (
            ("Escape", self.cancel),
            ("Return", self.primary_action),
            ("Enter", self.primary_action),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(slot)
        self._refresh_all()

    # --- construction ----------------------------------------------------------------------

    def _build_banner(self) -> QWidget:
        banner = QWidget()
        banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(banner)
        row.setContentsMargins(16, 6, 8, 6)
        self.banner_label = QLabel()
        self.banner_label.setWordWrap(True)
        self.banner_button = QPushButton(f"{t('stitch.resume')}  {display_key('Enter')}")
        self.banner_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.banner_button.setProperty("role", "warning-banner-action")
        self.banner_button.clicked.connect(self.primary_action)
        row.addWidget(self.banner_label, stretch=1)
        row.addWidget(self.banner_button)
        banner.hide()
        return banner

    def _build_strip(self) -> QWidget:
        strip = QWidget()
        strip.setProperty("role", "aside-strip")
        strip.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        strip.setFixedWidth(STRIP_WIDTH)
        outer = QVBoxLayout(strip)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            "QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        body = QWidget()
        self._strip_layout = QVBoxLayout(body)
        self._strip_layout.setContentsMargins(16, 16, 16, 16)
        self._strip_layout.setSpacing(12)
        scroll.setWidget(body)
        outer.addWidget(scroll)
        strip.hide()
        return strip

    def _build_bar_row(self) -> QWidget:
        row = QWidget()
        row.setProperty("role", "progress-row")
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row.setFixedHeight(58)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(24, 0, 24, 0)
        layout.setSpacing(16)
        self.bar_label = QLabel()
        self.bar_label.setMinimumWidth(190)
        self.bar = QProgressBar()
        self.bar.setProperty("role", "step-progress")
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.eta_label = QLabel()
        self.eta_label.setProperty("role", "secondary")
        self.eta_label.setMinimumWidth(150)
        self.eta_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.cancel_button = QPushButton(f"{t('stitch.cancel')}  {display_key('Esc')}")
        self.cancel_button.clicked.connect(self.cancel)
        self.primary_button = QPushButton()
        self.primary_button.setProperty("role", "primary-action")
        self.primary_button.clicked.connect(self.primary_action)
        for button in (self.cancel_button, self.primary_button):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self.bar_label)
        layout.addWidget(self.bar, stretch=1)
        layout.addWidget(self.eta_label)
        layout.addWidget(self.primary_button)
        layout.addWidget(self.cancel_button)
        return row

    def _build_panel(self) -> QWidget:
        panel = QWidget()
        panel.setProperty("role", "info-panel")
        panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        panel.setFixedWidth(PANEL_WIDTH)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(22, 20, 22, 20)
        outer.setSpacing(14)
        self.title_label = QLabel()
        self.title_label.setProperty("role", "step-title")
        self.title_label.setWordWrap(True)
        outer.addWidget(self.title_label)

        steps = QVBoxLayout()
        steps.setSpacing(10)
        self._rows: dict[str, _StepRow] = {}
        for step in live.STEPS:
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(1)
            dot = QLabel()
            dot.setFixedSize(10, 10)
            name = QLabel(t(_STEP_KEYS[step]))
            detail = QLabel()
            detail.setProperty("role", "secondary")
            detail.setWordWrap(True)
            seconds = QLabel()
            seconds.setProperty("role", "secondary")
            grid.addWidget(dot, 0, 0, alignment=Qt.AlignmentFlag.AlignTop)
            grid.addWidget(name, 0, 1)
            grid.addWidget(seconds, 0, 2, alignment=Qt.AlignmentFlag.AlignRight)
            grid.addWidget(detail, 1, 1, 1, 2)
            grid.setColumnStretch(1, 1)
            steps.addLayout(grid)
            self._rows[step] = _StepRow(dot, name, detail, seconds)
        outer.addLayout(steps)

        facts = QWidget()
        facts.setProperty("role", "panel-section")
        facts.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._facts = QGridLayout(facts)
        self._facts.setContentsMargins(0, 14, 0, 0)
        self._facts.setHorizontalSpacing(12)
        self._facts.setVerticalSpacing(6)
        self._facts.setColumnStretch(1, 1)
        outer.addWidget(facts)
        self._facts_box = facts
        outer.addStretch(1)
        return panel

    # --- cycle de vie ------------------------------------------------------------------------

    @property
    def request(self) -> StitchRequest | None:
        return self._request

    @property
    def is_running(self) -> bool:
        return self.mode in (RUNNING, STOPPING)

    def _work(self, emit, cancel: CancelToken):  # noqa: ANN001, ANN202
        """Corps du fil de travail : le moteur n'est jamais appelé depuis le fil de l'interface."""
        assert self._job is not None
        return run_job(self._job, on_event=emit, cancel=cancel)

    def start(
        self,
        request: StitchRequest,
        *,
        manual: dict[str, tuple[float, float]] | None = None,
    ) -> bool:
        """Lance (ou relance) l'assemblage ; le travail déjà rangé est repris. Faux si un calcul
        tourne déjà."""
        if self.is_running or self._closed:
            return False
        fresh = request is not self._request
        self._request = request
        if fresh:
            self._previous = None
            self.state = live.LiveState()
        s = self._settings
        self._job = StitchJob(
            folder=request.folder,
            work=request.work,
            out=request.out,
            analysis_params=s.analysis_params or AnalysisParams(),  # type: ignore[arg-type]
            align_params=s.align_params or AlignParams(),  # type: ignore[arg-type]
            render_params=s.render_params or RenderParams(),  # type: ignore[arg-type]
            manual=dict(manual or {}),
            previous=self._previous or (self.state.alignment if manual else None),
            declared_grid=request.declared,
        )
        self._reset(request)
        self.mode = RUNNING
        self._after_stop = None
        self._hide_banner()
        self._refresh_all()
        self.running_changed.emit(True)
        self._runner.start()
        self.status_message.emit(t("stitch.status_step", step=t(_STEP_KEYS["read"])))
        return True

    def _reset(self, request: StitchRequest) -> None:
        self._failures_logged.clear()
        self.state = live.LiveState()
        self.mosaic.clear_tiles()
        self.mosaic.clear_render()
        self._master_frame = False
        self._thumbs.clear()
        self._images = dict(request.thumbnails)
        sizes = {v.view_id: (v.width, v.height) for v in request.views}
        for view in request.views:
            self.state.views[view.view_id] = view
        order = [
            v.view_id
            for v in sorted(request.views, key=lambda v: (v.settings.captured_at or "", v.view_id))
        ]
        for view_id in order:
            width, height = sizes[view_id]
            self.mosaic.add_tile(view_id, self._images.get(view_id), width, height)
        declared = request.declared
        slots = live.slot_layout(
            order,
            sizes,
            cols=declared.cols if declared is not None else None,
            pattern=declared.pattern if declared is not None else "rows",
        )
        self.mosaic.place(slots, animate=False)
        self.mosaic.fit()

    def cancel(self) -> None:
        """Échap : arrête le calcul en gardant le travail fait, ou sort du placement manuel."""
        if self.mode == RUNNING:
            self.mode = STOPPING
            self._runner.cancel()
            self._refresh_bar()
        elif self.mode == PLACING:
            self._leave_placing()
            self._show_stopped()

    def primary_action(self) -> None:
        """Entrée : relance après un arrêt, ou valide le placement manuel."""
        if self.mode in (STOPPED, FAILED) and self._request is not None:
            self.start(self._request)
        elif self.mode == PLACING:
            self._commit_placing()

    def shutdown(self, timeout_ms: int = 60000) -> None:
        """Fermeture : annule le calcul, attend le fil, journalise. Aucun fichier partiel (le moteur
        n'écrit l'image maître qu'au bout)."""
        if self._closed:
            return
        self._closed = True
        was_running = self.is_running
        if was_running and self._request is not None:
            log.warning("stitching cancelled by application close: %s", self._request.folder.name)
            try:
                Journal(self._request.work / "LOGS").log(
                    "STITCH",
                    "cancelled_on_close",
                    details={"stage": self.state.stage, "folder": str(self._request.folder)},
                )
            except OSError:
                log.exception("cannot journal the stitching cancel at close")
        if not self._runner.stop(timeout_ms):
            log.error("stitching still running %d ms after close", timeout_ms)
        self.mode = IDLE if not was_running else STOPPED

    # --- événements du moteur ----------------------------------------------------------------

    def _on_events(self, batch: list) -> None:
        if self._closed:
            return
        try:
            self._media(batch)
            changed = self.state.apply_all(batch)
            self._refresh(changed)
        except Exception as exc:  # noqa: BLE001 - frontière de slot : rattrapée, journalisée, dite
            get_logger().exception("stitching progress: event batch failed")
            self._journal_display_failure("events", exc)
            self._show_banner(t("stitch.failed", step=self._step_name(), error="display"), True)

    def _media(self, batch: list) -> None:
        """Images portées par les événements : vignettes, aperçu, bandes."""
        preview: PreviewReady | None = None
        for event in batch:
            if isinstance(event, ViewInspected):
                view_id = event.view.view_id
                if event.thumbnail is not None and view_id not in self._images:
                    self._images[view_id] = tile_to_image(event.thumbnail)
                if not self.mosaic.has_tile(view_id) and view_id not in self.state.aside:
                    self.mosaic.add_tile(
                        view_id, self._images.get(view_id), event.view.width, event.view.height
                    )
            elif isinstance(event, PreviewReady):
                preview = event
            elif isinstance(event, BandRendered):
                self.mosaic.add_band(
                    event.y0, tile_to_image(event.thumbnail), event.scale, event.y1
                )
        if preview is not None:
            self.mosaic.set_backdrop(tile_to_image(preview.image), preview.scale)
            height, width = preview.image.shape[:2]
            self.mosaic.set_fixed_bounds(
                QRectF(0, 0, width / preview.scale, height / preview.scale)
            )
            self.mosaic.set_tiles_visible(False)

    def _refresh(self, changed: set[str]) -> None:
        self._refreshes += 1
        state = self.state
        if live.TILES in changed:
            self.mosaic.set_tiles_ready(state.ready)
            for view_id in state.aside:
                if self.mosaic.has_tile(view_id):
                    self.mosaic.remove_tile(view_id)
        if live.LINKS in changed:
            self.mosaic.set_links(sorted(state.links))
        if live.POSITIONS in changed:
            self._place()
        if live.ASIDE in changed:
            self._refresh_strip()
        if live.BAR in changed:
            self._refresh_bar()
        if live.STEPS_LIST in changed:
            self._refresh_steps()
        if live.INFO in changed:
            self._refresh_facts()
            self._refresh_title()
        if live.ERROR in changed and state.fatal_error is not None:
            self.status_message.emit(state.fatal_error.message)

    def _place(self) -> None:
        state = self.state
        alignment = state.alignment
        if alignment is not None:
            centers = {v.view_id: v.center for v in alignment.views}
            if alignment.extent is not None and not self.mosaic.has_backdrop():
                self.mosaic.set_fixed_bounds(
                    QRectF(0, 0, alignment.extent.width, alignment.extent.height)
                )
            self._master_frame = True
            for view_id in list(self.mosaic.tile_keys()):
                if view_id not in centers:
                    self.mosaic.remove_tile(view_id)
            self.mosaic.place(centers)
        elif state.positions and not self._master_frame:
            self.mosaic.place(state.positions)

    # --- fin ---------------------------------------------------------------------------------

    def _on_finished(self, result: object, error: str, cancelled: bool) -> None:
        if self._closed:
            return
        dropped = self._runner.dropped
        if dropped:
            self._journal("events_dropped", "warn", {"count": dropped})
        try:
            self._master_frame = self._master_frame or self.state.alignment is not None
            if cancelled:
                after, self._after_stop = self._after_stop, None
                self.mode = STOPPED
                self.running_changed.emit(False)
                self._set_percent(-1)
                if after == "place" and self._placing is not None:
                    self._enter_placing(self._placing)
                else:
                    self._show_stopped()
            elif error:
                self.mode = FAILED
                self.running_changed.emit(False)
                self._set_percent(-1)
                self._show_banner(
                    t("stitch.failed", step=self._step_name(), error=_first_line(error)), True
                )
                self.status_message.emit(
                    t("stitch.failed", step=self._step_name(), error=_first_line(error))
                )
            elif isinstance(result, JobOutcome):
                self.mode = DONE
                self.state.finish_all()
                self.running_changed.emit(False)
                self._set_percent(-1)
                self._remember_alignment(result.alignment)
                self.outcome_ready.emit(result)
                self.status_message.emit(
                    t("stitch.status_done", name=Path(result.render.out_path).name)
                )
                if result.deliverables_error:
                    note = t(
                        "stitch.deliverables_failed", error=_first_line(result.deliverables_error)
                    )
                    self._show_banner(note, True)
                    self.status_message.emit(note)
            self._refresh_all()
        except Exception as exc:  # noqa: BLE001 - frontière de slot
            get_logger().exception("stitching progress: end of run failed")
            self._journal_display_failure("finished", exc)
            self.mode = FAILED
            self._show_banner(t("stitch.failed", step=self._step_name(), error="display"), True)

    def _remember_alignment(self, alignment: AlignmentResult) -> None:
        if alignment.manual_placements:
            self._previous = alignment

    def _show_stopped(self) -> None:
        self._show_banner(t("stitch.stopped", step=self._step_name()), False)
        self.status_message.emit(t("stitch.status_stopped"))

    def _step_name(self) -> str:
        step = self.state.step_now or self._last_step()
        return t(_STEP_KEYS[step]) if step else t(_STEP_KEYS["read"])

    def _last_step(self) -> str | None:
        done = [s for s in live.STEPS if self.state.steps[s].status != "todo"]
        return done[-1] if done else None

    # --- placement manuel --------------------------------------------------------------------

    def place_manually(self, group: live.PlacementGroup) -> None:
        """`Place manually` : arrête le calcul s'il tourne, puis la vue se déplace à la souris."""
        if self.state.alignment is None:
            return
        self._placing = group
        if self.mode == RUNNING:
            self._after_stop = "place"
            self.mode = STOPPING
            self._runner.cancel()
            self._refresh_bar()
        elif self.mode in (STOPPED, FAILED, DONE):
            self._enter_placing(group)

    def leave_out(self, group: live.PlacementGroup) -> None:
        for view_id in group.views:
            self.state.left_out.add(view_id)
            self.state.aside[view_id] = ("left_out", "")
        self._refresh_strip()

    def _enter_placing(self, group: live.PlacementGroup) -> None:
        alignment = self.state.alignment
        if alignment is None or self._request is None:
            return
        self.mode = PLACING
        extent = alignment.extent
        width = extent.width if extent is not None else 1000
        height = extent.height if extent is not None else 1000
        view = self.state.views.get(group.views[0])
        margin = (view.width if view is not None else 1000) * 1.3
        self.mosaic.set_fixed_bounds(QRectF(0, 0, width + margin, height))
        for view_id in group.views:
            source = self.state.views.get(view_id)
            if source is not None:
                self.mosaic.add_tile(
                    view_id, self._images.get(view_id), source.width, source.height
                )
        if not self.mosaic.has_backdrop():
            self.mosaic.set_tiles_visible(True)
        self.mosaic.place({v.view_id: v.center for v in alignment.views}, animate=False)
        self.mosaic.begin_group_drag(list(group.views), (width + margin * 0.45, height / 2))
        self._show_hint(t("stitch.placing_hint"))
        self._hide_banner()
        self._refresh_all()

    def _leave_placing(self) -> None:
        self.mosaic.end_group_drag()
        self._hide_hint()
        if self._placing is not None:
            for view_id in self._placing.views:
                self.mosaic.remove_tile(view_id)
        self._placing = None
        self.mode = STOPPED
        self._refresh_all()

    def _commit_placing(self) -> None:
        group, request = self._placing, self._request
        if group is None or request is None or self.state.alignment is None:
            return
        centers = self.mosaic.group_centers()
        previous = self.state.alignment
        self._leave_placing()
        self._previous = previous
        manual = {v: centers[v] for v in group.views if v in centers}
        self._hide_hint()
        self.start(request, manual=manual)

    # --- affichage ---------------------------------------------------------------------------

    def _refresh_all(self) -> None:
        for refresh in (
            self._refresh_bar,
            self._refresh_steps,
            self._refresh_facts,
            self._refresh_title,
            self._refresh_strip,
        ):
            try:
                refresh()
            except Exception as exc:  # noqa: BLE001 - un affichage en échec ne doit pas arrêter le calcul
                get_logger().exception("stitching progress: %s failed", refresh.__name__)
                self._journal_display_failure(refresh.__name__.lstrip("_"), exc)

    def _journal(self, action: str, level: str, details: dict[str, object]) -> None:
        """Ligne `STITCH` du journal du dossier de travail, sans jamais lever (appel de slot)."""
        if self._request is None:
            return
        try:
            Journal(self._request.work / "LOGS").log(
                "STITCH",
                action,
                level=level,  # type: ignore[arg-type]
                result="error" if level == "error" else "ok",
                details=details,
            )
        except Exception:  # noqa: BLE001 - le journal ne doit pas aggraver une panne d'affichage
            get_logger().exception("cannot journal %s", action)

    def _journal_display_failure(self, slot: str, exc: BaseException) -> None:
        """`display_failed` : une fois par couple (slot, erreur) et par calcul, sinon un
        affichage défaillant écrirait vingt lignes par seconde."""
        message = f"{type(exc).__name__}: {exc}"
        key = (slot, message)
        if key in self._failures_logged:
            return
        self._failures_logged.add(key)
        self._journal(
            "display_failed",
            "error",
            {"slot": slot, "error": message, "stage": self.state.stage, "mode": self.mode},
        )

    def _show_hint(self, text: str) -> None:
        self.hint.setText(text)
        self.hint.adjustSize()
        self.hint.move(24, self.mosaic.viewport().height() - self.hint.height() - 20)
        self.hint.show()

    def _hide_hint(self) -> None:
        self.hint.hide()

    def _show_banner(self, text: str, critical: bool) -> None:
        self.banner_label.setText(text)
        self.banner.setProperty("role", "critical-banner" if critical else "warning-bar")
        self.banner.style().unpolish(self.banner)
        self.banner.style().polish(self.banner)
        self.banner_button.setVisible(self.mode in (STOPPED, FAILED))
        self.banner.show()

    def _hide_banner(self) -> None:
        self.banner.hide()

    def _refresh_bar(self) -> None:
        mode, state = self.mode, self.state
        running = mode in (RUNNING, STOPPING)
        placing = mode == PLACING
        self.bar.setVisible(running)
        self.eta_label.setVisible(running)
        self.cancel_button.setVisible(running or placing)
        self.primary_button.setVisible(placing)
        if placing:
            self.primary_button.setText(f"{t('stitch.place')}  {display_key('Enter')}")
        else:
            self.primary_button.setText(f"{t('stitch.resume')}  {display_key('Enter')}")
        self.cancel_button.setEnabled(mode != STOPPING)
        self.bar_row.setVisible(running or placing)
        if mode == STOPPING:
            self.bar_label.setText(t("stitch.stopping"))
            self.eta_label.setText("")
            return
        if not running:
            self.bar_label.setText("")
            return
        step = state.step_now
        self.bar_label.setText(t(_STEP_KEYS[step]) if step else t("stitch.starting"))
        progress = state.progress
        self.bar.setValue(int((progress or 0.0) * 1000))
        self.eta_label.setText(
            t("stitch.eta", time=format_duration(state.eta_s)) if state.eta_s is not None else ""
        )
        self._set_percent(int(round((progress or 0.0) * 100)))

    def _set_percent(self, percent: int) -> None:
        if percent != self._last_percent:
            self._last_percent = percent
            self.progress_changed.emit(percent)

    def _refresh_title(self) -> None:
        state = self.state
        total = len(state.views)
        kept = state.kept_count()
        if not total:
            self.title_label.setText("")
        elif kept is not None and kept != total:
            self.title_label.setText(t("stitch.title", kept=kept, total=total))
        else:
            self.title_label.setText(t("stitch.title_total", total=total))

    def _refresh_steps(self) -> None:
        state = self.state
        for step, row in self._rows.items():
            info = state.steps[step]
            now, done = info.status == "now", info.status == "done"
            color = ACCENT_OK if done else (ACCENT if now else TEXT_SECONDARY)
            row.dot.setStyleSheet(
                f"background-color: {color if done else 'transparent'};"
                f"border: 2px solid {color}; border-radius: 5px;"
            )
            row.name.setProperty("role", "" if info.status != "todo" else "secondary")
            row.name.style().unpolish(row.name)
            row.name.style().polish(row.name)
            row.detail.setText(self._detail(step, info))
            row.time.setText(_exact(info.seconds) if done and info.seconds >= 1 else "")

    def _detail(self, step: str, info: live.StepInfo) -> str:
        state = self.state
        if info.status == "todo":
            return ""
        parts: list[str] = []
        now = info.status == "now"
        if step == "read":
            count = len(state.views)
            parts.append(
                t("stitch.detail_progress", done=state.done, total=state.total)
                if now and state.total
                else t("stitch.detail_views", count=count)
            )
        elif step == "overlaps":
            parts.append(t("stitch.detail_overlaps", count=len(state.links)))
        elif step == "placing":
            grid = state.grid
            if grid is not None:
                parts.append(t("stitch.detail_grid", rows=grid.rows, cols=grid.cols))
            if state.aside:
                parts.append(t("stitch.detail_aside", count=len(state.aside)))
        elif step == "aligning":
            if state.alignment is not None:
                parts.append(t(f"stitch.model_{state.alignment.model}"))
        elif step == "developing":
            if state.photometry is not None:
                parts.append(t("stitch.detail_balanced"))
            elif now and state.total:
                parts.append(t("stitch.detail_progress", done=state.done, total=state.total))
        elif step == "rendering":
            done, total = state.band
            if total:
                parts.append(t("stitch.detail_bands", done=done, total=total))
        if info.status == "done" and self._reused(step):
            parts.append(t("stitch.reused"))
        return ", ".join(parts)

    def _reused(self, step: str) -> bool:
        cached = self.state.cached
        if step == "read":
            return cached.get("inventory", 0) > 0 and cached.get("read", 0) > 0
        if step == "overlaps":
            return cached.get("match", 0) > 0
        if step == "aligning":
            alignment = self.state.alignment
            return alignment is not None and alignment.stats.reused
        return False

    def _refresh_facts(self) -> None:
        while self._facts.count():
            item = self._facts.takeAt(0)
            if item.widget() is not None:
                _discard(item.widget())
        state = self.state
        rows: list[tuple[str, str, str, str]] = []  # légende, valeur, rôle, détail
        grid = state.grid
        declared = self._request.declared if self._request is not None else None
        if grid is not None:
            order = t(f"stitch.order_{grid.pattern}")
            rows.append(
                (
                    t("stitch.fact_grid"),
                    t("stitch.grid_value", rows=grid.rows, cols=grid.cols, order=order),
                    "",
                    "",
                )
            )
            if declared is not None and not live.grids_agree(
                (declared.rows, declared.cols, declared.pattern), grid
            ):
                rows.append(
                    (
                        t("stitch.fact_declared"),
                        t(
                            "stitch.grid_value",
                            rows=declared.rows,
                            cols=declared.cols,
                            order=t(f"stitch.order_{declared.pattern}"),
                        ),
                        "warning",
                        "",
                    )
                )
        if state.links:
            rows.append(
                (
                    t("stitch.fact_overlaps"),
                    t("stitch.overlaps_value", count=len(state.links)),
                    "",
                    "",
                )
            )
        alignment = state.alignment
        if alignment is not None:
            word = fit_word(alignment.rms_px, self._settings.align_params)  # type: ignore[arg-type]
            rows.append(
                (
                    t("stitch.fact_model"),
                    f"{t(f'stitch.model_{alignment.model}')} · {word}",
                    "",
                    t("stitch.fit_px", rms=format_number(alignment.rms_px, ".2f")),
                )
            )
        size = self._size_text()
        if size:
            rows.append((t("stitch.fact_size"), size, "", ""))
        for index, (caption, value, role, small) in enumerate(rows):
            cap = QLabel(caption)
            cap.setProperty("role", "secondary")
            val = QLabel(value)
            val.setWordWrap(True)
            if role:
                _set_role(val, role)
            val.setAlignment(Qt.AlignmentFlag.AlignRight)
            self._facts.addWidget(cap, index, 0, alignment=Qt.AlignmentFlag.AlignTop)
            if small:
                box = QVBoxLayout()
                box.setSpacing(0)
                box.setContentsMargins(0, 0, 0, 0)
                box.addWidget(val)
                note = QLabel(small)
                note.setProperty("role", "secondary")
                note.setAlignment(Qt.AlignmentFlag.AlignRight)
                box.addWidget(note)
                self._facts.addLayout(box, index, 1)
            else:
                self._facts.addWidget(val, index, 1)
        self._facts_box.setVisible(bool(rows))

    def _size_text(self) -> str:
        alignment = self.state.alignment
        if alignment is not None and alignment.extent is not None:
            return t(
                "stitch.size_value",
                mpx=_mpx_value(alignment.extent.width, alignment.extent.height),
            )
        return ""

    def _refresh_strip(self) -> None:
        layout = self._strip_layout
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                _discard(item.widget())
            elif item.layout() is not None:
                _clear(item.layout())
        state = self.state
        groups = state.placement_groups()
        by_reason: dict[str, list[str]] = {}
        for view_id, (word, _detail) in sorted(state.aside.items()):
            by_reason.setdefault(word, []).append(view_id)
        pending = {v for g in groups for v in g.views}
        for word, ids in by_reason.items():
            ids = [v for v in ids if v not in pending]
            if ids:
                layout.addWidget(self._strip_group(ids, t(f"stitch.aside_{word}"), None))
        for group in groups:
            reason = _REASON_KEYS.get(group.reason.value, "stitch.unplaced_not_requested")
            layout.addWidget(self._strip_group(list(group.views), t(reason), group, warning=True))
        layout.addStretch(1)
        self.strip.setVisible(layout.count() > 1)

    def _strip_group(
        self,
        ids: list[str],
        reason: str,
        group: live.PlacementGroup | None,
        *,
        warning: bool = False,
    ) -> QWidget:
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        thumbs = QGridLayout()
        thumbs.setSpacing(4)
        thumbs.setAlignment(Qt.AlignmentFlag.AlignLeft)
        for index, view_id in enumerate(ids[:12]):
            label = QLabel()
            label.setFixedSize(*STRIP_THUMB)
            label.setPixmap(self._thumb(view_id))
            thumbs.addWidget(label, index // 4, index % 4)
        col.addLayout(thumbs)
        shorts = sorted(_label(v) for v in ids)
        text = (
            ", ".join(shorts)
            if len(shorts) <= 2
            else t("stitch.range", first=shorts[0], last=shorts[-1])
        )
        col.addWidget(QLabel(text))
        why = QLabel(reason)
        why.setWordWrap(True)
        _set_role(why, "warning" if warning else "secondary")
        col.addWidget(why)
        if group is not None and group.placeable:
            place = QPushButton(t("stitch.place_manually"))
            place.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            place.clicked.connect(lambda _=False, g=group: self.place_manually(g))
            leave = QPushButton(t("stitch.leave_out"))
            leave.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            leave.clicked.connect(lambda _=False, g=group: self.leave_out(g))
            for button in (place, leave):
                button.setProperty("role", "compact")
                col.addWidget(button)
        return box

    def _thumb(self, view_id: str) -> QPixmap:
        cached = self._thumbs.get(view_id)
        if cached is not None:
            return cached
        image = self._images.get(view_id)
        pixmap = QPixmap(*STRIP_THUMB)
        pixmap.fill(QColor(BORDER))
        if image is not None:
            pixmap = QPixmap.fromImage(
                image.scaled(
                    *STRIP_THUMB,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        self._thumbs[view_id] = pixmap
        return pixmap


def _discard(widget: QWidget) -> None:
    """Retire un widget tout de suite (sinon il reste dessiné jusqu'au prochain tour)."""
    widget.hide()
    widget.setParent(None)
    widget.deleteLater()


def _clear(layout) -> None:  # noqa: ANN001
    while layout.count():
        item = layout.takeAt(0)
        if item.widget() is not None:
            _discard(item.widget())
        elif item.layout() is not None:
            _clear(item.layout())


def _alpha(color: str, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(alpha)
    return c


def _label(view_id: str) -> str:
    """Numéro de la vue s'il en a un (`DSC_6018` -> `6018`), sinon son nom."""
    short = _short_id(view_id)
    return short if len(short) >= 3 else view_id


def _first_line(text: str) -> str:
    return text.splitlines()[0] if text else ""
