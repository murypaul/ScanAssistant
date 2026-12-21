"""Outils fournis avec l'application."""

from __future__ import annotations

from scanassistant.gui.postprocessing.registry import PostProcessingTool, ToolRegistry
from scanassistant.gui.postprocessing.stitching_screen import StitchingScreen

STITCHING = PostProcessingTool(
    id="stitching",
    label_key="tool.stitching",
    create_screen=StitchingScreen,
)


def default_registry() -> ToolRegistry:
    """Registre des outils de l'application : ajouter ici les prochains."""
    registry = ToolRegistry()
    registry.register(STITCHING)
    return registry
