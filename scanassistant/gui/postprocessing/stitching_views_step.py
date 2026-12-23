"""Étape Views de l'outil Stitching : dossier de vues, vignettes, réglages, lancement.

Les vignettes viennent des aperçus intégrés aux fichiers, lus par un petit groupe de fils
(`QThreadPool`) : l'interface n'attend jamais un fichier. Rien n'est écrit pendant la lecture.
La grille déclarée est facultative et n'est qu'un indice : le moteur retrouve la grille seul,
l'écran signale l'écart.
"""

from __future__ import annotations

import logging
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from scanassistant.gui.postprocessing.stitching_image_step import (
    PANEL_WIDTH,
    StepSettings,
    _dot,
    _set_role,
    _short_id,
)
from scanassistant.gui.theme import ACCENT_OK, ACCENT_WARNING, BORDER, PREVIEW_BACKGROUND
from scanassistant.gui.widgets.tiled_image_view import tile_to_image
from scanassistant.i18n import display_key, format_number, t
from scanassistant.journal.techlog import get_logger
from scanassistant.stitching import sources
from scanassistant.stitching.job import OutputInsideViews, default_locations
from scanassistant.stitching.model import SettingsGap, ViewSource
from scanassistant.stitching.sheet import DeclaredGrid

log = logging.getLogger(__name__)

ICON_SIZE = QSize(150, 100)
SCAN_THREADS = 3
SUMMARY_DELAY_MS = 120
PATTERNS = ("rows", "serpentine_rows", "columns", "serpentine_columns")
_NOTE_GAPS = {"camera_white_balance", "white_balance_mode"}


@dataclass(frozen=True)
class StitchRequest:
    folder: Path
    out: Path
    work: Path
    views: tuple[ViewSource, ...]
    thumbnails: dict[str, QImage]
    declared: DeclaredGrid | None = None


def format_exposure(seconds: float) -> str:
    if seconds >= 1:
        return f"{format_number(float(seconds), 'g')} s"
    return f"1/{round(1 / seconds)} s"


def summary_line(views: list[ViewSource]) -> str:
    """Réglages les plus fréquents, séparés par ` · ` (boîtier, focale, ouverture, pose, ISO)."""

    def common(values: list) -> object:
        known = [v for v in values if v is not None]
        return Counter(known).most_common(1)[0][0] if known else None

    s = [v.settings for v in views]
    camera, focal = common([x.camera for x in s]), common([x.focal_mm for x in s])
    f_number, exposure = common([x.f_number for x in s]), common([x.exposure_s for x in s])
    iso = common([x.iso for x in s])
    parts = [
        camera,
        None if focal is None else f"{format_number(float(focal), 'g')} mm",
        None if f_number is None else f"f/{format_number(float(f_number), 'g')}",
        None if exposure is None else format_exposure(exposure),
        None if iso is None else f"ISO {iso}",
    ]
    return " · ".join(str(p) for p in parts if p)


def gap_views(gap: SettingsGap) -> tuple[str, ...]:
    """Les vues qui s'écartent du groupe le plus nombreux."""
    return tuple(v for group in gap.groups[1:] for v in group.views)


class _ScanSignals(QObject):
    listed = Signal(int, object)  # génération, [(identifiant, chemin)]
    scanned = Signal(int, str, object, object, str)  # génération, id, QImage, ViewSource, erreur


class _ListTask(QRunnable):
    def __init__(self, signals: _ScanSignals, generation: int, folder: Path) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._signals, self._generation, self._folder = signals, generation, folder

    def run(self) -> None:
        try:
            files = sources.list_view_files(self._folder)
            ids = sources.assign_ids(self._folder, files)
            found = [(ids[f], f) for f in files]
        except Exception:  # noqa: BLE001 - un dossier illisible donne une liste vide
            get_logger().exception("listing %s failed", self._folder)
            found = []
        self._signals.listed.emit(self._generation, found)


class _ScanTask(QRunnable):
    def __init__(
        self,
        signals: _ScanSignals,
        step: StitchingViewsStep,
        generation: int,
        folder: Path,
        view_id: str,
        path: Path,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._signals, self._step, self._generation = signals, step, generation
        self._folder, self._view_id, self._path = folder, view_id, path

    def run(self) -> None:
        if self._step._generation != self._generation:
            return  # dossier changé ou calcul lancé : inutile de lire ce fichier
        image: QImage | None = None
        view: ViewSource | None = None
        error = ""
        try:
            view, thumb = sources.quick_inspect(self._folder, self._path, self._view_id)
            if thumb is not None:
                image = tile_to_image(thumb)
        except Exception as exc:  # noqa: BLE001 - une vue illisible reste dans la liste, signalée
            error = f"{type(exc).__name__}: {exc}"
            get_logger().warning("views scan: %s: %s", self._path.name, error)
        self._signals.scanned.emit(self._generation, self._view_id, image, view, error)


class StitchingViewsStep(QWidget):
    status_message = Signal(str)
    stitch_requested = Signal(object)  # StitchRequest

    def __init__(self, settings: StepSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings or StepSettings()
        self._folder: Path | None = None
        self._out_dir: Path | None = None
        self._generation = 0
        self._expected = 0
        self._done = 0
        self._busy = False
        self._closed = False
        self._views: dict[str, ViewSource] = {}
        self._images: dict[str, QImage] = {}
        self._items: dict[str, QListWidgetItem] = {}
        self._failed: set[str] = set()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(SCAN_THREADS)
        self._signals = _ScanSignals(self)
        self._signals.listed.connect(self._on_listed)
        self._signals.scanned.connect(self._on_scanned)
        self._summary_timer = QTimer(self)
        self._summary_timer.setSingleShot(True)
        self._summary_timer.setInterval(SUMMARY_DELAY_MS)
        self._summary_timer.timeout.connect(self._refresh_summary)
        self.setAcceptDrops(True)

        self.list = QListWidget()
        self.list.setViewMode(QListView.ViewMode.IconMode)
        self.list.setResizeMode(QListView.ResizeMode.Adjust)
        self.list.setMovement(QListView.Movement.Static)
        self.list.setIconSize(ICON_SIZE)
        self.list.setSpacing(8)
        self.list.setUniformItemSizes(True)
        self.list.setWordWrap(False)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setFrameShape(QListWidget.Shape.NoFrame)
        self.list.setStyleSheet(
            f"QListWidget {{ background-color: {PREVIEW_BACKGROUND}; }}"
            f"QListWidget::item:selected {{ background-color: {BORDER}; }}"
        )
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._placeholder = QPixmap(ICON_SIZE)
        self._placeholder.fill(QColor(BORDER))

        self.hint = QLabel(t("views.hint"), self.list.viewport())
        self.hint.setProperty("role", "hint-overlay")
        self.hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hint.adjustSize()

        self.toolbar = self._build_toolbar()
        self.panel = self._build_panel()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.list, stretch=1)
        layout.addWidget(self.panel)
        for sequence in ("Return", "Enter"):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(self.request_stitch)
        self._refresh_summary()

    # --- construction ----------------------------------------------------------------------

    def _build_toolbar(self) -> QWidget:
        bar = QWidget()
        bar.setProperty("role", "step-toolbar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.path_label = QLabel()
        self.path_label.setProperty("role", "secondary")
        self.open_button = QPushButton(t("views.open_folder"))
        self.open_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.open_button.clicked.connect(self.choose_folder)
        row.addWidget(self.path_label)
        row.addWidget(self.open_button)
        return bar

    def _build_panel(self) -> QWidget:
        panel = QWidget()
        panel.setProperty("role", "info-panel")
        panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        panel.setFixedWidth(PANEL_WIDTH)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(22, 20, 22, 20)
        outer.setSpacing(14)

        self.count_label = QLabel()
        self.count_label.setProperty("role", "step-title")
        self.camera_label = QLabel()
        self.camera_label.setProperty("role", "secondary")
        self.camera_label.setWordWrap(True)
        head = QVBoxLayout()
        head.setSpacing(4)
        head.addWidget(self.count_label)
        head.addWidget(self.camera_label)
        outer.addLayout(head)

        self._gaps_layout = QVBoxLayout()
        self._gaps_layout.setSpacing(6)
        outer.addLayout(self._gaps_layout)

        section = self._section()
        self.output_label = QLabel()
        self.output_label.setWordWrap(True)
        self.output_label.setProperty("role", "secondary")
        self.output_button = QPushButton(t("views.output_change"))
        _set_role(self.output_button, "header-link")
        self.output_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.output_button.clicked.connect(self.choose_output)
        caption = QLabel(t("views.output"))
        caption.setProperty("role", "secondary")
        out_row = QHBoxLayout()
        out_row.addWidget(caption)
        out_row.addStretch(1)
        out_row.addWidget(self.output_button)
        section.layout().addLayout(out_row)
        section.layout().addWidget(self.output_label)
        outer.addWidget(section)

        grid = self._section()
        self.grid_toggle = QPushButton(t("views.grid"))
        self.grid_toggle.setCheckable(True)
        self.grid_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        _set_role(self.grid_toggle, "header-link")
        self.grid_toggle.toggled.connect(self._on_grid_toggled)
        self.grid_body = QWidget()
        body = QVBoxLayout(self.grid_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)
        dims = QHBoxLayout()
        self.rows_spin, self.cols_spin = QSpinBox(), QSpinBox()
        for spin, label in (
            (self.rows_spin, t("views.grid_rows")),
            (self.cols_spin, t("views.grid_cols")),
        ):
            spin.setRange(0, 999)
            spin.setSpecialValueText("-")
            spin.setKeyboardTracking(False)
            caption = QLabel(label)
            caption.setProperty("role", "secondary")
            dims.addWidget(caption)
            dims.addWidget(spin, stretch=1)
        body.addLayout(dims)
        self.order_combo = QComboBox()
        for key in PATTERNS:
            self.order_combo.addItem(t(f"views.order_{key}"), key)
        body.addWidget(self.order_combo)
        grid_note = QLabel(t("views.grid_note"))
        grid_note.setProperty("role", "secondary")
        grid_note.setWordWrap(True)
        body.addWidget(grid_note)
        self.grid_body.hide()
        grid.layout().addWidget(self.grid_toggle)
        grid.layout().addWidget(self.grid_body)
        outer.addWidget(grid)

        outer.addStretch(1)
        self.problem_label = QLabel()
        self.problem_label.setWordWrap(True)
        self.problem_label.hide()
        outer.addWidget(self.problem_label)
        self.stitch_button = QPushButton(f"{t('views.stitch')}  {display_key('Enter')}")
        self.stitch_button.setProperty("role", "primary-action")
        self.stitch_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stitch_button.clicked.connect(self.request_stitch)
        outer.addWidget(self.stitch_button)
        return panel

    def _section(self) -> QWidget:
        section = QWidget()
        section.setProperty("role", "panel-section")
        section.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(8)
        return section

    # --- dossier -----------------------------------------------------------------------------

    @property
    def folder(self) -> Path | None:
        return self._folder

    @property
    def view_count(self) -> int:
        return len(self._items)

    @property
    def scanning(self) -> bool:
        return self._expected > 0 and self._done < self._expected

    def set_busy(self, busy: bool) -> None:
        """Un calcul tourne : le lancement est remplacé par un renvoi vers l'étape Stitching."""
        self._busy = busy
        self._refresh_actions()

    def choose_folder(self) -> None:
        start = str(self._folder.parent) if self._folder else self._settings.views_folder
        path = QFileDialog.getExistingDirectory(self, t("views.open_folder_title"), start or "")
        if path:
            self.open_folder(Path(path))

    def choose_output(self) -> None:
        start = str(self._out_dir or (self._folder.parent if self._folder else Path.home()))
        path = QFileDialog.getExistingDirectory(self, t("views.output_title"), start)
        if path:
            self._out_dir = Path(path)
            self._refresh_output()
            self._refresh_actions()

    def open_folder(self, folder: Path) -> None:
        """Lit les vues du dossier (n'importe lequel) ; remplace la liste en cours."""
        folder = Path(folder).resolve()
        self._generation += 1
        self._folder = folder
        self._out_dir = None
        self._views, self._images, self._items, self._failed = {}, {}, {}, set()
        self._expected = self._done = 0
        self.list.clear()
        self.hint.hide()
        self.path_label.setText(_elide_path(folder))
        self.path_label.setToolTip(str(folder))
        self._refresh_output()
        if self._settings.on_views_folder is not None:
            self._settings.on_views_folder(str(folder))
        self._pool.start(_ListTask(self._signals, self._generation, folder))
        self.status_message.emit(t("views.reading", done=0, total=0))
        self._refresh_summary()

    def _on_listed(self, generation: int, found: object) -> None:
        if generation != self._generation or self._closed:
            return
        try:
            files: list[tuple[str, Path]] = list(found)  # type: ignore[call-overload]
            self._expected = len(files)
            for view_id, path in files:
                item = QListWidgetItem(_short(view_id))
                item.setIcon(self._placeholder)
                item.setSizeHint(QSize(ICON_SIZE.width() + 8, ICON_SIZE.height() + 26))
                item.setData(Qt.ItemDataRole.UserRole, view_id)
                self.list.addItem(item)
                self._items[view_id] = item
                self._pool.start(
                    _ScanTask(self._signals, self, generation, self._folder, view_id, path)  # type: ignore[arg-type]
                )
            if not files:
                self.hint.setText(t("views.empty"))
                self.hint.adjustSize()
                self.hint.show()
            self._refresh_summary()
        except Exception:  # noqa: BLE001 - frontière de slot
            get_logger().exception("views step: listing result failed")

    def _on_scanned(
        self, generation: int, view_id: str, image: object, view: object, error: str
    ) -> None:
        if generation != self._generation or self._closed:
            return
        try:
            self._done += 1
            item = self._items.get(view_id)
            if isinstance(view, ViewSource):
                self._views[view_id] = view
            if isinstance(image, QImage) and item is not None:
                self._images[view_id] = image
                item.setIcon(
                    QPixmap.fromImage(
                        image.scaled(
                            ICON_SIZE,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                    )
                )
            if error:
                self._failed.add(view_id)
                if item is not None:
                    item.setToolTip(error)
            self.status_message.emit(t("views.reading", done=self._done, total=self._expected))
            if not self._summary_timer.isActive():
                self._summary_timer.start()
            if self._done >= self._expected:
                self._summary_timer.stop()
                self._refresh_summary()
                self.status_message.emit(t("views.read", total=self._expected))
        except Exception:  # noqa: BLE001 - frontière de slot
            get_logger().exception("views step: scan result failed")

    # --- résumé ------------------------------------------------------------------------------

    def _refresh_summary(self) -> None:
        views = sorted(self._views.values(), key=lambda v: v.view_id)
        total = len(self._items)
        self.count_label.setText(
            t("views.count_one") if total == 1 else t("views.count", count=total)
        ) if self._folder else self.count_label.setText(t("views.none"))
        self.camera_label.setText(summary_line(views) if views else "")
        self._clear(self._gaps_layout)
        if len(views) >= 2:
            gaps = sources.settings_gaps(views)
            if not gaps:
                self._gaps_layout.addLayout(self._gap_row(ACCENT_OK, t("views.same_settings")))
            for gap in gaps:
                self._gaps_layout.addLayout(self._gap_link(gap))
            if any(g.name in _NOTE_GAPS for g in gaps):
                note = QLabel(t("views.wb_ignored"))
                note.setProperty("role", "secondary")
                note.setWordWrap(True)
                self._gaps_layout.addWidget(note)
        if self._failed:
            self._gaps_layout.addLayout(
                self._gap_row(ACCENT_WARNING, t("views.unreadable", count=len(self._failed)))
            )
        self._refresh_actions()

    def _gap_row(self, color: str, text: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        label = QLabel(text)
        label.setWordWrap(True)
        row.addWidget(_dot(color), alignment=Qt.AlignmentFlag.AlignTop)
        row.addWidget(label, stretch=1)
        return row

    def _gap_link(self, gap: SettingsGap) -> QHBoxLayout:
        views = gap_views(gap)
        row = QHBoxLayout()
        row.setSpacing(8)
        link = QPushButton(t("views.gap", name=t(f"views.gap_{gap.name}"), count=len(views)))
        _set_role(link, "link")
        link.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        link.setToolTip(", ".join(_short(v) for v in views[:12]))
        link.clicked.connect(lambda _=False, ids=views: self.select_views(ids))
        row.addWidget(_dot(ACCENT_WARNING), alignment=Qt.AlignmentFlag.AlignTop)
        row.addWidget(link, stretch=1)
        return row

    def select_views(self, ids: tuple[str, ...]) -> None:
        """Désigne ces vues dans la grille de vignettes."""
        self.list.clearSelection()
        first: QListWidgetItem | None = None
        for view_id in ids:
            item = self._items.get(view_id)
            if item is not None:
                item.setSelected(True)
                first = first or item
        if first is not None:
            self.list.scrollToItem(first)

    def _clear(self, layout) -> None:  # noqa: ANN001
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear(item.layout())

    def _refresh_output(self) -> None:
        if self._folder is None:
            self.output_label.setText("")
            return
        try:
            shown = default_locations(self._folder, self._out_dir)[0].parent
        except OutputInsideViews:
            shown = self._out_dir or self._folder
        self.output_label.setText(str(shown))
        self.output_label.setToolTip(str(shown))

    # --- grille déclarée ---------------------------------------------------------------------

    def _on_grid_toggled(self, on: bool) -> None:
        self.grid_body.setVisible(on)

    def declared_grid(self) -> DeclaredGrid | None:
        """La grille déclarée, seulement si le panneau est ouvert et complet."""
        if not self.grid_toggle.isChecked():
            return None
        rows, cols = self.rows_spin.value(), self.cols_spin.value()
        if rows < 1 or cols < 1:
            return None
        return DeclaredGrid(rows, cols, str(self.order_combo.currentData()))

    # --- lancement ---------------------------------------------------------------------------

    def _problem(self) -> str:
        if self._folder is None or len(self._items) < 2:
            return ""
        try:
            out, _ = default_locations(self._folder, self._out_dir)
        except OutputInsideViews:
            return t("views.output_inside")
        if not _writable(out.parent):
            return t("views.output_unwritable")
        return ""

    def _refresh_actions(self) -> None:
        problem = self._problem()
        self.problem_label.setVisible(bool(problem))
        self.problem_label.setText(problem)
        _set_role(self.problem_label, "warning")
        ready = self._folder is not None and len(self._items) >= 2 and not problem
        self.stitch_button.setEnabled(ready)
        self.stitch_button.setText(
            f"{t('views.running')}"
            if self._busy
            else f"{t('views.stitch')}  {display_key('Enter')}"
        )

    def request_stitch(self) -> None:
        """Entrée : lance l'assemblage avec ce qui est lu (ce qui manque arrive par le calcul)."""
        if not self.stitch_button.isEnabled() or self._folder is None or self._closed:
            return
        if self._busy:
            self.stitch_requested.emit(None)  # renvoi vers l'étape Stitching
            return
        try:
            out, work = default_locations(self._folder, self._out_dir)
        except OutputInsideViews:
            return
        self._generation += 1  # arrête les lectures encore en attente
        request = StitchRequest(
            folder=self._folder,
            out=out,
            work=work,
            views=tuple(sorted(self._views.values(), key=lambda v: v.view_id)),
            thumbnails=dict(self._images),
            declared=self.declared_grid(),
        )
        self.stitch_requested.emit(request)

    # --- dépôt d'un dossier ------------------------------------------------------------------

    def dragEnterEvent(self, event) -> None:  # noqa: ANN001, N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: ANN001, N802
        for url in event.mimeData().urls():
            path = Path(url.toLocalFile())
            if path.is_dir():
                self.open_folder(path)
                event.acceptProposedAction()
                return

    # --- fermeture ---------------------------------------------------------------------------

    def shutdown(self, timeout_ms: int = 10000) -> None:
        """Fermeture : arrête les lectures en attente et attend celles en cours."""
        self._closed = True
        self._generation += 1
        self._summary_timer.stop()
        if not self._pool.waitForDone(timeout_ms):
            log.error("views scan still running after %d ms at close", timeout_ms)


def _writable(folder: Path) -> bool:
    """Le dossier, ou le plus proche parent existant, accepte l'écriture."""
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return os.access(folder, os.W_OK | os.X_OK)


def _short(view_id: str) -> str:
    """Numéro de la vue s'il en a un (`DSC_6018` -> `6018`), sinon son nom."""
    short = _short_id(view_id)
    return short if len(short) >= 3 else view_id


def _elide_path(folder: Path, keep: int = 3) -> str:
    parts = folder.parts
    if len(parts) <= keep + 1:
        return str(folder)
    return str(Path(parts[0], "...", *parts[-keep:]))
