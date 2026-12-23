"""Étape Image de l'outil Stitching : cadrage de l'assemblage, informations, enregistrement.

La visionneuse par tuiles et le composant de cadrage sont génériques (`gui/widgets/`) ; cette
étape y ajoute ce qui est propre à l'assemblage : bords (`Crop` ou `Keep edges`), verdict
d'alignement et coutures cliquables, calque des coutures, et l'enregistrement de l'image cadrée
(`stitching.export`) hors du fil de l'interface.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRectF, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QKeySequence, QPen, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QGraphicsRectItem,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from scanassistant.core.longtask import Cancelled, CancelToken
from scanassistant.gui.theme import (
    ACCENT,
    ACCENT_CRITICAL,
    ACCENT_OK,
    ACCENT_WARNING,
    BORDER,
    PREVIEW_BACKGROUND,
)
from scanassistant.gui.widgets.decimal_input import DecimalSpinBox
from scanassistant.gui.widgets.framing import FramingController, FramingStyle
from scanassistant.gui.widgets.tiled_image_view import TiledImageView, ViewerStyle
from scanassistant.gui.widgets.toggle_switch import ToggleSwitch
from scanassistant.i18n import display_key, format_number, t
from scanassistant.imaging.geometry import FrameGeometry
from scanassistant.imaging.tiled_tiff import TiledTiffReader
from scanassistant.journal.journal import Journal
from scanassistant.stitching.align_model import AlignVerdict, Seam
from scanassistant.stitching.export import (
    ExportResult,
    default_output_path,
    export_framed,
    free_output_path,
    output_size,
)
from scanassistant.stitching.opening import StitchedImage
from scanassistant.stitching.seam_overlay import SeamOverlaySource

log = logging.getLogger(__name__)

PANEL_WIDTH = 330
FINE_STEP_DEG = 0.1
MAX_LISTED_SEAMS = 8
CROP = "crop"
KEEP = "keep"
_SEAMS = "seams"
_THIN = "\u202f"  # espace fine insécable


def _grouped(value: int) -> str:
    return f"{value:,}".replace(",", _THIN)


def _mpx_value(width: int, height: int) -> str:
    mpx = width * height / 1e6
    return format_number(mpx, ".0f" if mpx >= 10 else ".1f")


def _megapixels(width: int, height: int) -> str:
    return t("image.megapixels", value=_mpx_value(width, height))


def _set_role(widget: QWidget, role: str, **props: str) -> None:
    widget.setProperty("role", role)
    for key, value in props.items():
        widget.setProperty(key, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def _dot(color: str) -> QLabel:
    dot = QLabel()
    dot.setFixedSize(8, 8)
    dot.setStyleSheet(f"background-color: {color}; border-radius: 4px;")
    return dot


class _SaveSignals(QObject):
    progress = Signal(int, int)
    finished = Signal(object, str, bool)  # ExportResult | None, erreur, annulé


class _SaveTask(QRunnable):
    def __init__(self, signals: _SaveSignals, token: CancelToken, kwargs: dict) -> None:
        super().__init__()
        self.setAutoDelete(False)  # propriétaire : `StitchingImageStep._task`
        self._signals = signals
        self._token = token
        self._kwargs = kwargs

    def run(self) -> None:
        result: ExportResult | None = None
        error, cancelled = "", False
        try:
            result = export_framed(
                **self._kwargs,
                cancel=self._token,
                on_progress=lambda done, total: self._signals.progress.emit(done, total),
            )
        except Cancelled:
            cancelled = True
        except Exception as exc:  # noqa: BLE001 - rapporté dans le panneau, journalisé par export
            error = f"{type(exc).__name__}: {exc}"
            log.exception("framed export failed")
        self._signals.finished.emit(result, error, cancelled)


@dataclass
class StepSettings:
    """Réglages injectés par l'application."""

    rotate_key: str = "V"
    guides_key: str = "G"
    equal_margins: bool = False
    on_equal_margins: object = None  # Callable[[bool], None] | None
    views_folder: str = ""
    """Dernier dossier de vues choisi : départ du sélecteur de dossier."""
    on_views_folder: object = None  # Callable[[str], None] | None
    analysis_params: object = None  # AnalysisParams | None : tests et réglages avancés
    align_params: object = None  # AlignParams | None
    render_params: object = None  # RenderParams | None


class StitchingImageStep(QWidget):
    status_message = Signal(str)

    def __init__(self, settings: StepSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings or StepSettings()
        self._stitched: StitchedImage | None = None
        self._reader: TiledTiffReader | None = None
        self._mode = CROP
        self._frames: dict[str, FrameGeometry] = {}
        self._canvas = (0, 0)
        self._highlight: QGraphicsRectItem | None = None
        self._token: CancelToken | None = None
        self._task: _SaveTask | None = None
        self._journal: Journal | None = None
        self._closed = False
        self._saving = False
        self._pending_target: Path | None = None
        self._suggested = Path()
        self._save_target = Path()
        self.seam_links: list[QPushButton] = []
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._save_signals = _SaveSignals(self)
        self._save_signals.progress.connect(self._on_save_progress)
        self._save_signals.finished.connect(self._on_save_finished)

        self.viewer = TiledImageView(style=ViewerStyle(QColor(PREVIEW_BACKGROUND), QColor(BORDER)))
        self.viewer.load_failed.connect(
            lambda error: self.status_message.emit(t("image.tile_error", error=error))
        )
        self.framing = FramingController(
            self.viewer,
            style=FramingStyle(frame=QColor(ACCENT), line=QColor(ACCENT_WARNING)),
            angle_label=self._line_label,
        )
        self.framing.frame_changed.connect(self._on_frame_changed)
        self.framing.orientation_changed.connect(self._refresh_orientation)

        self._hint = QLabel(t("image.hint"), self.viewer.viewport())
        self._hint.setProperty("role", "hint-overlay")
        self._hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._hint.adjustSize()
        self.viewer.viewport().installEventFilter(self)

        self.toolbar = self._build_toolbar()
        self.panel = self._build_panel()

        self.report_page = self._build_report_page()
        self.stack = QStackedWidget()
        self.stack.addWidget(self.viewer)
        self.stack.addWidget(self.report_page)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.stack, stretch=1)
        layout.addWidget(self.panel)
        self._build_shortcuts()
        self._set_open(False)

    # --- construction ----------------------------------------------------------------------

    def _build_toolbar(self) -> QWidget:
        bar = QWidget()
        bar.setProperty("role", "step-toolbar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.seams_label = QLabel(t("image.layer_seams"))
        self.seams_label.setProperty("role", "secondary")
        self.seams_toggle = ToggleSwitch()
        self.seams_toggle.toggled.connect(lambda on: self.viewer.set_layer_visible(_SEAMS, on))
        self.fit_button = QPushButton(f"{t('image.fit')}  F")
        self.fit_button.clicked.connect(self.viewer.fit)
        self.zoom_100_button = QPushButton(f"{t('image.zoom_100')}  1")
        self.zoom_100_button.clicked.connect(self.viewer.zoom_100)
        for button in (self.fit_button, self.zoom_100_button):
            _set_role(button, "header-link")
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        row.addWidget(self.seams_label)
        row.addWidget(self.seams_toggle)
        row.addSpacing(8)
        row.addWidget(self.fit_button)
        row.addWidget(self.zoom_100_button)
        return bar

    def _section(self) -> tuple[QWidget, QVBoxLayout]:
        section = QWidget()
        section.setProperty("role", "panel-section")
        section.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(8)
        return section, layout

    def _segmented(self, labels: list[str]) -> tuple[QWidget, QButtonGroup, list[QPushButton]]:
        frame = QWidget()
        frame.setProperty("role", "segmented")
        frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(frame)
        row.setContentsMargins(1, 1, 1, 1)
        row.setSpacing(0)
        group = QButtonGroup(frame)
        group.setExclusive(True)
        buttons = []
        for text in labels:
            button = QPushButton(text)
            button.setCheckable(True)
            button.setProperty("role", "segment")
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            group.addButton(button)
            row.addWidget(button, stretch=1)
            buttons.append(button)
        return frame, group, buttons

    def _build_report_page(self) -> QWidget:
        """Fiche de traitement lue dans l'étape même, à la place de l'image."""
        page = QWidget()
        page.setProperty("role", "report-page")
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        bar = QWidget()
        bar.setProperty("role", "report-bar")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(bar)
        row.setContentsMargins(24, 10, 16, 10)
        self.report_title = QLabel()
        self.report_title.setProperty("role", "secondary")
        self.report_back = QPushButton(f"{t('image.report_back')}  {display_key('Esc')}")
        self.report_back.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.report_back.clicked.connect(self.hide_report)
        row.addWidget(self.report_title, stretch=1)
        row.addWidget(self.report_back)
        self.report_view = QTextBrowser()
        self.report_view.setProperty("role", "report-view")
        self.report_view.setOpenLinks(False)
        outer.addWidget(bar)
        outer.addWidget(self.report_view, stretch=1)
        return page

    def _build_panel(self) -> QWidget:
        panel = QWidget()
        panel.setProperty("role", "info-panel")
        panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        panel.setFixedWidth(PANEL_WIDTH)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(22, 20, 22, 20)
        outer.setSpacing(14)

        # Taille
        size = QVBoxLayout()
        size.setSpacing(4)
        self.size_mpx = QLabel()
        self.size_mpx.setProperty("role", "metric")
        self.size_px = QLabel()
        self.size_px.setProperty("role", "secondary")
        self.size_real = QLabel()
        self.size_real.setProperty("role", "secondary")
        self.views_label = QLabel()
        self.views_label.setProperty("role", "secondary")
        for label in (self.size_mpx, self.size_px, self.size_real, self.views_label):
            size.addWidget(label)
        outer.addLayout(size)

        # Orientation et repères
        orient, ol = self._section()
        ol.addWidget(self._caption(t("image.rotate"), fixed=False))
        rotate_row = QHBoxLayout()
        rotate_row.setSpacing(8)
        key = self._settings.rotate_key
        self.rotate_left = QPushButton(f"{t('image.rotate_left')}  {display_key(f'Shift+{key}')}")
        self.rotate_right = QPushButton(f"{t('image.rotate_right')}  {display_key(key)}")
        for button, direction in ((self.rotate_left, -1), (self.rotate_right, 1)):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setProperty("role", "compact")
            button.clicked.connect(lambda _=False, d=direction: self.rotate_quarter(d))
            rotate_row.addWidget(button, stretch=1)
        ol.addLayout(rotate_row)

        straighten_row = QHBoxLayout()
        straighten_row.setSpacing(8)
        straighten_row.addWidget(self._caption(t("image.straighten")))
        self.angle_spin = DecimalSpinBox()
        self.angle_spin.setRange(-45.0, 45.0)
        self.angle_spin.setDecimals(2)
        self.angle_spin.setSingleStep(FINE_STEP_DEG)
        self.angle_spin.setSuffix("°")
        self.angle_spin.setKeyboardTracking(False)
        self.angle_spin.valueChanged.connect(self._on_angle_edited)
        straighten_row.addWidget(self.angle_spin, stretch=1)
        ol.addLayout(straighten_row)

        grid_row = QHBoxLayout()
        grid_row.setSpacing(8)
        grid_row.addWidget(self._caption(t("image.grid")))
        frame, self._grid_group, self._grid_buttons = self._segmented(
            [t("image.grid_none"), t("image.grid_5"), t("image.grid_10")]
        )
        for button, divisions in zip(self._grid_buttons, (0, 5, 10), strict=True):
            button.clicked.connect(lambda _=False, n=divisions: self.set_grid(n))
        self._grid_buttons[0].setChecked(True)
        grid_row.addWidget(frame, stretch=1)
        ol.addLayout(grid_row)

        margins_row = QHBoxLayout()
        margins_row.setSpacing(8)
        self.equal_margins = QCheckBox(t("image.equal_margins"))
        self.equal_margins.setChecked(self._settings.equal_margins)
        self.equal_margins.toggled.connect(self._on_equal_margins)
        self.margin_label = QLabel(t("image.margin_off"))
        self.margin_label.setProperty("role", "secondary")
        margins_row.addWidget(self.equal_margins)
        margins_row.addStretch(1)
        margins_row.addWidget(self.margin_label)
        ol.addLayout(margins_row)
        outer.addWidget(orient)

        # Bords
        edges, el = self._section()
        el.addWidget(self._caption(t("image.edges")))
        frame, self._edge_group, self._edge_buttons = self._segmented(["", ""])
        self.edge_crop, self.edge_keep = self._edge_buttons
        self.edge_crop.clicked.connect(lambda: self.set_mode(CROP))
        self.edge_keep.clicked.connect(lambda: self.set_mode(KEEP))
        self.edge_crop.setChecked(True)
        el.addWidget(frame)
        outer.addWidget(edges)

        # Alignement, coutures, mise au point
        self.quality = QWidget()
        self.quality.setProperty("role", "panel-section")
        self.quality.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._quality_layout = QVBoxLayout(self.quality)
        self._quality_layout.setContentsMargins(0, 14, 0, 0)
        self._quality_layout.setSpacing(8)
        outer.addWidget(self.quality)

        outer.addStretch(1)

        # Enregistrement
        self.save_box = QWidget()
        self.save_box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        save_layout = QVBoxLayout(self.save_box)
        save_layout.setContentsMargins(0, 0, 0, 0)
        save_layout.setSpacing(8)
        self.save_status = QLabel()
        self.save_status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setProperty("role", "step-progress")
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.confirm_row = QWidget()
        confirm = QHBoxLayout(self.confirm_row)
        confirm.setContentsMargins(0, 0, 0, 0)
        confirm.setSpacing(8)
        self.save_as_button = QPushButton()
        self.save_as_button.setProperty("role", "primary-action")
        self.save_as_button.clicked.connect(self._confirm_save_as)
        self.replace_button = QPushButton(t("image.replace"))
        self.replace_button.clicked.connect(self._confirm_replace)
        confirm.addWidget(self.save_as_button, stretch=1)
        confirm.addWidget(self.replace_button)
        self.cancel_button = QPushButton(f"{t('image.cancel')}  {display_key('Esc')}")
        self.cancel_button.clicked.connect(self.cancel)
        for widget in (self.save_status, self.progress, self.confirm_row, self.cancel_button):
            save_layout.addWidget(widget)
        outer.addWidget(self.save_box)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.report_button = QPushButton(t("image.report"))
        self.report_button.clicked.connect(self.toggle_report)
        self.save_button = QPushButton(f"{t('image.save')}  {display_key('Ctrl+S')}")
        self.save_button.setProperty("role", "primary-action")
        self.save_button.clicked.connect(self.request_save)
        for button in (self.report_button, self.save_button):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            buttons.addWidget(button, stretch=1)
        outer.addLayout(buttons)
        self._hide_save_box()
        return panel

    def _caption(self, text: str, *, fixed: bool = True) -> QLabel:
        label = QLabel(text)
        label.setProperty("role", "secondary")
        if fixed:
            label.setFixedWidth(76)
        return label

    def _build_shortcuts(self) -> None:
        key = self._settings.rotate_key
        bindings = [
            ("F", self.viewer.fit),
            ("1", self.viewer.zoom_100),
            (key, lambda: self.rotate_quarter(1)),
            (f"Shift+{key}", lambda: self.rotate_quarter(-1)),
            (self._settings.guides_key, self.cycle_grid),
            ("Ctrl+Right", lambda: self.nudge_angle(FINE_STEP_DEG)),
            ("Ctrl+Left", lambda: self.nudge_angle(-FINE_STEP_DEG)),
            ("Ctrl+Shift+Right", lambda: self.nudge_angle(10 * FINE_STEP_DEG)),
            ("Ctrl+Shift+Left", lambda: self.nudge_angle(-10 * FINE_STEP_DEG)),
            ("Ctrl+S", self.request_save),
            ("Escape", self.cancel),
        ]
        self._shortcuts = []
        self._image_shortcuts = []  # inactifs tant que la fiche remplace l'image
        for sequence, slot in bindings:
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(slot)
            self._shortcuts.append(shortcut)
            if sequence not in ("Ctrl+S", "Escape"):
                self._image_shortcuts.append(shortcut)

    # --- ouverture ---------------------------------------------------------------------------

    @property
    def stitched(self) -> StitchedImage | None:
        return self._stitched

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def is_saving(self) -> bool:
        return self._saving

    def open_image(self, stitched: StitchedImage) -> None:
        """Affiche `stitched`. Lève `ValueError` (TIFF non tuilé) ou `OSError` sans rien changer."""
        reader = TiledTiffReader(stitched.master)
        self.viewer.dispose()
        old, self._reader = self._reader, reader
        self._stitched = stitched
        self.viewer.set_source(reader)
        if old is not None:
            old.close()
        self._canvas = (reader.levels[0].width, reader.levels[0].height)
        joints = stitched.joints_path
        has_seams = False
        if joints is not None:
            try:
                self.viewer.add_layer(_SEAMS, SeamOverlaySource(TiledTiffReader(joints)))
                has_seams = True
            except (OSError, ValueError):
                log.exception("seam map unreadable: %s", joints)
        self.hide_report()
        self.report_button.setVisible(stitched.report_path is not None)
        self.seams_label.setVisible(has_seams)
        self.seams_toggle.setVisible(has_seams)
        self.seams_toggle.setChecked(False)
        if self._highlight is not None:
            self._highlight.setVisible(False)
        self._set_open(True)
        self._hide_save_box()

        w, h = self._canvas
        canvas = FrameGeometry(0, 0, w, h)
        crop = canvas
        if stitched.full_rect is not None:
            x, y, fw, fh = stitched.full_rect
            crop = FrameGeometry(x, y, fw, fh)
        self._frames = {CROP: crop, KEEP: canvas}
        self.framing.set_frame(None)  # angle remis à zéro
        self.framing.set_quarter_turns(0)
        self.framing.set_equal_margins(self.equal_margins.isChecked())
        self._mode = CROP
        self.edge_crop.setChecked(True)
        self._apply_mode()
        self.viewer.fit()
        self._rebuild_quality()
        self._refresh_info()

    def _set_open(self, is_open: bool) -> None:
        self.panel.setEnabled(is_open)
        self.toolbar.setEnabled(is_open)
        self._hint.setVisible(is_open)
        if not is_open:
            self.report_button.setVisible(False)

    # --- fiche de traitement -----------------------------------------------------------------

    @property
    def is_report_open(self) -> bool:
        return self.stack.currentWidget() is self.report_page

    def toggle_report(self) -> None:
        if self.is_report_open:
            self.hide_report()
        else:
            self.show_report()

    def show_report(self) -> bool:
        """Affiche la fiche à la place de l'image. Faux (message dans la barre d'état) si elle
        n'existe plus ou n'est pas lisible : l'image reste affichée."""
        path = self._stitched.report_path if self._stitched is not None else None
        if path is None:
            return False
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            log.exception("report unreadable: %s", path)
            self.status_message.emit(t("image.report_error", error=exc))
            return False
        self.report_view.setMarkdown(text)
        self.report_view.moveCursor(self.report_view.textCursor().MoveOperation.Start)
        self.report_title.setText(t("image.report_title", name=path.name))
        self.stack.setCurrentWidget(self.report_page)
        self.report_button.setText(t("image.report_back"))
        for shortcut in self._image_shortcuts:
            shortcut.setEnabled(False)
        return True

    def hide_report(self) -> None:
        self.stack.setCurrentWidget(self.viewer)
        self.report_button.setText(t("image.report"))
        for shortcut in self._image_shortcuts:
            shortcut.setEnabled(True)

    # --- bords et cadre ----------------------------------------------------------------------

    def set_mode(self, mode: str) -> None:
        """`crop` : plus grand rectangle couvert, cadre borné par lui ; `keep` : image entière."""
        if self._stitched is None or mode == self._mode:
            return
        current = self.framing.frame
        if current is not None:
            self._frames[self._mode] = current
        self._mode = mode
        (self.edge_crop if mode == CROP else self.edge_keep).setChecked(True)
        self._apply_mode()
        self._refresh_info()

    def _crop_limit(self) -> tuple[float, float, float, float]:
        stitched = self._stitched
        if stitched is not None and stitched.full_rect is not None:
            return stitched.full_rect
        return (0.0, 0.0, float(self._canvas[0]), float(self._canvas[1]))

    def _apply_mode(self) -> None:
        angle = self.framing.angle_deg
        frame = replace(self._frames[self._mode], angle_deg=angle)
        self.framing.set_limit(self._crop_limit() if self._mode == CROP else None)
        self.framing.set_frame(frame)

    def _on_frame_changed(self, frame: object) -> None:
        if isinstance(frame, FrameGeometry):
            self._frames[self._mode] = frame
        self._refresh_info()

    def _on_equal_margins(self, enabled: bool) -> None:
        self.framing.set_equal_margins(enabled)
        callback = self._settings.on_equal_margins
        if callable(callback):
            callback(enabled)
        self._refresh_info()

    # --- orientation et repères --------------------------------------------------------------

    def rotate_quarter(self, direction: int = 1) -> None:
        if self._stitched is None:
            return
        self.framing.rotate_quarter(direction)

    def nudge_angle(self, delta: float) -> None:
        if self._stitched is None:
            return
        self.framing.nudge_angle(delta)

    def set_grid(self, divisions: int) -> None:
        self.framing.set_grid(divisions)
        index = {0: 0, 5: 1, 10: 2}.get(divisions, 0)
        self._grid_buttons[index].setChecked(True)

    def cycle_grid(self) -> None:
        order = [0, 5, 10]
        self.set_grid(order[(order.index(self.framing.grid) + 1) % len(order)])

    def _on_angle_edited(self, value: float) -> None:
        if self._stitched is not None and abs(value - self.framing.angle_deg) > 1e-9:
            self.framing.set_angle(value)

    def _refresh_orientation(self) -> None:
        self.angle_spin.blockSignals(True)
        self.angle_spin.setValue(self.framing.angle_deg)
        self.angle_spin.blockSignals(False)
        self._refresh_info()

    def _line_label(self, angle: float, axis: str) -> str:
        key = "image.line_horizontal" if axis == "horizontal" else "image.line_vertical"
        return t(key, angle=f"{format_number(angle, '+.2f')}°")

    # --- informations ------------------------------------------------------------------------

    def _refresh_info(self) -> None:
        stitched = self._stitched
        frame = self.framing.frame
        if stitched is None or frame is None:
            return
        quarters = self.framing.quarter_turns
        w, h = output_size(frame, quarters)
        self.size_mpx.setText(_megapixels(w, h))
        self.size_px.setText(t("image.pixels", width=_grouped(w), height=_grouped(h)))
        ppm = self._px_per_mm()
        if ppm:
            wmm, hmm = w / ppm, h / ppm
            if min(wmm, hmm) >= 100:
                text = t(
                    "image.real_size_cm",
                    width=format_number(wmm / 10, ".1f"),
                    height=format_number(hmm / 10, ".1f"),
                )
            else:
                text = t("image.real_size_mm", width=f"{wmm:.0f}", height=f"{hmm:.0f}")
            self.size_real.setText(text)
        self.size_real.setVisible(bool(ppm))
        count = stitched.views_stitched
        if count is not None:
            aside = stitched.views_set_aside
            self.views_label.setText(
                t("image.views_stitched_aside", count=count, aside=aside)
                if aside
                else t("image.views_stitched", count=count)
            )
        self.views_label.setVisible(count is not None)

        other = KEEP if self._mode == CROP else CROP
        other_frame = replace(self._frames.get(other, frame), angle_deg=frame.angle_deg)
        sizes = {self._mode: (w, h), other: output_size(other_frame, quarters)}
        for mode, button, name in (
            (CROP, self.edge_crop, t("image.edges_crop")),
            (KEEP, self.edge_keep, t("image.edges_keep")),
        ):
            button.setText(f"{name}\n{_megapixels(*sizes[mode])}")

        margin = self.framing.margin
        if margin is None:
            self.margin_label.setText(t("image.margin_off"))
        else:
            px = round(margin)
            self.margin_label.setText(
                t("image.margin_px_mm", px=_grouped(px), mm=format_number(px / ppm, ".1f"))
                if ppm
                else t("image.margin_px", px=_grouped(px))
            )

    def _px_per_mm(self) -> float | None:
        if self._reader is not None and self._reader.px_per_mm:
            return self._reader.px_per_mm
        return self._stitched.px_per_mm if self._stitched is not None else None

    def _rebuild_quality(self) -> None:
        layout = self._quality_layout
        self.seam_links = []
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())
        stitched = self._stitched
        alignment = stitched.alignment if stitched is not None else None
        note = stitched.focus_note if stitched is not None else None
        self.quality.setVisible(alignment is not None or bool(note))
        if alignment is not None:
            seams = sorted(alignment.seams, key=lambda s: s.rms_px, reverse=True)
            if alignment.verdict is AlignVerdict.GOOD and not seams:
                layout.addLayout(self._status_row(ACCENT_OK, t("image.alignment_good")))
            else:
                bad = alignment.verdict is AlignVerdict.BAD
                color = ACCENT_CRITICAL if bad else ACCENT_WARNING
                if seams:
                    text = (
                        t("image.seams_one")
                        if len(seams) == 1
                        else t("image.seams_many", count=len(seams))
                    )
                else:
                    text = t("image.alignment_poor" if bad else "image.alignment_check")
                layout.addLayout(self._status_row(color, text))
                self.seam_links = []
                links = QVBoxLayout()
                links.setContentsMargins(16, 0, 0, 0)
                links.setSpacing(4)
                for seam in seams[:MAX_LISTED_SEAMS]:
                    link = QPushButton(
                        t("image.seam_link", a=_short_id(seam.view_a), b=_short_id(seam.view_b))
                    )
                    _set_role(link, "link")
                    link.setCursor(Qt.CursorShape.PointingHandCursor)
                    link.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                    link.clicked.connect(lambda _=False, s=seam: self.show_seam(s))
                    links.addWidget(link, alignment=Qt.AlignmentFlag.AlignLeft)
                    self.seam_links.append(link)
                layout.addLayout(links)
        if note:
            layout.addLayout(self._status_row(ACCENT_WARNING, note, wrap=True))

    def _clear_layout(self, layout) -> None:  # noqa: ANN001
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

    def _status_row(self, color: str, text: str, *, wrap: bool = False) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        dot = _dot(color)
        label = QLabel(text)
        label.setWordWrap(wrap)
        row.addWidget(
            dot, alignment=Qt.AlignmentFlag.AlignTop if wrap else Qt.AlignmentFlag.AlignVCenter
        )
        row.addWidget(label, stretch=1)
        return row

    def show_seam(self, seam: Seam) -> None:
        """Centre la visionneuse sur la couture et l'encadre."""
        rect = QRectF(seam.x0, seam.y0, max(seam.x1 - seam.x0, 1.0), max(seam.y1 - seam.y0, 1.0))
        if self._highlight is None:
            self._highlight = QGraphicsRectItem()
            pen = QPen(QColor(ACCENT_WARNING))
            pen.setCosmetic(True)
            pen.setWidthF(2.0)
            self._highlight.setPen(pen)
            self.viewer.add_scene_item(self._highlight, z=900)
        self._highlight.setRect(rect)
        self._highlight.setVisible(True)
        self.viewer.show_rect(rect)

    # --- enregistrement ----------------------------------------------------------------------

    def _hide_save_box(self) -> None:
        self.save_status.hide()
        self.progress.hide()
        self.confirm_row.hide()
        self.cancel_button.hide()
        self._pending_target = None

    def _show_status(self, text: str, role: str = "secondary") -> None:
        self.save_status.setText(text)
        _set_role(self.save_status, role)
        self.save_status.show()

    def request_save(self) -> None:
        """Ctrl+S : écrit `<maître>_framed.tif` ; s'il existe, confirmation dans le panneau."""
        if self._stitched is None or self._saving or self.framing.frame is None:
            return
        target = default_output_path(self._stitched.master)
        if target.exists():
            suggested = free_output_path(target)
            self._hide_save_box()
            self._pending_target = target
            self._show_status(t("image.save_exists", name=target.name), "warning")
            self.save_as_button.setText(t("image.save_as", name=suggested.name))
            self._suggested = suggested
            self.confirm_row.show()
            self.cancel_button.show()
            return
        self._start_save(target, overwrite=False)

    def _confirm_save_as(self) -> None:
        self._start_save(free_output_path(self._suggested), overwrite=False)

    def _confirm_replace(self) -> None:
        if self._pending_target is not None:
            self._start_save(self._pending_target, overwrite=True)

    def _start_save(self, target: Path, *, overwrite: bool) -> None:
        stitched, frame = self._stitched, self.framing.frame
        if stitched is None or frame is None or self._saving:
            return
        self._hide_save_box()
        self._saving = True
        self.save_button.setEnabled(False)
        self._token = CancelToken()
        keep_alpha = self._mode == KEEP
        journal = Journal(stitched.work / "LOGS") if stitched.work is not None else None
        self._journal = journal
        kwargs = {
            "source": stitched.master,
            "out": target,
            "frame": frame,
            "quarter_turns": self.framing.quarter_turns,
            "keep_alpha": keep_alpha,
            "overwrite": overwrite,
            "journal": journal,
        }
        self._save_target = target
        self._show_status(t("image.saving", percent=0))
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_button.show()
        self._task = _SaveTask(self._save_signals, self._token, kwargs)
        self._pool.start(self._task)

    def cancel(self) -> None:
        """Échap : arrête l'enregistrement en cours, ou ferme la demande de confirmation, ou
        ferme la fiche."""
        if self._saving and self._token is not None:
            self._token.cancel()
        elif self.confirm_row.isVisible():
            self._hide_save_box()
        elif self.is_report_open:
            self.hide_report()

    def _on_save_progress(self, done: int, total: int) -> None:
        percent = int(100 * done / max(total, 1))
        self.progress.setValue(percent)
        self._show_status(t("image.saving", percent=percent))

    def _on_save_finished(self, result: object, error: str, cancelled: bool) -> None:
        self._saving = False
        self._token = None
        self.save_button.setEnabled(self._stitched is not None)
        self.progress.hide()
        self.cancel_button.hide()
        if cancelled:
            self._show_status(t("image.save_cancelled"))
            self.status_message.emit(t("image.save_cancelled"))
        elif error:
            message = t("image.save_failed", error=error)
            self._show_status(message, "critical")
            self.status_message.emit(message)
        elif isinstance(result, ExportResult):
            name = Path(result.out_path).name
            self._show_status(t("image.saved", name=name), "ok")
            self.status_message.emit(t("image.saved", name=name))

    def shutdown(self, timeout_ms: int = 15000) -> None:
        """Fermeture : annule l'enregistrement, libère la visionneuse et le lecteur."""
        if self._closed:
            return
        self._closed = True
        target = self._save_target if self._saving or self._task is not None else None
        if self._saving and self._token is not None:
            self._token.cancel()
            name = target.name if target is not None else ""
            log.warning("framed export cancelled by application close: %s", name)
            if self._journal is not None:
                self._journal.log("STITCH", "export_cancelled_on_close", details={"out": name})
        finished = self._pool.waitForDone(timeout_ms)
        if not finished:
            log.error("framed export still running after %d ms at close", timeout_ms)
        elif target is not None:
            target.with_name(target.name + ".tmp").unlink(missing_ok=True)
        self._saving = False
        self.viewer.dispose()
        reader, self._reader = self._reader, None
        if reader is not None:
            reader.close()

    # --- événements --------------------------------------------------------------------------

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self.viewer.viewport() and isinstance(event, QResizeEvent):
            self._hint.move(24, event.size().height() - self._hint.height() - 20)
        return super().eventFilter(obj, event)


def _short_id(view_id: str) -> str:
    """Numéro de la vue : dernier groupe de chiffres de son identifiant (`DSC_6018` -> `6018`)."""
    digits = ""
    for char in reversed(view_id):
        if char.isdigit():
            digits = char + digits
        elif digits:
            break
    return digits or view_id
