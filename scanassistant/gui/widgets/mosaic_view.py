"""Mosaïque de vignettes qui se placent en direct, avec un aperçu et des bandes par-dessus.

Générique : chaque vignette a une clé, une taille et une position de centre en unités de la
scène (pixels de l'image maître ou du repère de la planche) ; un changement de positions est
animé brièvement, au plus `ANIMATION_HZ` images par seconde. L'aperçu et les bandes rendues
(`set_backdrop`, `add_band`) se posent en unités de la scène, sous les vignettes.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QTimeLine, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsItemGroup,
    QGraphicsLineItem,
    QGraphicsPathItem,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QWidget,
)

ANIMATION_MS = 180
ANIMATION_HZ = 20
FIT_MARGIN = 0.04
WAITING_OPACITY = 0.4
Z_BACKDROP, Z_BAND, Z_LINKS, Z_TILE, Z_MARKER, Z_MOVABLE = 1, 2, 3, 4, 5, 6


@dataclass(frozen=True)
class MosaicStyle:
    background: QColor
    link: QColor
    marker: QColor
    outline: QColor
    edge: QColor


class _Tile(QGraphicsPixmapItem):
    def __init__(self, key: str, width: float, height: float, outline: QColor) -> None:
        super().__init__()
        self.key = key
        self.outline = outline
        self.size = (width, height)
        self.setZValue(Z_TILE)
        self.setTransformationMode(Qt.TransformationMode.SmoothTransformation)

    def set_image(self, image: QImage) -> None:
        pixmap = QPixmap.fromImage(image)
        self.setPixmap(pixmap)
        if pixmap.width():
            self.setScale(self.size[0] / pixmap.width())
        self.setTransformOriginPoint(0, 0)
        self.setOffset(0, 0)

    def paint(self, painter, option, widget=None) -> None:  # noqa: ANN001
        super().paint(painter, option, widget)
        pen = QPen(self.outline)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(self.boundingRect())

    def center(self) -> QPointF:
        return self.pos() + QPointF(self.size[0] / 2, self.size[1] / 2)

    def move_center(self, x: float, y: float) -> None:
        self.setPos(x - self.size[0] / 2, y - self.size[1] / 2)


class MosaicView(QGraphicsView):
    """Vue fixe : la scène est toujours cadrée en entier, sans défilement ni zoom."""

    def __init__(self, style: MosaicStyle, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._style = style
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setBackgroundBrush(QBrush(style.background))
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setRenderHints(
            QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing
        )
        self.setInteractive(False)
        self._tiles: dict[str, _Tile] = {}
        self._backdrop: QGraphicsPixmapItem | None = None
        self._bands: list[QGraphicsPixmapItem] = []
        self._marker: QGraphicsLineItem | None = None
        self._links = QGraphicsPathItem()
        self._links.setZValue(Z_LINKS)
        self._links.setPen(self._link_pen())
        self._scene.addItem(self._links)
        self._link_pairs: list[tuple[str, str]] = []
        self._bounds = QRectF()
        self._fixed_bounds: QRectF | None = None
        self._start: dict[str, tuple[QPointF, float]] = {}
        self._target: dict[str, tuple[QPointF, float]] = {}
        self._timeline = QTimeLine(ANIMATION_MS, self)
        self._timeline.setUpdateInterval(1000 // ANIMATION_HZ)
        self._timeline.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._timeline.valueChanged.connect(self._on_animation)
        self._group: QGraphicsItemGroup | None = None
        self._group_keys: list[str] = []

    def _link_pen(self) -> QPen:
        pen = QPen(self._style.link)
        pen.setCosmetic(True)
        pen.setWidthF(1.0)
        return pen

    # --- vignettes ---------------------------------------------------------------------------

    def tile_keys(self) -> list[str]:
        return list(self._tiles)

    def has_tile(self, key: str) -> bool:
        return key in self._tiles

    def add_tile(self, key: str, image: QImage | None, width: float, height: float) -> None:
        tile = self._tiles.get(key)
        if tile is None:
            tile = _Tile(key, width, height, self._style.edge)
            tile.setOpacity(WAITING_OPACITY)
            self._scene.addItem(tile)
            self._tiles[key] = tile
        else:
            tile.size = (width, height)
        if image is None or image.isNull():
            image = QImage(
                32, max(round(32 * height / max(width, 1)), 1), QImage.Format.Format_RGB32
            )
            image.fill(self._style.outline)
        tile.set_image(image)

    def set_tile_ready(self, key: str, ready: bool = True) -> None:
        tile = self._tiles.get(key)
        if tile is not None:
            self._retarget_opacity(key, 1.0 if ready else WAITING_OPACITY)

    def set_tiles_ready(self, keys: set[str]) -> None:
        """Éclaire ces vignettes en une seule animation (celles déjà claires sont laissées)."""
        todo = [
            k
            for k in keys
            if k in self._tiles
            and self._target.get(k, (None, 0.0))[1] < 1.0
            and self._tiles[k].opacity() < 0.99
        ]
        if not todo:
            return
        self._snapshot()
        for key in todo:
            tile = self._tiles[key]
            pos = self._target[key][0] if key in self._target else tile.pos()
            self._target[key] = (pos, 1.0)
        self._launch(True)

    def remove_tile(self, key: str) -> None:
        tile = self._tiles.pop(key, None)
        if tile is not None:
            self._scene.removeItem(tile)
        self._start.pop(key, None)
        self._target.pop(key, None)

    def tile_center(self, key: str) -> QPointF | None:
        tile = self._tiles.get(key)
        return None if tile is None else tile.center()

    def tile_opacity(self, key: str) -> float:
        tile = self._tiles.get(key)
        return 0.0 if tile is None else tile.opacity()

    def clear_tiles(self) -> None:
        self._timeline.stop()
        for key in list(self._tiles):
            self.remove_tile(key)
        self._link_pairs = []
        self._links.setPath(QPainterPath())
        self.set_tiles_visible(True)

    def set_tiles_visible(self, visible: bool) -> None:
        for tile in self._tiles.values():
            tile.setVisible(visible)
        self._links.setVisible(visible)

    # --- positions et animation --------------------------------------------------------------

    def place(self, centers: dict[str, tuple[float, float]], *, animate: bool = True) -> None:
        """Nouvelles positions de centre ; les vignettes inconnues sont ignorées."""
        self._snapshot()
        for key, (x, y) in centers.items():
            tile = self._tiles.get(key)
            if tile is None:
                continue
            opacity = self._target[key][1] if key in self._target else tile.opacity()
            self._target[key] = (QPointF(x - tile.size[0] / 2, y - tile.size[1] / 2), opacity)
        self._launch(animate)
        self._refit()

    def _snapshot(self) -> None:
        for key, tile in self._tiles.items():
            self._start[key] = (tile.pos(), tile.opacity())

    def _launch(self, animate: bool) -> None:
        if animate and self.isVisible():
            self._restart()
        else:
            self.finish_animation()

    def _retarget_opacity(self, key: str, opacity: float) -> None:
        tile = self._tiles[key]
        self._snapshot()
        pos = self._target[key][0] if key in self._target else tile.pos()
        self._target[key] = (pos, opacity)
        self._launch(True)

    def _restart(self) -> None:
        self._timeline.stop()
        self._timeline.start()

    def _on_animation(self, value: float) -> None:
        self._apply(value)

    def _apply(self, t: float) -> None:
        for key, (end, end_op) in self._target.items():
            tile = self._tiles.get(key)
            start = self._start.get(key)
            if tile is None or start is None:
                continue
            (p0, o0) = start
            tile.setPos(p0 + (end - p0) * t)
            tile.setOpacity(o0 + (end_op - o0) * t)
        self._update_links()

    def finish_animation(self) -> None:
        self._timeline.stop()
        self._apply(1.0)

    def set_links(self, pairs: list[tuple[str, str]]) -> None:
        self._link_pairs = list(pairs)
        self._update_links()

    def _update_links(self) -> None:
        path = QPainterPath()
        for a, b in self._link_pairs:
            ta, tb = self._tiles.get(a), self._tiles.get(b)
            if ta is None or tb is None or not ta.isVisible():
                continue
            path.moveTo(ta.center())
            path.lineTo(tb.center())
        self._links.setPath(path)

    # --- cadrage -----------------------------------------------------------------------------

    def set_fixed_bounds(self, rect: QRectF | None) -> None:
        """Cadre imposé (image maître connue) ; `None` : cadre calculé sur les vignettes."""
        self._fixed_bounds = rect
        self._refit()

    def _refit(self) -> None:
        if self._fixed_bounds is not None:
            rect = QRectF(self._fixed_bounds)
        else:
            rect = QRectF()
            for key, tile in self._tiles.items():
                if not tile.isVisible():
                    continue
                pos = self._target.get(key, (tile.pos(), 0.0))[0]
                rect = rect.united(
                    QRectF(pos, QPointF(pos.x() + tile.size[0], pos.y() + tile.size[1]))
                )
        if rect.isEmpty():
            return
        if self._bounds.isEmpty() or self._grew(rect):
            self._bounds = rect
            self._scene.setSceneRect(
                rect.adjusted(-rect.width(), -rect.height(), rect.width(), rect.height())
            )
            self._fit_now()

    def _grew(self, rect: QRectF) -> bool:
        old = self._bounds
        tol = 0.03 * max(old.width(), old.height())
        return (
            abs(rect.left() - old.left()) > tol
            or abs(rect.top() - old.top()) > tol
            or abs(rect.right() - old.right()) > tol
            or abs(rect.bottom() - old.bottom()) > tol
        )

    def _fit_now(self) -> None:
        if self._bounds.isEmpty():
            return
        margin = max(self._bounds.width(), self._bounds.height()) * FIT_MARGIN
        self.fitInView(
            self._bounds.adjusted(-margin, -margin, margin, margin),
            Qt.AspectRatioMode.KeepAspectRatio,
        )

    def fit(self) -> None:
        self._bounds = QRectF()
        self._refit()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_now()

    # --- aperçu et bandes --------------------------------------------------------------------

    def set_backdrop(self, image: QImage, scale: float) -> None:
        """Aperçu de l'image maître ; `scale` : taille de l'aperçu / taille de l'image maître."""
        if self._backdrop is None:
            self._backdrop = QGraphicsPixmapItem()
            self._backdrop.setZValue(Z_BACKDROP)
            self._backdrop.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            self._scene.addItem(self._backdrop)
        self._backdrop.setPixmap(QPixmap.fromImage(image))
        self._backdrop.setScale(1.0 / scale)
        self._backdrop.setPos(0, 0)

    def has_backdrop(self) -> bool:
        return self._backdrop is not None

    def add_band(self, y0: float, image: QImage, scale: float, y1: float) -> None:
        item = QGraphicsPixmapItem(QPixmap.fromImage(image))
        item.setZValue(Z_BAND)
        item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        item.setScale(1.0 / scale)
        item.setPos(0, y0)
        self._scene.addItem(item)
        self._bands.append(item)
        self.set_marker(y1)

    def band_count(self) -> int:
        return len(self._bands)

    def set_marker(self, y: float | None) -> None:
        """Ligne à la fin de la dernière bande rendue."""
        if y is None:
            if self._marker is not None:
                self._scene.removeItem(self._marker)
                self._marker = None
            return
        width = (
            self._fixed_bounds.width() if self._fixed_bounds is not None else self._bounds.width()
        )
        if self._marker is None:
            self._marker = QGraphicsLineItem()
            pen = QPen(self._style.marker)
            pen.setCosmetic(True)
            pen.setWidthF(2.0)
            self._marker.setPen(pen)
            self._marker.setZValue(Z_MARKER)
            self._scene.addItem(self._marker)
        self._marker.setLine(0, y, width, y)

    def clear_render(self) -> None:
        for item in self._bands:
            self._scene.removeItem(item)
        self._bands = []
        if self._backdrop is not None:
            self._scene.removeItem(self._backdrop)
            self._backdrop = None
        self.set_marker(None)
        self._fixed_bounds = None
        self._bounds = QRectF()

    # --- placement manuel d'un groupe de vignettes -------------------------------------------

    movable_group_moved = Signal()

    def begin_group_drag(self, keys: list[str], at: tuple[float, float]) -> None:
        """Regroupe ces vignettes en un bloc que la souris déplace (île à placer à la main)."""
        self.end_group_drag()
        tiles = [self._tiles[k] for k in keys if k in self._tiles]
        if not tiles:
            return
        self._timeline.stop()
        rect = QRectF()
        for tile in tiles:
            rect = rect.united(
                QRectF(
                    tile.pos(),
                    QPointF(tile.pos().x() + tile.size[0], tile.pos().y() + tile.size[1]),
                )
            )
        group = QGraphicsItemGroup()
        group.setZValue(Z_MOVABLE)
        group.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        group.setCursor(Qt.CursorShape.SizeAllCursor)
        self._scene.addItem(group)
        for tile in tiles:
            tile.setVisible(True)
            tile.setOpacity(1.0)
            group.addToGroup(tile)
        group.setPos(group.pos() + QPointF(at[0], at[1]) - rect.center())
        self._group, self._group_keys = group, [t.key for t in tiles]
        self.setInteractive(True)

    def group_centers(self) -> dict[str, tuple[float, float]]:
        """Centres des vignettes du bloc déplacé, en unités de la scène."""
        out: dict[str, tuple[float, float]] = {}
        for key in self._group_keys:
            tile = self._tiles[key]
            c = tile.mapToScene(QPointF(tile.pixmap().width() / 2, tile.pixmap().height() / 2))
            out[key] = (c.x(), c.y())
        return out

    def end_group_drag(self) -> None:
        group, self._group = self._group, None
        self.setInteractive(False)
        if group is None:
            return
        for key in self._group_keys:
            tile = self._tiles.get(key)
            if tile is not None:
                scene_pos = tile.scenePos()
                group.removeFromGroup(tile)
                tile.setPos(scene_pos)
        self._scene.removeItem(group)
        self._group_keys = []

    def is_dragging_group(self) -> bool:
        return self._group is not None

    def mouseReleaseEvent(self, event) -> None:  # noqa: ANN001, N802
        super().mouseReleaseEvent(event)
        if self._group is not None:
            self.movable_group_moved.emit()
