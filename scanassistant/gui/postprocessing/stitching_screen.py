"""Écran de l'outil Stitching : bande de trois étapes (Views, Stitching, Image) et leur contenu.

Seule l'étape Image existe pour l'instant ; les deux autres sont des emplacements
(`set_step_widget`) que le calcul en direct occupera. `show_step` passe de l'une à l'autre.
"""

from __future__ import annotations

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
from scanassistant.i18n import t
from scanassistant.stitching.opening import open_stitched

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
        self.image_step = StitchingImageStep(settings)
        self.image_step.status_message.connect(self.status_message)
        for step in (VIEWS, STITCHING):
            self.set_step_widget(step, QWidget(), available=False)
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
        """Fermeture de l'application : arrête chaque étape."""
        self.image_step.shutdown()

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
        if step == IMAGE:
            self._extras_slot.addWidget(self.image_step.toolbar)
            self.image_step.toolbar.show()
        self.step_changed.emit(step)

    # --- ouverture d'un assemblage déjà rendu -------------------------------------------------

    def open_stitched(self, path: Path) -> bool:
        """Ouvre une image maître ou un dossier de travail à l'étape Image. Faux, avec un message
        dans la barre d'état, si l'ouverture échoue : l'image affichée reste en place."""
        path = Path(path)
        try:
            self.image_step.open_image(open_stitched(path))
        except (OSError, ValueError) as exc:
            self.status_message.emit(t("stitching.open_failed", name=path.name, error=exc))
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
