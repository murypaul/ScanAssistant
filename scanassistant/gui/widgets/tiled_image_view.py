"""Visionneuse par tuiles et niveaux de pyramide, pour les images de plusieurs gigapixels.

Module générique : il n'importe rien du reste de ScanAssistant (couleurs injectées par
`ViewerStyle`, aucun texte), pour pouvoir être extrait tel quel dans une visionneuse
indépendante.

- La source est un `TileSource` (protocole) : niveaux `levels` (largeur, hauteur, nombre de tuiles),
  taille de tuile, `read_tile(niveau, tx, ty)` qui rend un tableau `(h, w, canaux)`.
  `scanassistant.imaging.tiled_tiff.TiledTiffReader` en est une implémentation.
- Les tuiles sont lues et converties en 8 bits hors du fil de l'interface (`QThreadPool`) ;
  une tuile devenue inutile avant d'être lue est abandonnée. Un cache LRU garde les dernières
  tuiles décodées (128 par défaut).
- Le niveau suit le zoom : le plus réduit dont les pixels restent au moins aussi gros qu'à
  l'écran. Le niveau le plus grossier est chargé d'emblée et reste sous les autres : l'image est
  visible tout de suite, puis s'affine.
- Zoom à la molette autour du curseur, déplacement au glisser, `fit()` et `zoom_100()`, rotation
  de la vue (quarts de tour et angle fin). Des calques (`add_layer`) superposent d'autres sources
  de même géométrie ; des outils (`add_tool`) reçoivent la souris avant le déplacement.
- Les pixels transparents s'affichent sur le fond neutre `ViewerStyle.canvas`.

Coordonnées de la scène : pixels du niveau 0 de la source.
"""

from __future__ import annotations

import contextlib
import logging
import math
from collections import OrderedDict
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np
from PySide6.QtCore import (
    QObject,
    QPoint,
    QPointF,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QImage,
    QMouseEvent,
    QPixmap,
    QResizeEvent,
    QTransform,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QWidget,
)

log = logging.getLogger(__name__)

DEFAULT_CACHE_TILES = 128
ZOOM_STEP = 1.25
MAX_ZOOM = 32.0
FIT_MARGIN = 0.97
_CRISP_ZOOM = 3.0
_BASE_Z = -500.0
_LAYER_Z = 100.0


class LevelLike(Protocol):
    @property
    def width(self) -> int: ...
    @property
    def height(self) -> int: ...
    @property
    def tiles_x(self) -> int: ...
    @property
    def tiles_y(self) -> int: ...


class TileSource(Protocol):
    """Source de tuiles : niveau 0 = pleine résolution, puis réductions successives."""

    levels: Sequence[LevelLike]
    tile_size: tuple[int, int]  # (hauteur, largeur)
    channels: int

    def read_tile(self, level: int, tx: int, ty: int) -> np.ndarray:
        """Tuile `(h, w, canaux)` (bords rognés), entiers 8 ou 16 bits ; appelée hors du fil
        de l'interface."""
        ...


class ViewTool(Protocol):
    """Outil de souris : consulté avant le déplacement ; `True` = événement consommé."""

    def press(
        self, pos: QPointF, button: Qt.MouseButton, modifiers: Qt.KeyboardModifier
    ) -> bool: ...
    def move(
        self, pos: QPointF, buttons: Qt.MouseButton, modifiers: Qt.KeyboardModifier
    ) -> bool: ...
    def release(
        self, pos: QPointF, button: Qt.MouseButton, modifiers: Qt.KeyboardModifier
    ) -> bool: ...
    def cursor_at(self, pos: QPointF) -> Qt.CursorShape | None: ...


@dataclass(frozen=True)
class ViewerStyle:
    """Couleurs injectées par l'application."""

    background: QColor = field(default_factory=lambda: QColor("#171310"))
    canvas: QColor = field(default_factory=lambda: QColor("#3a352e"))


class TileCache:
    """Cache LRU borné : la tuile la moins récemment lue part la première."""

    def __init__(self, capacity: int = DEFAULT_CACHE_TILES) -> None:
        self.capacity = max(1, capacity)
        self._items: OrderedDict[Hashable, QPixmap] = OrderedDict()

    def get(self, key: Hashable) -> QPixmap | None:
        value = self._items.get(key)
        if value is not None:
            self._items.move_to_end(key)
        return value

    def put(self, key: Hashable, value: QPixmap) -> None:
        self._items[key] = value
        self._items.move_to_end(key)
        while len(self._items) > self.capacity:
            self._items.popitem(last=False)

    def __len__(self) -> int:
        return len(self._items)

    def __contains__(self, key: Hashable) -> bool:
        return key in self._items

    def clear(self) -> None:
        self._items.clear()


def tile_to_image(tile: np.ndarray) -> QImage:
    """Tuile `(h, w, canaux)` 8 ou 16 bits -> `QImage` 8 bits indépendante du tableau."""
    if tile.ndim == 2:
        tile = tile[..., None]
    if tile.dtype != np.uint8:
        tile = (tile >> 8).astype(np.uint8) if tile.dtype == np.uint16 else tile.astype(np.uint8)
    channels = tile.shape[2]
    if channels == 1:
        tile = np.repeat(tile, 3, axis=2)
    elif channels == 2:
        tile = np.repeat(tile[..., :1], 3, axis=2)
    h, w, c = tile.shape
    fmt = QImage.Format.Format_RGBA8888 if c >= 4 else QImage.Format.Format_RGB888
    c = 4 if c >= 4 else 3
    data = np.ascontiguousarray(tile[..., :c])
    return QImage(data.data, w, h, w * c, fmt).copy()


class _TileSignals(QObject):
    done = Signal(int, str, object, object, str)  # génération, calque, clé, QImage | None, erreur


class _TileTask(QRunnable):
    def __init__(self, view: TiledImageView, gen: int, layer: _Layer, key: tuple[int, int, int]):
        super().__init__()
        self.setAutoDelete(False)  # le propriétaire est Python (`view._tasks`)
        self._view = view
        self._gen = gen
        self._layer = layer
        self._key = key
        self._signals = view._signals

    def run(self) -> None:
        image: QImage | None = None
        error = ""
        layer, key = self._layer, self._key
        try:
            if key in layer.wanted and self._gen == self._view._generation:
                level, tx, ty = key
                image = tile_to_image(layer.source.read_tile(level, tx, ty))
        except Exception as exc:  # noqa: BLE001 - rapporté au fil de l'interface
            error = f"{type(exc).__name__}: {exc}"
            log.exception("tile read failed: layer=%s key=%s", layer.name, key)
        with contextlib.suppress(RuntimeError):  # visionneuse détruite pendant la lecture
            self._signals.done.emit(self._gen, layer.name, key, image, error)


class _Layer:
    def __init__(
        self,
        name: str,
        source: TileSource,
        *,
        z: float,
        opacity: float,
        visible: bool,
        cache_tiles: int,
    ) -> None:
        self.name = name
        self.source = source
        self.z = z
        self.opacity = opacity
        self.visible = visible
        self.cache = TileCache(cache_tiles)
        self.items: dict[tuple[int, int, int], QGraphicsPixmapItem] = {}
        self.pending: set[tuple[int, int, int]] = set()
        self.failed: set[tuple[int, int, int]] = set()
        self.wanted: frozenset[tuple[int, int, int]] = frozenset()
        self.target_level = 0

    @property
    def base_level(self) -> int:
        return len(self.source.levels) - 1


class TiledImageView(QGraphicsView):
    zoom_changed = Signal(float)
    view_changed = Signal()
    tiles_loaded = Signal()  # une tuile vient d'apparaître
    load_failed = Signal(str)  # première erreur de lecture, pour le bandeau

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        style: ViewerStyle | None = None,
        cache_tiles: int = DEFAULT_CACHE_TILES,
        threads: int = 4,
    ) -> None:
        super().__init__(parent)
        self._style = style or ViewerStyle()
        self._cache_tiles = cache_tiles
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setBackgroundBrush(self._style.background)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._signals = _TileSignals()  # sans parent : survit aux lectures en cours
        self._signals.done.connect(self._on_tile_done)
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(max(1, threads))

        self._generation = 0
        self._disposed = False
        self._tasks: dict[tuple[str, tuple[int, int, int]], _TileTask] = {}
        self._layers: dict[str, _Layer] = {}
        self._canvas: QGraphicsRectItem | None = None
        self._image_rect = QRectF()
        self._zoom = 1.0
        self._rotation = 0.0
        self._center = QPointF()
        self._fit_mode = True
        self._crisp = False
        self._tools: list[ViewTool] = []
        self._pan_last: QPoint | None = None
        self._tool_grab: ViewTool | None = None
        self._failed_reported = False

    # --- source et calques ---------------------------------------------------------------

    def set_source(self, source: TileSource | None) -> None:
        """Remplace l'image affichée (et retire les calques) ; `None` vide la visionneuse."""
        self._disposed = False
        self._generation += 1
        for layer in self._layers.values():
            self._clear_layer_items(layer)
        self._layers.clear()
        if self._canvas is not None:
            self._scene.removeItem(self._canvas)
            self._canvas = None
        self._failed_reported = False
        if source is None:
            self._image_rect = QRectF()
            self._scene.setSceneRect(QRectF())
            return
        level0 = source.levels[0]
        self._image_rect = QRectF(0, 0, level0.width, level0.height)
        pad = max(level0.width, level0.height)
        self._scene.setSceneRect(self._image_rect.adjusted(-pad, -pad, pad, pad))
        self._canvas = self._scene.addRect(self._image_rect, Qt.PenStyle.NoPen, self._style.canvas)
        self._canvas.setZValue(_BASE_Z - 100)
        self._layers["image"] = _Layer(
            "image", source, z=_BASE_Z, opacity=1.0, visible=True, cache_tiles=self._cache_tiles
        )
        self.fit()

    def add_layer(
        self, name: str, source: TileSource, *, opacity: float = 1.0, visible: bool = False
    ) -> None:
        """Calque de même géométrie que l'image (niveau 0 de même taille)."""
        if "image" not in self._layers:
            raise RuntimeError("no image loaded")
        if name in self._layers:
            self.remove_layer(name)
        self._layers[name] = _Layer(
            name,
            source,
            z=_LAYER_Z + len(self._layers),
            opacity=opacity,
            visible=visible,
            cache_tiles=self._cache_tiles,
        )
        self._refresh()

    def remove_layer(self, name: str) -> None:
        layer = self._layers.pop(name, None)
        if layer is not None and name != "image":
            self._clear_layer_items(layer)

    def set_layer_visible(self, name: str, visible: bool) -> None:
        layer = self._layers.get(name)
        if layer is None:
            return
        layer.visible = visible
        for item in layer.items.values():
            item.setVisible(visible)
        self._refresh()

    def layer_names(self) -> list[str]:
        return [n for n in self._layers if n != "image"]

    def add_scene_item(self, item: QGraphicsItem, z: float = 1000.0) -> None:
        """Élément de dessin au-dessus des tuiles (coordonnées de l'image)."""
        item.setZValue(z)
        self._scene.addItem(item)

    def add_tool(self, tool: ViewTool) -> None:
        self._tools.append(tool)

    def dispose(self) -> None:
        """Arrête les lectures en cours ; à appeler avant de détruire la visionneuse."""
        self._disposed = True
        self._generation += 1
        self._pool.clear()
        self._pool.waitForDone(5000)
        self._tasks.clear()
        for layer in self._layers.values():
            layer.pending.clear()

    # --- état de la vue ------------------------------------------------------------------

    @property
    def image_rect(self) -> QRectF:
        return QRectF(self._image_rect)

    @property
    def zoom(self) -> float:
        """Pixels d'écran par pixel d'image."""
        return self._zoom

    @property
    def view_rotation(self) -> float:
        """Rotation de la vue, en degrés dans le sens horaire."""
        return self._rotation

    @property
    def center(self) -> QPointF:
        return QPointF(self._center)

    @property
    def is_fit(self) -> bool:
        return self._fit_mode

    def level_for_zoom(self, zoom: float, layer: str = "image") -> int:
        """Niveau affiché à ce zoom : le plus réduit dont les pixels restent au moins aussi
        gros qu'un pixel d'écran."""
        src = self._layers[layer].source
        w0 = src.levels[0].width
        best = 0
        for k, lvl in enumerate(src.levels):
            if lvl.width > 0 and (w0 / lvl.width) <= 1.0 / max(zoom, 1e-9) + 1e-9:
                best = k
        return best

    def cache_size(self, layer: str = "image") -> int:
        return len(self._layers[layer].cache)

    def pending_count(self) -> int:
        return sum(len(layer.pending) for layer in self._layers.values())

    def tile_items(self, layer: str = "image") -> dict[tuple[int, int, int], QGraphicsPixmapItem]:
        return dict(self._layers[layer].items)

    def visible_scene_rect(self) -> QRectF:
        return self.mapToScene(self.viewport().rect()).boundingRect()

    # --- commandes -----------------------------------------------------------------------

    def fit(self) -> None:
        """Image entière dans la fenêtre."""
        if self._image_rect.isEmpty():
            return
        w, h = self._image_rect.width(), self._image_rect.height()
        rad = math.radians(self._rotation)
        bw = w * abs(math.cos(rad)) + h * abs(math.sin(rad))
        bh = w * abs(math.sin(rad)) + h * abs(math.cos(rad))
        vw, vh = max(self.viewport().width(), 1), max(self.viewport().height(), 1)
        self._zoom = min(vw / bw, vh / bh) * FIT_MARGIN
        self._center = self._image_rect.center()
        self._fit_mode = True
        self._apply()

    def zoom_100(self) -> None:
        """Un pixel d'image par pixel d'écran, autour du centre de la vue."""
        self.set_zoom(1.0)

    def set_zoom(self, zoom: float, anchor: QPoint | None = None) -> None:
        """Zoom ; `anchor` (pixels du viewport) reste fixe à l'écran (par défaut : le centre)."""
        if self._image_rect.isEmpty():
            return
        zoom = min(max(zoom, self._min_zoom()), MAX_ZOOM)
        anchor = anchor if anchor is not None else self.viewport().rect().center()
        before = self.mapToScene(anchor)
        self._zoom = zoom
        self._fit_mode = False
        self._apply()
        after = self.mapToScene(anchor)
        self._center += before - after
        self._apply()

    def set_view_rotation(self, degrees: float) -> None:
        """Fait tourner la vue autour de son centre, sans changer le zoom."""
        self._rotation = degrees
        self._apply()

    def center_on(self, point: QPointF) -> None:
        self._center = QPointF(point)
        self._fit_mode = False
        self._apply()

    def show_rect(self, rect: QRectF, *, margin: float = 0.3, max_zoom: float = 2.0) -> None:
        """Centre sur `rect` et zoome pour qu'il remplisse la vue avec une marge relative."""
        if rect.isEmpty():
            return
        rad = math.radians(self._rotation)
        bw = rect.width() * abs(math.cos(rad)) + rect.height() * abs(math.sin(rad))
        bh = rect.width() * abs(math.sin(rad)) + rect.height() * abs(math.cos(rad))
        vw, vh = max(self.viewport().width(), 1), max(self.viewport().height(), 1)
        zoom = min(vw / (bw * (1 + margin)), vh / (bh * (1 + margin)), max_zoom)
        self._zoom = min(max(zoom, self._min_zoom()), MAX_ZOOM)
        self._center = rect.center()
        self._fit_mode = False
        self._apply()

    def _min_zoom(self) -> float:
        if self._image_rect.isEmpty():
            return 1e-6
        longest = max(self._image_rect.width(), self._image_rect.height())
        return max(min(self.viewport().width(), self.viewport().height()) / (4 * longest), 1e-6)

    def _apply(self) -> None:
        transform = QTransform()
        transform.rotate(self._rotation)
        transform.scale(self._zoom, self._zoom)
        self.setTransform(transform)
        self.centerOn(self._center)
        self._center = self.mapToScene(self.viewport().rect().center())
        crisp = self._zoom >= _CRISP_ZOOM
        if crisp != self._crisp:
            self._crisp = crisp
            self._apply_smoothing()
        self._refresh()
        self.zoom_changed.emit(self._zoom)
        self.view_changed.emit()
        self.viewport().update()

    def _apply_smoothing(self) -> None:
        mode = (
            Qt.TransformationMode.FastTransformation
            if self._crisp
            else Qt.TransformationMode.SmoothTransformation
        )
        for layer in self._layers.values():
            for item in layer.items.values():
                item.setTransformationMode(mode)

    # --- tuiles --------------------------------------------------------------------------

    def _level_scale(self, layer: _Layer, level: int) -> tuple[float, float]:
        l0, lk = layer.source.levels[0], layer.source.levels[level]
        return l0.width / lk.width, l0.height / lk.height

    def _tile_range(
        self, layer: _Layer, level: int, rect: QRectF, ring: int
    ) -> list[tuple[int, int, int]]:
        lk = layer.source.levels[level]
        sx, sy = self._level_scale(layer, level)
        th, tw = layer.source.tile_size
        x0, x1 = rect.left() / sx, rect.right() / sx
        y0, y1 = rect.top() / sy, rect.bottom() / sy
        tx0 = max(int(math.floor(x0 / tw)) - ring, 0)
        tx1 = min(int(math.floor(max(x1 - 1e-6, x0) / tw)) + ring, lk.tiles_x - 1)
        ty0 = max(int(math.floor(y0 / th)) - ring, 0)
        ty1 = min(int(math.floor(max(y1 - 1e-6, y0) / th)) + ring, lk.tiles_y - 1)
        return [(level, tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]

    def _refresh(self) -> None:
        """Calcule les tuiles voulues de chaque calque, demande les manquantes et nettoie."""
        if self._image_rect.isEmpty():
            return
        visible = self.visible_scene_rect().intersected(self._image_rect)
        for layer in self._layers.values():
            if not layer.visible:
                layer.wanted = frozenset()
                continue
            base = layer.base_level
            level = self.level_for_zoom(self._zoom, layer.name)
            layer.target_level = level
            wanted: set[tuple[int, int, int]] = set()
            if not visible.isEmpty():
                core = self._tile_range(layer, level, visible, 0)
                ring = self._tile_range(layer, level, visible, 1)
                wanted.update(ring if len(ring) <= 80 else core)
                layer.cache.capacity = max(self._cache_tiles, 2 * len(wanted))
            # Niveau le plus grossier : toujours voulu (l'image apparaît tout de suite).
            lb = layer.source.levels[base]
            wanted.update((base, tx, ty) for ty in range(lb.tiles_y) for tx in range(lb.tiles_x))
            layer.wanted = frozenset(wanted)
            # Le niveau grossier d'abord : l'image apparaît avant d'être affinée.
            for key in sorted(wanted, key=lambda k: 0 if k[0] == base else 1):
                self._ensure_tile(layer, key)
            self._prune(layer)

    def _ensure_tile(self, layer: _Layer, key: tuple[int, int, int]) -> None:
        if self._disposed or key in layer.items or key in layer.pending or key in layer.failed:
            return
        pixmap = layer.cache.get(key)
        if pixmap is not None:
            self._place_item(layer, key, pixmap)
            return
        layer.pending.add(key)
        task = _TileTask(self, self._generation, layer, key)
        self._tasks[(layer.name, key)] = task
        self._pool.start(task)

    def _place_item(self, layer: _Layer, key: tuple[int, int, int], pixmap: QPixmap) -> None:
        level, tx, ty = key
        sx, sy = self._level_scale(layer, level)
        th, tw = layer.source.tile_size
        item = QGraphicsPixmapItem(pixmap)
        item.setTransformationMode(
            Qt.TransformationMode.FastTransformation
            if self._crisp
            else Qt.TransformationMode.SmoothTransformation
        )
        item.setPos(tx * tw * sx, ty * th * sy)
        item.setTransform(QTransform.fromScale(sx, sy))
        item.setZValue(layer.z - level * 0.01)
        item.setOpacity(layer.opacity)
        item.setVisible(layer.visible)
        self._scene.addItem(item)
        layer.items[key] = item

    def _on_tile_done(self, gen: int, name: str, key: object, image: object, error: str) -> None:
        layer = self._layers.get(name)
        if isinstance(key, tuple):
            self._tasks.pop((name, key), None)
        if gen != self._generation or layer is None:
            return
        assert isinstance(key, tuple)
        layer.pending.discard(key)
        if error:
            layer.failed.add(key)
            if not self._failed_reported:
                self._failed_reported = True
                self.load_failed.emit(error)
            return
        if not isinstance(image, QImage):
            # Abandonnée avant lecture : à redemander si elle redevient utile.
            if key in layer.wanted:
                self._ensure_tile(layer, key)
            return
        pixmap = QPixmap.fromImage(image)
        layer.cache.put(key, pixmap)
        if key in layer.wanted and key not in layer.items:
            self._place_item(layer, key, pixmap)
        self._prune(layer)
        self.tiles_loaded.emit()
        self.viewport().update()

    def _prune(self, layer: _Layer) -> None:
        """Retire les tuiles hors champ ; les tuiles d'un autre niveau que le niveau voulu servent
        d'attente et partent quand celui-ci est complet. Le niveau grossier reste dessous."""
        base = layer.base_level
        target = layer.target_level
        complete = all(
            k in layer.items or k in layer.failed for k in layer.wanted if k[0] == target
        )
        for key in list(layer.items):
            level = key[0]
            if level == base:
                continue
            stale = (key not in layer.wanted) if level == target else complete
            if stale:
                self._scene.removeItem(layer.items.pop(key))

    def _clear_layer_items(self, layer: _Layer) -> None:
        for item in layer.items.values():
            self._scene.removeItem(item)
        layer.items.clear()
        layer.pending.clear()
        layer.wanted = frozenset()

    # --- événements ----------------------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:
        self.dispose()
        super().closeEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._image_rect.isEmpty():
            return
        if self._fit_mode:
            self.fit()
        else:
            self._apply()

    def wheelEvent(self, event: QWheelEvent) -> None:
        steps = event.angleDelta().y() / 120.0
        if steps == 0 or self._image_rect.isEmpty():
            event.ignore()
            return
        self.set_zoom(self._zoom * ZOOM_STEP**steps, event.position().toPoint())
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = self.mapToScene(event.position().toPoint())
        for tool in self._tools:
            if tool.press(pos, event.button(), event.modifiers()):
                self._tool_grab = tool
                event.accept()
                return
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._pan_last = event.position().toPoint()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        point = event.position().toPoint()
        pos = self.mapToScene(point)
        if self._tool_grab is not None and self._tool_grab.move(
            pos, event.buttons(), event.modifiers()
        ):
            event.accept()
            return
        if self._pan_last is not None:
            delta = self.mapToScene(self._pan_last) - pos
            self._pan_last = point
            self._center += delta
            self._fit_mode = False
            self._apply()
            event.accept()
            return
        cursor: Qt.CursorShape | None = None
        for tool in self._tools:
            cursor = tool.cursor_at(pos)
            if cursor is not None:
                break
        if cursor is None:
            self.viewport().unsetCursor()
        else:
            self.viewport().setCursor(cursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        pos = self.mapToScene(event.position().toPoint())
        if self._tool_grab is not None:
            tool, self._tool_grab = self._tool_grab, None
            tool.release(pos, event.button(), event.modifiers())
            event.accept()
            return
        if self._pan_last is not None:
            self._pan_last = None
            self.viewport().unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)
