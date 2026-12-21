"""Cadrage générique : cadre libre incliné, poignées, redressement, repères, marges égales.

Module générique, sans texte ni couleur propres à ScanAssistant (couleurs par `FramingStyle`,
libellé de l'angle par un rappel). Il se superpose à une `TiledImageView` (outil de souris et
élément de dessin), et sa géométrie pure (zones de saisie, déplacement d'un côté ou d'un coin,
limite par un rectangle, repères) sert aussi à l'aperçu de capture (`PreviewArea`).

Convention : repère image (y vers le bas), angle positif dans le sens horaire à l'écran, comme
`imaging.geometry.FrameGeometry.angle_deg`. Le cadre est exprimé dans les pixels de l'image ; la
vue tourne de `quarts * 90 - angle` pour que le cadre incliné de `angle` paraisse droit. Les
touches Ctrl+flèches et la ligne tracée au clic droit règlent le même angle.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Protocol, TypeVar

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem, QStyleOptionGraphicsItem, QWidget

from scanassistant.imaging.geometry import FrameGeometry, line_angle_deg

if TYPE_CHECKING:
    from scanassistant.gui.widgets.tiled_image_view import TiledImageView


class _FrameLike(Protocol):
    @property
    def x(self) -> float: ...
    @property
    def y(self) -> float: ...
    @property
    def width(self) -> float: ...
    @property
    def height(self) -> float: ...
    @property
    def angle_deg(self) -> float: ...


F = TypeVar("F", bound=_FrameLike)

Rect = tuple[float, float, float, float]  # x, y, largeur, hauteur

MAX_ANGLE_DEG = 45.0
LINE_MIN_SCREEN_PX = 12.0
HANDLE_SCREEN_PX = 10.0

EDGE_TOLERANCE_SCREEN_PX = 10
MIN_FRAME_SIZE_PX = 20
# How far a manually dragged crop may overflow past the image edge, as a
# multiple of the image's own width/height, generous enough to grab and
# adjust a corner comfortably outside the negative, still short of the
# unbounded "several times the image's own size" a fast drag produced
# before this existed (operator-reported, 2026-08-13).
OVERFLOW_FACTOR = 1.0
CURSOR_BY_ZONE = {
    "n": Qt.CursorShape.SizeVerCursor,
    "s": Qt.CursorShape.SizeVerCursor,
    "e": Qt.CursorShape.SizeHorCursor,
    "w": Qt.CursorShape.SizeHorCursor,
    "ne": Qt.CursorShape.SizeBDiagCursor,
    "sw": Qt.CursorShape.SizeBDiagCursor,
    "nw": Qt.CursorShape.SizeFDiagCursor,
    "se": Qt.CursorShape.SizeFDiagCursor,
    "move": Qt.CursorShape.SizeAllCursor,
}


# --- Géométrie pure du cadre (partagée avec l'aperçu de capture) ------------------------------


def to_local_point(point: QPointF, frame: F) -> QPointF:
    """`point` (pixmap space) relative to the frame's own center, with the
    frame's deskew rotation undone, i.e. in the same axis-aligned space
    `frame.x/y/width/height` already describe."""
    cx, cy = frame.x + frame.width / 2, frame.y + frame.height / 2
    dx, dy = point.x() - cx, point.y() - cy
    angle = -math.radians(frame.angle_deg)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    return QPointF(dx * cos_a - dy * sin_a, dx * sin_a + dy * cos_a)


def rotate_vector(dx: float, dy: float, angle_deg: float) -> tuple[float, float]:
    angle = math.radians(angle_deg)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    return dx * cos_a - dy * sin_a, dx * sin_a + dy * cos_a


def hit_zone(point: QPointF, frame: F, *, tolerance: float) -> str | None:
    """Which part of `frame` a (pixmap-space) point is over: `None` (outside,
    beyond tolerance), an edge/corner code ("n"/"se"/…) within `tolerance` of
    that edge, or `"move"` for the interior."""
    local = to_local_point(point, frame)
    half_w, half_h = frame.width / 2, frame.height / 2
    if not (
        -half_w - tolerance <= local.x() <= half_w + tolerance
        and -half_h - tolerance <= local.y() <= half_h + tolerance
    ):
        return None
    near_west = abs(local.x() - (-half_w)) <= tolerance
    near_east = abs(local.x() - half_w) <= tolerance
    near_north = abs(local.y() - (-half_h)) <= tolerance
    near_south = abs(local.y() - half_h) <= tolerance
    vertical = "n" if near_north else "s" if near_south else ""
    horizontal = "w" if near_west else "e" if near_east else ""
    zone = vertical + horizontal
    return zone or "move"


def drag_frame(
    start_frame: F,
    zone: str,
    start_point: QPointF,
    current_point: QPointF,
    *,
    constrain_axis: bool = False,
    bounds: tuple[float, float],
) -> F:
    """The frame that results from dragging `zone` from `start_point` to
    `current_point` (both pixmap space), starting from `start_frame`.

    `constrain_axis` (Shift held, "move" only, same convention as other
    image editors): locks the drag to whichever of horizontal/vertical had
    the larger movement since the press, zeroing the other, lets an
    operator nudge a crop along one line without a slightly unsteady hand
    drifting it off-axis.

    `bounds` (pixmap width/height, same space as `x`/`y`/`width`/`height`):
    a manual drag may still overflow past the image edge on any side, an
    operator request (2026-08-13, revising this clamp's first cut the same
    day): pulling a corner temporarily outside the negative is a real part
    of how a crop gets adjusted, not a mistake to prevent outright. Only
    the runaway case reported originally (several times the image's own
    size, from a fast drag with no limit at all) is bounded: each side may
    overflow by at most one image's own width/height (`OVERFLOW_FACTOR`),
    never unbounded. Automatic detection (`imaging.framing`) is a
    completely separate code path, never routed through this function,
    unaffected either way, always confined to the negative. Clamped on the
    *axis-aligned* box only, ignoring `angle_deg`'s own footprint (a small
    deskew, never the coarse 0/90/180/270 rotation, a separate mechanism
    entirely), exactly matching every other place this frame's bounds
    already get treated as its plain x/y/width/height."""
    bounds_width, bounds_height = bounds
    margin_x = bounds_width * OVERFLOW_FACTOR
    margin_y = bounds_height * OVERFLOW_FACTOR
    if zone == "move":
        dx = current_point.x() - start_point.x()
        dy = current_point.y() - start_point.y()
        if constrain_axis:
            if abs(dx) >= abs(dy):
                dy = 0.0
            else:
                dx = 0.0
        # Position only, size unchanged, pinned against whichever margin
        # it would otherwise cross, never shrunk (a frame already larger
        # than the image, however it got that way, stays that size while
        # moved).
        x_min, x_max = -margin_x, bounds_width + margin_x - start_frame.width
        y_min, y_max = -margin_y, bounds_height + margin_y - start_frame.height
        x = min(max(start_frame.x + dx, x_min), max(x_min, x_max))
        y = min(max(start_frame.y + dy, y_min), max(y_min, y_max))
        return replace(start_frame, x=x, y=y)

    local_start = to_local_point(start_point, start_frame)
    local_current = to_local_point(current_point, start_frame)
    ldx = local_current.x() - local_start.x()
    ldy = local_current.y() - local_start.y()

    width, height = start_frame.width, start_frame.height
    center_shift_x, center_shift_y = 0.0, 0.0
    if "w" in zone:
        width = start_frame.width - ldx
        center_shift_x = ldx / 2
    elif "e" in zone:
        width = start_frame.width + ldx
        center_shift_x = ldx / 2
    if "n" in zone:
        height = start_frame.height - ldy
        center_shift_y = ldy / 2
    elif "s" in zone:
        height = start_frame.height + ldy
        center_shift_y = ldy / 2

    width = max(MIN_FRAME_SIZE_PX, width)
    height = max(MIN_FRAME_SIZE_PX, height)
    shift_x, shift_y = rotate_vector(center_shift_x, center_shift_y, start_frame.angle_deg)
    old_center_x = start_frame.x + start_frame.width / 2
    old_center_y = start_frame.y + start_frame.height / 2
    x = old_center_x + shift_x - width / 2
    y = old_center_y + shift_y - height / 2

    # Clamp only the edge(s) actually being dragged, to the overflow margin
    # it would otherwise cross, the other, fixed edge (already within
    # bounds by construction: every prior drag went through this same
    # clamp) never moves just because its opposite edge got capped.
    if "w" in zone:
        x = max(x, -margin_x)
        width = (start_frame.x + start_frame.width) - x
    elif "e" in zone:
        width = min(x + width, bounds_width + margin_x) - x
    if "n" in zone:
        y = max(y, -margin_y)
        height = (start_frame.y + start_frame.height) - y
    elif "s" in zone:
        height = min(y + height, bounds_height + margin_y) - y
    width = max(MIN_FRAME_SIZE_PX, width)
    height = max(MIN_FRAME_SIZE_PX, height)

    return replace(start_frame, x=x, y=y, width=width, height=height)


# --- Géométrie pure : limites, repères, marges égales ----------------------------------------


def frame_corners(frame: _FrameLike) -> list[QPointF]:
    """Les quatre coins (haut gauche, haut droit, bas droit, bas gauche), cadre incliné compris."""
    cx, cy = frame.x + frame.width / 2, frame.y + frame.height / 2
    corners = []
    for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        dx, dy = rotate_vector(sx * frame.width / 2, sy * frame.height / 2, frame.angle_deg)
        corners.append(QPointF(cx + dx, cy + dy))
    return corners


def frame_bbox(frame: _FrameLike) -> Rect:
    """Rectangle droit qui contient le cadre incliné."""
    pts = frame_corners(frame)
    xs, ys = [p.x() for p in pts], [p.y() for p in pts]
    return (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def frame_inside(frame: _FrameLike, rect: Rect, eps: float = 1e-6) -> bool:
    """Les quatre coins sont dans `rect`."""
    x, y, w, h = frame_bbox(frame)
    rx, ry, rw, rh = rect
    return x >= rx - eps and y >= ry - eps and x + w <= rx + rw + eps and y + h <= ry + rh + eps


def fit_into_rect(frame: F, rect: Rect) -> F:
    """Réduit le cadre autour de son centre s'il est trop grand, puis le décale dans `rect`."""
    bx, by, bw, bh = frame_bbox(frame)
    rx, ry, rw, rh = rect
    scale = min(1.0, rw / bw if bw > 0 else 1.0, rh / bh if bh > 0 else 1.0)
    width, height = frame.width * scale, frame.height * scale
    half_w, half_h = bw * scale / 2, bh * scale / 2
    cx = min(max(frame.x + frame.width / 2, rx + half_w), rx + rw - half_w)
    cy = min(max(frame.y + frame.height / 2, ry + half_h), ry + rh - half_h)
    return replace(frame, x=cx - width / 2, y=cy - height / 2, width=width, height=height)


def limit_to_rect(start: F, new: F, rect: Rect) -> F:
    """`new` si le cadre reste dans `rect`, sinon le plus loin atteint entre `start` et `new`
    (la poignée s'arrête au bord)."""
    if frame_inside(new, rect):
        return new
    if not frame_inside(start, rect):
        return fit_into_rect(new, rect)
    low, high = 0.0, 1.0
    for _ in range(24):
        mid = (low + high) / 2
        probe = replace(
            new,
            x=start.x + (new.x - start.x) * mid,
            y=start.y + (new.y - start.y) * mid,
            width=start.width + (new.width - start.width) * mid,
            height=start.height + (new.height - start.height) * mid,
        )
        if frame_inside(probe, rect):
            low = mid
        else:
            high = mid
    return replace(
        new,
        x=start.x + (new.x - start.x) * low,
        y=start.y + (new.y - start.y) * low,
        width=start.width + (new.width - start.width) * low,
        height=start.height + (new.height - start.height) * low,
    )


def expanded_frame(base: F, margin: float) -> F:
    """`base` agrandi de `margin` sur les quatre côtés (négatif : rétréci), même centre et angle."""
    return replace(
        base,
        x=base.x - margin,
        y=base.y - margin,
        width=base.width + 2 * margin,
        height=base.height + 2 * margin,
    )


def margin_drag_delta(
    start_frame: _FrameLike, zone: str, start: QPointF, current: QPointF
) -> float:
    """Variation de marge (vers l'extérieur) quand on tire `zone` de `start` à `current`."""
    a, b = to_local_point(start, start_frame), to_local_point(current, start_frame)
    ldx, ldy = b.x() - a.x(), b.y() - a.y()
    parts = []
    if "e" in zone:
        parts.append(ldx)
    if "w" in zone:
        parts.append(-ldx)
    if "s" in zone:
        parts.append(ldy)
    if "n" in zone:
        parts.append(-ldy)
    return sum(parts) / len(parts) if parts else 0.0


@dataclass(frozen=True)
class GridLine:
    p0: QPointF
    p1: QPointF
    dashed: bool


def grid_lines(rect: QRectF, divisions: int) -> list[GridLine]:
    """Repères d'un cadre : lignes pleines aux `k / divisions`, demi-lignes en pointillés entre
    elles. `divisions` = 0 : aucun repère."""
    if divisions <= 0:
        return []
    lines: list[GridLine] = []
    for k in range(1, 2 * divisions):
        t = k / (2 * divisions)
        dashed = k % 2 == 1
        x = rect.left() + rect.width() * t
        y = rect.top() + rect.height() * t
        lines.append(GridLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()), dashed))
        lines.append(GridLine(QPointF(rect.left(), y), QPointF(rect.right(), y), dashed))
    return lines


def cursor_for_zone(zone: str, view_rotation_deg: float) -> Qt.CursorShape:
    """Curseur d'une zone de saisie, tourné avec la vue (un côté haut paraît à gauche quand
    la vue a fait un quart de tour)."""
    if zone == "move":
        return Qt.CursorShape.SizeAllCursor
    base = {"e": 0, "se": 45, "s": 90, "sw": 135, "w": 180, "nw": 225, "n": 270, "ne": 315}[zone]
    angle = (base + view_rotation_deg) % 180
    step = int(round(angle / 45.0)) % 4
    return (
        Qt.CursorShape.SizeHorCursor,
        Qt.CursorShape.SizeFDiagCursor,
        Qt.CursorShape.SizeVerCursor,
        Qt.CursorShape.SizeBDiagCursor,
    )[step]


# --- Dessin ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class FramingStyle:
    """Couleurs injectées par l'application."""

    frame: QColor = field(default_factory=lambda: QColor("#5f9bd6"))
    line: QColor = field(default_factory=lambda: QColor("#e0a458"))
    grid: QColor = field(default_factory=lambda: QColor(236, 231, 223))
    outside: QColor = field(default_factory=lambda: QColor(0, 0, 0, 90))
    halo: QColor = field(default_factory=lambda: QColor(0, 0, 0, 170))
    object_outline: QColor = field(default_factory=lambda: QColor(236, 231, 223, 150))


class _FrameItem(QGraphicsItem):
    """Dessine le cadre, ses repères, la ligne tracée ; tailles constantes à l'écran."""

    def __init__(self, controller: FramingController) -> None:
        super().__init__()
        self._c = controller
        self._bounds = QRectF()
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def set_bounds(self, rect: QRectF) -> None:
        self.prepareGeometryChange()
        self._bounds = QRectF(rect)

    def boundingRect(self) -> QRectF:
        return self._bounds

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        c = self._c
        frame = c.frame
        if frame is None:
            return
        style = c.style
        px = 1.0 / max(c.view.zoom, 1e-9)  # unités de scène par pixel d'écran
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        outside = QPainterPath()
        outside.addRect(self._bounds)
        outside.addPolygon(QPolygonF([*frame_corners(frame), frame_corners(frame)[0]]))
        outside.setFillRule(Qt.FillRule.OddEvenFill)
        painter.fillPath(outside, style.outside)

        obj = c.object_frame
        if c.equal_margins and obj is not None:
            painter.save()
            self._to_frame(painter, obj)
            pen = QPen(style.object_outline)
            pen.setCosmetic(True)
            pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(-obj.width / 2, -obj.height / 2, obj.width, obj.height))
            painter.restore()

        painter.save()
        self._to_frame(painter, frame)
        rect = QRectF(-frame.width / 2, -frame.height / 2, frame.width, frame.height)
        self._draw_grid(painter, rect)
        halo = QPen(style.halo)
        halo.setCosmetic(True)
        halo.setWidthF(3.5)
        painter.setPen(halo)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
        pen = QPen(style.frame)
        pen.setCosmetic(True)
        pen.setWidthF(1.6)
        pen.setStyle(Qt.PenStyle.CustomDashLine)
        pen.setDashPattern([4.0, 3.0])
        painter.setPen(pen)
        painter.drawRect(rect)
        size = HANDLE_SCREEN_PX * px
        painter.setPen(Qt.PenStyle.NoPen)
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()):
            handle = QRectF(corner.x() - size / 2, corner.y() - size / 2, size, size)
            painter.setBrush(style.halo)
            painter.drawRect(handle.adjusted(-px, -px, px, px))
            painter.setBrush(style.frame)
            painter.drawRect(handle)
        painter.restore()

        line = c.traced_line
        if line is not None:
            self._draw_line(painter, line, px)

    def _to_frame(self, painter: QPainter, frame: _FrameLike) -> None:
        painter.translate(frame.x + frame.width / 2, frame.y + frame.height / 2)
        painter.rotate(frame.angle_deg)

    def _draw_grid(self, painter: QPainter, rect: QRectF) -> None:
        style = self._c.style
        for line in grid_lines(rect, self._c.grid):
            halo = QPen(style.halo)
            halo.setCosmetic(True)
            halo.setWidthF(2.4)
            painter.setPen(halo)
            painter.drawLine(line.p0, line.p1)
            color = QColor(style.grid)
            color.setAlpha(90 if line.dashed else 150)
            pen = QPen(color)
            pen.setCosmetic(True)
            pen.setWidthF(1.0)
            if line.dashed:
                pen.setStyle(Qt.PenStyle.CustomDashLine)
                pen.setDashPattern([3.0, 4.0])
            painter.setPen(pen)
            painter.drawLine(line.p0, line.p1)

    def _draw_line(self, painter: QPainter, line: tuple[QPointF, QPointF, str], px: float) -> None:
        style = self._c.style
        p0, p1, label = line
        halo = QPen(style.halo)
        halo.setCosmetic(True)
        halo.setWidthF(4.0)
        painter.setPen(halo)
        painter.drawLine(p0, p1)
        pen = QPen(style.line)
        pen.setCosmetic(True)
        pen.setWidthF(2.0)
        painter.setPen(pen)
        painter.drawLine(p0, p1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(style.line)
        for p in (p0, p1):
            painter.drawEllipse(p, 4 * px, 4 * px)
        if label:
            painter.save()
            painter.translate((p0.x() + p1.x()) / 2, (p0.y() + p1.y()) / 2)
            painter.rotate(-self._c.view.view_rotation)
            painter.scale(px, px)
            font = painter.font()
            font.setPixelSize(13)
            painter.setFont(font)
            painter.setPen(style.halo)
            painter.drawText(QPointF(1, -9), label)
            painter.setPen(style.line)
            painter.drawText(QPointF(0, -10), label)
            painter.restore()


# --- Contrôleur ------------------------------------------------------------------------------


class FramingController(QObject):
    """Cadre éditable sur une `TiledImageView` : état, souris, rotation, repères, marges égales.

    Le cadre vit dans les pixels de l'image. Sans limite, il peut déborder de l'image (jusqu'à
    une image de large). `set_limit` impose un rectangle que le cadre ne quitte jamais.
    """

    frame_changed = Signal(object)  # FrameGeometry, en continu pendant un glissement
    drag_finished = Signal()
    orientation_changed = Signal()  # quart de tour ou angle fin
    line_traced = Signal(float)  # angle déduit de la ligne, une fois relâchée

    def __init__(
        self,
        view: TiledImageView,
        *,
        style: FramingStyle | None = None,
        angle_label: Callable[[float, str], str] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent or view)
        self.view = view
        self.style = style or FramingStyle()
        self._angle_label = angle_label or (lambda angle, axis: f"{angle:+.2f}°")
        self._frame: FrameGeometry | None = None
        self._limit: Rect | None = None
        self._grid = 0
        self._equal = False
        self._object: FrameGeometry | None = None
        self._quarters = 0
        self._drag: tuple[str, QPointF, FrameGeometry] | None = None
        self._line_drag: tuple[QPointF, QPointF] | None = None
        self._line: tuple[QPointF, QPointF, str] | None = None
        self._item = _FrameItem(self)
        view.add_scene_item(self._item)
        view.add_tool(self)
        view.view_changed.connect(self._item.update)

    # --- état ----------------------------------------------------------------------------

    @property
    def frame(self) -> FrameGeometry | None:
        return self._frame

    @property
    def object_frame(self) -> FrameGeometry | None:
        return self._object

    @property
    def grid(self) -> int:
        return self._grid

    @property
    def equal_margins(self) -> bool:
        return self._equal

    @property
    def margin(self) -> float | None:
        """Marge commune en pixels, `None` sans l'option."""
        if not self._equal or self._object is None or self._frame is None:
            return None
        return (self._frame.width - self._object.width) / 2

    @property
    def quarter_turns(self) -> int:
        return self._quarters

    @property
    def angle_deg(self) -> float:
        return self._frame.angle_deg if self._frame is not None else 0.0

    @property
    def traced_line(self) -> tuple[QPointF, QPointF, str] | None:
        return self._line

    def attach_image(self) -> None:
        """À appeler quand la visionneuse change d'image : étendue du dessin."""
        self._item.set_bounds(self.view.sceneRect())

    def set_frame(self, frame: FrameGeometry | None) -> None:
        """Nouveau cadre (borné par la limite) ; avec les marges égales, il devient l'objet."""
        self.attach_image()
        if frame is not None and self._limit is not None:
            frame = fit_into_rect(frame, self._limit)
        self._frame = frame
        self._object = frame if self._equal else None
        self._sync_orientation()
        self._changed()

    def set_limit(self, rect: Rect | None) -> None:
        self._limit = rect
        if rect is not None and self._frame is not None:
            fitted = fit_into_rect(self._frame, rect)
            if fitted != self._frame:
                self._frame = fitted
                if self._equal:
                    self._object = fitted
                self._changed()

    def set_grid(self, divisions: int) -> None:
        self._grid = max(0, int(divisions))
        self._item.update()

    def set_equal_margins(self, enabled: bool) -> None:
        """Avec l'option, le cadre courant devient l'objet et les poignées règlent une marge
        commune autour de lui."""
        if enabled == self._equal:
            return
        self._equal = enabled
        self._object = self._frame if enabled else None
        self._changed()

    def set_angle(self, degrees: float) -> None:
        """Angle fin du cadre, borné à ±45°."""
        if self._frame is None:
            return
        angle = max(-MAX_ANGLE_DEG, min(MAX_ANGLE_DEG, float(degrees)))
        frame = replace(self._frame, angle_deg=angle)
        if self._equal and self._object is not None:
            margin = self.margin or 0.0
            self._object = replace(self._object, angle_deg=angle)
            frame = expanded_frame(self._object, margin)
        if self._limit is not None:
            frame = fit_into_rect(frame, self._limit)
            if self._equal and self._object is not None:
                self._object = expanded_frame(frame, -(self.margin or 0.0))
        self._frame = frame
        self._line = None
        self._sync_orientation()
        self.orientation_changed.emit()
        self._changed()

    def nudge_angle(self, delta: float) -> None:
        """Ctrl+flèches : même pas et même borne que la rotation du cadre en capture."""
        self.set_angle(self.angle_deg + delta)

    def rotate_quarter(self, direction: int = 1) -> None:
        """Quart de tour de l'image : `1` horaire, `-1` anti-horaire."""
        self._quarters = (self._quarters + direction) % 4
        self._line = None
        self._sync_orientation()
        if self.view.is_fit:
            self.view.fit()
        self.orientation_changed.emit()
        self._changed(emit=False)

    def set_quarter_turns(self, quarters: int) -> None:
        self._quarters = quarters % 4
        self._sync_orientation()
        self.orientation_changed.emit()

    def clear_line(self) -> None:
        self._line = None
        self._item.update()

    def _sync_orientation(self) -> None:
        self.view.set_view_rotation(self._quarters * 90.0 - self.angle_deg)

    def _changed(self, *, emit: bool = True) -> None:
        self._item.update()
        if emit and self._frame is not None:
            self.frame_changed.emit(self._frame)

    # --- souris (outil de la visionneuse) -------------------------------------------------

    def _tolerance(self) -> float:
        return EDGE_TOLERANCE_SCREEN_PX / max(self.view.zoom, 1e-9)

    def _zone_at(self, pos: QPointF) -> str | None:
        if self._frame is None:
            return None
        zone = hit_zone(pos, self._frame, tolerance=self._tolerance())
        return None if zone == "move" and self._equal else zone

    def press(self, pos: QPointF, button: Qt.MouseButton, modifiers: Qt.KeyboardModifier) -> bool:
        if self._frame is None:
            return False
        if button == Qt.MouseButton.RightButton:
            self._line_drag = (pos, pos)
            self._line = None
            return True
        if button != Qt.MouseButton.LeftButton:
            return False
        zone = self._zone_at(pos)
        if zone is None:
            return False
        self._drag = (zone, pos, self._frame)
        return True

    def move(self, pos: QPointF, buttons: Qt.MouseButton, modifiers: Qt.KeyboardModifier) -> bool:
        if self._line_drag is not None:
            start = self._line_drag[0]
            self._line_drag = (start, pos)
            self._line = (start, pos, self._line_text(start, pos))
            self._item.update()
            return True
        if self._drag is None or self._frame is None:
            return False
        zone, start_point, start_frame = self._drag
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        rect = self.view.image_rect
        if self._equal and self._object is not None:
            margin = (start_frame.width - self._object.width) / 2
            margin += margin_drag_delta(start_frame, zone, start_point, pos)
            floor = (MIN_FRAME_SIZE_PX - min(self._object.width, self._object.height)) / 2
            new = expanded_frame(self._object, max(margin, floor))
        else:
            new = drag_frame(
                start_frame,
                zone,
                start_point,
                pos,
                constrain_axis=shift,
                bounds=(rect.width(), rect.height()),
            )
        if self._limit is not None:
            new = limit_to_rect(start_frame, new, self._limit)
        self._frame = new
        self._changed()
        return True

    def release(self, pos: QPointF, button: Qt.MouseButton, modifiers: Qt.KeyboardModifier) -> bool:
        if self._line_drag is not None and button == Qt.MouseButton.RightButton:
            p0, p1 = self._line_drag
            self._line_drag = None
            angle = line_angle_deg(
                p0.x(), p0.y(), p1.x(), p1.y(), min_length=LINE_MIN_SCREEN_PX / self.view.zoom
            )
            if angle is None:
                self._line = None
                self._item.update()
                return True
            label = self._line_text(p0, p1)
            self.set_angle(angle)
            self._line = (p0, p1, label)  # `set_angle` l'efface : on la garde affichée
            self._item.update()
            self.line_traced.emit(angle)
            return True
        if self._drag is not None and button == Qt.MouseButton.LeftButton:
            self._drag = None
            self.drag_finished.emit()
            return True
        return False

    def cursor_at(self, pos: QPointF) -> Qt.CursorShape | None:
        zone = self._zone_at(pos)
        if zone is None:
            return None
        return cursor_for_zone(zone, self.view.view_rotation)

    def _line_text(self, p0: QPointF, p1: QPointF) -> str:
        angle = line_angle_deg(p0.x(), p0.y(), p1.x(), p1.y(), min_length=1e-9)
        if angle is None:
            return ""
        dx, dy = p1.x() - p0.x(), p1.y() - p0.y()
        raw = math.degrees(math.atan2(dy, dx))
        axis = "horizontal" if round(raw / 90.0) % 2 == 0 else "vertical"
        return self._angle_label(angle, axis)
