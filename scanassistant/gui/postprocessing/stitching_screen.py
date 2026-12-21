"""Écran de l'outil Stitching (coque : les étapes viendront avec le moteur)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from scanassistant.i18n import t


class StitchingScreen(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.step_title = QLabel(t("stitching.step_views"))
        self.step_title.setProperty("role", "step-title")
        header = QWidget()
        header.setProperty("role", "stage-header")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        header_layout = QVBoxLayout(header)
        header_layout.addWidget(self.step_title)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(header)
        layout.addStretch(1)
