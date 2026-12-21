"""Registre des outils du mode Post-processing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtWidgets import QWidget


@dataclass(frozen=True)
class PostProcessingTool:
    """Un outil : identifiant stable, clé i18n du libellé, fabrique de son écran.

    La fabrique n'est appelée qu'au premier choix de l'outil.
    """

    id: str
    label_key: str
    create_screen: Callable[[], QWidget]


class ToolRegistry:
    """Liste ordonnée d'outils ; l'ordre d'enregistrement est l'ordre affiché."""

    def __init__(self) -> None:
        self._tools: dict[str, PostProcessingTool] = {}

    def register(self, tool: PostProcessingTool) -> None:
        if tool.id in self._tools:
            raise ValueError(f"tool already registered: {tool.id}")
        self._tools[tool.id] = tool

    def tools(self) -> tuple[PostProcessingTool, ...]:
        return tuple(self._tools.values())

    def get(self, tool_id: str) -> PostProcessingTool | None:
        return self._tools.get(tool_id)
