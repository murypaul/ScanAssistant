"""Écran de l'outil Stitching : bande de trois étapes (Views, Stitching, Image) et leur contenu.

Views choisit le dossier et lance ; Stitching montre le calcul en direct ; Image ouvre le résultat.
Le calcul continue quand l'opérateur change d'étape ou d'outil : l'avancement remonte par
`progress_changed`. `show_step` passe d'une étape à l'autre.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QMenu,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from scanassistant.gui.postprocessing.stitching_image_step import StepSettings, StitchingImageStep
from scanassistant.gui.postprocessing.stitching_progress_step import StitchingProgressStep
from scanassistant.gui.postprocessing.stitching_views_step import StitchingViewsStep, StitchRequest
from scanassistant.i18n import localized, t
from scanassistant.stitching.job import JobOutcome
from scanassistant.stitching.opening import open_stitched

log = logging.getLogger(__name__)

VIEWS = "views"
STITCHING = "stitching"
IMAGE = "image"
STEPS = (VIEWS, STITCHING, IMAGE)
_STEP_LABELS = {
    VIEWS: "stitching.step_views",
    STITCHING: "stitching.step_stitching",
    IMAGE: "stitching.step_image",
}


class StitchingScreen(QWidget):
    status_message = Signal(str)
    step_changed = Signal(str)
    progress_changed = Signal(int)  # calcul en cours : 0..100 ; -1 : aucun

    def __init__(self, settings: StepSettings | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tabs: dict[str, QPushButton] = {}
        self._pages: dict[str, QWidget] = {}
        self._available: set[str] = set()
        self._current = VIEWS

        header = QWidget()
        header.setProperty("role", "stage-header")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        header.setFixedHeight(52)
        self._header_layout = QHBoxLayout(header)
        self._header_layout.setContentsMargins(24, 0, 24, 0)
        self._header_layout.setSpacing(28)
        for number, step in enumerate(STEPS, start=1):
            tab = QPushButton(f"{number} {t(_STEP_LABELS[step])}")
            tab.setProperty("role", "step-tab")
            tab.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            tab.clicked.connect(lambda _=False, s=step: self.show_step(s))
            self._tabs[step] = tab
            self._header_layout.addWidget(tab)
        self._header_layout.addStretch(1)
        self._extras_slot = QHBoxLayout()
        self._extras_slot.setContentsMargins(0, 0, 0, 0)
        self._header_layout.addLayout(self._extras_slot)
        self.open_button = QPushButton(t("stitching.open_image"))
        self.open_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        menu = QMenu(self.open_button)
        self.open_file_action = menu.addAction(t("stitching.open_file"))
        self.open_file_action.triggered.connect(self._choose_file)
        self.open_folder_action = menu.addAction(t("stitching.open_folder"))
        self.open_folder_action.triggered.connect(self._choose_folder)
        self.open_button.setMenu(menu)
        self._header_layout.addWidget(self.open_button)

        self._stack = QStackedWidget()
        self.views_step = StitchingViewsStep(settings)
        self.progress_step = StitchingProgressStep(settings)
        self.image_step = StitchingImageStep(settings)
        for step in (self.views_step, self.progress_step, self.image_step):
            step.status_message.connect(self.status_message)
        self.views_step.stitch_requested.connect(self._on_stitch_requested)
        self.progress_step.progress_changed.connect(self.progress_changed)
        self.progress_step.running_changed.connect(self.views_step.set_busy)
        self.progress_step.outcome_ready.connect(self._on_outcome)
        self.set_step_widget(VIEWS, self.views_step, available=True)
        self.set_step_widget(STITCHING, self.progress_step, available=False)
        self.set_step_widget(IMAGE, self.image_step, available=False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(header)
        layout.addWidget(self._stack, stretch=1)
        self.show_step(VIEWS)

    # --- étapes ------------------------------------------------------------------------------

    @property
    def current_step(self) -> str:
        return self._current

    def set_step_widget(self, step: str, widget: QWidget, *, available: bool = True) -> None:
        """Installe le contenu d'une étape (Views et Stitching s'y brancheront)."""
        old = self._pages.get(step)
        if old is not None and old is not widget:
            self._stack.removeWidget(old)
            old.deleteLater()
        self._pages[step] = widget
        if self._stack.indexOf(widget) < 0:
            self._stack.addWidget(widget)
        self.set_step_available(step, available)

    def set_step_available(self, step: str, available: bool) -> None:
        """Une étape faite ou prête peut être rouverte par sa languette."""
        if available:
            self._available.add(step)
        else:
            self._available.discard(step)
        self._tabs[step].setEnabled(step in self._available)

    def shutdown(self) -> None:
        """Fermeture de l'application : arrête chaque étape (le calcul en premier)."""
        for step in (self.progress_step, self.views_step, self.image_step):
            try:
                step.shutdown()
            except Exception:  # noqa: BLE001 - la fermeture continue, l'échec est journalisé
                log.exception("stitching step did not shut down cleanly")

    def show_step(self, step: str) -> None:
        if step not in self._pages or (step != self._current and step not in self._available):
            return
        self._current = step
        self._stack.setCurrentWidget(self._pages[step])
        for name, tab in self._tabs.items():
            tab.setProperty("current", "true" if name == step else "false")
            tab.style().unpolish(tab)
            tab.style().polish(tab)
        while self._extras_slot.count():
            item = self._extras_slot.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
        toolbar = {VIEWS: self.views_step.toolbar, IMAGE: self.image_step.toolbar}.get(step)
        if toolbar is not None:
            self._extras_slot.addWidget(toolbar)
            toolbar.show()
        self.step_changed.emit(step)

    # --- lancement et fin du calcul ----------------------------------------------------------

    def _on_stitch_requested(self, request: object) -> None:
        try:
            if isinstance(request, StitchRequest):
                if not self.progress_step.start(request):
                    return
                self.views_step.set_busy(True)
                self.set_step_available(STITCHING, True)
            self.show_step(STITCHING)
        except Exception:  # noqa: BLE001 - frontière de slot
            log.exception("cannot start stitching")
            self.status_message.emit(t("stitch.failed", step=t("stitch.step_read"), error="start"))

    def _on_outcome(self, outcome: JobOutcome) -> None:
        """Calcul terminé : l'image s'ouvre à l'étape Image ; l'opérateur qui regardait le calcul y
        est conduit, celui qui était ailleurs la retrouve par sa languette."""
        try:
            watching = self._current == STITCHING
            work = Path(outcome.render.out_path).parent
            request = self.progress_step.request
            stitched = open_stitched(request.work if request is not None else work)
            self.image_step.open_image(stitched)
            self.set_step_available(IMAGE, True)
            if watching:
                self.show_step(IMAGE)
        except Exception as exc:  # noqa: BLE001 - frontière de slot
            log.exception("cannot open the stitched image")
            self.status_message.emit(
                t(
                    "stitching.open_failed",
                    name=Path(outcome.render.out_path).name,
                    error=localized(exc),
                )
            )

    # --- ouverture d'un assemblage déjà rendu -------------------------------------------------

    def open_stitched(self, path: Path) -> bool:
        """Ouvre une image maître ou un dossier de travail à l'étape Image. Faux, avec un message
        dans la barre d'état, si l'ouverture échoue : l'image affichée reste en place."""
        path = Path(path)
        try:
            self.image_step.open_image(open_stitched(path))
        except (OSError, ValueError) as exc:
            self.status_message.emit(
                t("stitching.open_failed", name=path.name, error=localized(exc))
            )
            return False
        self.set_step_available(IMAGE, True)
        self.show_step(IMAGE)
        return True

    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, t("stitching.open_file_title"), "", "TIFF (*.tif *.tiff)"
        )
        if path:
            self.open_stitched(Path(path))

    def _choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, t("stitching.open_folder_title"))
        if path:
            self.open_stitched(Path(path))
