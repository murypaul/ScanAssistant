"""Grid of labelled thumbnails, shared by the screens that review a whole campaign."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImageReader, QPixmap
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


def read_thumbnail(path: Path, size: int) -> QPixmap | None:
    """The image file fitted in a `size` square, `None` if it cannot be read.

    A large JPEG is decoded already reduced, several times faster than decoded
    whole then shrunk. Anything else, or a reader that fails, takes the whole
    image. The orientation tag is left unapplied: exported pixels are upright.
    """
    reader = QImageReader(str(path))
    full = reader.size()
    if full.isValid() and max(full.width(), full.height()) > size:
        reader.setScaledSize(full.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        if not image.isNull():
            return QPixmap.fromImage(image)
    pixmap = QPixmap(str(path))
    if pixmap.isNull():
        return None
    return pixmap.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
