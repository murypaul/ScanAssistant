"""Écran du mode Post-processing : colonne d'outils à gauche, outil à droite."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from scanassistant.gui.postprocessing.registry import PostProcessingTool, ToolRegistry
from scanassistant.i18n import t

TOOL_COLUMN_WIDTH = 176


class PostProcessingScreen(QWidget):
    tool_selected = Signal(str)

    def __init__(self, registry: ToolRegistry, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._registry = registry
        self._buttons: dict[str, QPushButton] = {}
        self._pages: dict[str, QWidget] = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        title = QLabel(t("postprocessing.tools"))
        title.setProperty("role", "tool-column-title")
        font = QFont(title.font())
        font.setCapitalization(QFont.Capitalization.SmallCaps)
        title.setFont(font)

        self._column = QWidget()
        self._column.setProperty("role", "tool-column")
        self._column.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._column.setFixedWidth(TOOL_COLUMN_WIDTH)
        self._column_layout = QVBoxLayout(self._column)
        self._column_layout.setContentsMargins(0, 0, 0, 0)
        self._column_layout.setSpacing(0)
        self._column_layout.addWidget(title)
        self._column_layout.addStretch(1)

        self._area = QStackedWidget()

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._column)
        layout.addWidget(self._area, stretch=1)

        for tool in registry.tools():
            self._add_button(tool)
        tools = registry.tools()
        if tools:
            self.select_tool(tools[0].id)

    def add_tool(self, tool: PostProcessingTool) -> None:
        """Enregistre un outil et l'ajoute à la colonne."""
        self._registry.register(tool)
        self._add_button(tool)

    def tool_ids(self) -> list[str]:
        return list(self._buttons)

    def current_tool_id(self) -> str | None:
        for tool_id, button in self._buttons.items():
            if button.isChecked():
                return tool_id
        return None

    def current_tool_screen(self) -> QWidget | None:
        tool_id = self.current_tool_id()
        return self._pages.get(tool_id) if tool_id is not None else None

    def select_tool(self, tool_id: str) -> None:
        self._buttons[tool_id].click()

    def _add_button(self, tool: PostProcessingTool) -> None:
        button = QPushButton(t(tool.label_key))
        button.setProperty("role", "tool-button")
        button.setCheckable(True)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda _checked=False, tool_id=tool.id: self._show_tool(tool_id))
        self._group.addButton(button)
        self._buttons[tool.id] = button
        # Avant l'étirement final, pour que les outils restent en haut.
        self._column_layout.insertWidget(self._column_layout.count() - 1, button)

    def _show_tool(self, tool_id: str) -> None:
        page = self._pages.get(tool_id)
        if page is None:
            tool = self._registry.get(tool_id)
            if tool is None:
                raise KeyError(f"unknown post-processing tool: {tool_id}")
            page = tool.create_screen()
            self._pages[tool_id] = page
            self._area.addWidget(page)
        self._area.setCurrentWidget(page)
        self.tool_selected.emit(tool_id)
