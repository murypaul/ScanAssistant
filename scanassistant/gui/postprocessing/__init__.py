"""Mode Post-processing : colonne d'outils et écrans des outils.

Un outil s'ajoute en l'enregistrant (`ToolRegistry.register`), sans toucher
à l'écran qui les liste. Aucune logique métier ici : les écrans pilotent
des moteurs situés hors de `gui/`.
"""

from __future__ import annotations

from scanassistant.gui.postprocessing.registry import PostProcessingTool, ToolRegistry
from scanassistant.gui.postprocessing.screen import TOOL_COLUMN_WIDTH, PostProcessingScreen
from scanassistant.gui.postprocessing.stitching_image_step import StepSettings
from scanassistant.gui.postprocessing.tools import default_registry

__all__ = [
    "TOOL_COLUMN_WIDTH",
    "PostProcessingScreen",
    "PostProcessingTool",
    "StepSettings",
    "ToolRegistry",
    "default_registry",
]
