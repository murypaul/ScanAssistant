"""Outils fournis avec l'application."""

from __future__ import annotations

from scanassistant.gui.postprocessing.registry import PostProcessingTool, ToolRegistry
from scanassistant.gui.postprocessing.stitching_image_step import StepSettings
from scanassistant.gui.postprocessing.stitching_screen import StitchingScreen


def stitching_tool(settings: StepSettings | None = None) -> PostProcessingTool:
    return PostProcessingTool(
        id="stitching",
        label_key="tool.stitching",
        create_screen=lambda: StitchingScreen(settings),
    )


def default_registry(settings: StepSettings | None = None) -> ToolRegistry:
    """Registre des outils de l'application : ajouter ici les prochains."""
    registry = ToolRegistry()
    registry.register(stitching_tool(settings))
    return registry
