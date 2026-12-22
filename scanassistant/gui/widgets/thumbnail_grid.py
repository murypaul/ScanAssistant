"""Grid of labelled thumbnails, shared by the screens that review a whole campaign."""

from __future__ import annotations

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QAbstractItemView, QListWidget


def make_thumbnail_grid(
    icon_size: int,
    cell: QSize,
    selection: QAbstractItemView.SelectionMode = QAbstractItemView.SelectionMode.SingleSelection,
) -> QListWidget:
    grid = QListWidget()
    grid.setViewMode(QListWidget.ViewMode.IconMode)
    grid.setIconSize(QSize(icon_size, icon_size))
    grid.setGridSize(cell)
    grid.setResizeMode(QListWidget.ResizeMode.Adjust)
    grid.setMovement(QListWidget.Movement.Static)
    grid.setSelectionMode(selection)
    grid.setWordWrap(True)
    return grid
