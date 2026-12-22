"""Fixed framing marks over the live view (`master` mode): margin lines and the
circle of the number's first face.

A coin kept inside the lines keeps the smallest margin its frame needs all around
it. Nothing here looks at the frames: the geometry is worked out once and only
again when the displayed size, the rotation, the colour or the first face changes.
"""

from __future__ import annotations

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap

from scanassistant.core.coin_centering import FLOOR_MARGIN_PCT

_FLOOR = FLOOR_MARGIN_PCT / 100
_DASH_PX = 7.0
_LINE_ALPHA, _RING_ALPHA, _HALO_ALPHA = 170, 190, 90


def line_inset(height: float) -> float:
    """Distance from each edge to its margin line: the margin of the largest coin
    that fits in the height with that margin above and below."""
    return height * _FLOOR / (1 + 2 * _FLOOR)


class MarksDrawing:
    """The marks prepared for one display geometry, laid over each frame."""

    def __init__(self) -> None:
        self._key: tuple | None = None
        self._lines: list[QLineF] = []
        self._pens: list[QPen] = []
        self._ring: tuple[QPointF, QPixmap] | None = None  # drawn once, then copied
        self.prepared = 0  # times the marks were worked out

    def draw(
        self,
        painter: QPainter,
        target: QRectF,
        color: QColor,
        reference: tuple[float, float, float] | None,
    ) -> None:
        """`target` is the displayed image; `reference` is (x, y, radius) as shares
        of its width, height and height, already turned like the picture."""
        ratio = painter.device().devicePixelRatioF()
        key = (target.getRect(), color.rgba(), reference, ratio)
        if key != self._key:
            self._prepare(target, color, reference, ratio)
            self._key = key
        painter.save()
        if self._ring is not None:
            painter.drawPixmap(*self._ring)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        for pen in self._pens:
            painter.setPen(pen)
            painter.drawLines(self._lines)
        painter.restore()

    def _prepare(
        self,
        target: QRectF,
        color: QColor,
        reference: tuple[float, float, float] | None,
        ratio: float,
    ) -> None:
        self.prepared += 1
        inset = line_inset(target.height())
        # Whole pixels plus a half: a 1 px line then falls on one row of pixels.
        left, right = int(target.left() + inset) + 0.5, int(target.right() - inset) - 0.5
        top, bottom = int(target.top() + inset) + 0.5, int(target.bottom() - inset) - 0.5
        self._lines = [
            QLineF(left, target.top(), left, target.bottom()),
            QLineF(right, target.top(), right, target.bottom()),
            QLineF(target.left(), top, target.right(), top),
            QLineF(target.left(), bottom, target.right(), bottom),
        ]
        halo = QColor(0, 0, 0, _HALO_ALPHA)
        self._pens = [_dashed(halo, 3), _dashed(_faded(color, _LINE_ALPHA), 1)]
        self._ring = None
        if reference is not None:
            x, y, radius = reference
            centre = QPointF(target.left() + x * target.width(), target.top() + y * target.height())
            pens = [QPen(halo, 3), QPen(_faded(color, _RING_ALPHA), 1)]
            self._ring = _ring_pixmap(centre, radius * target.height(), pens, ratio)


def _ring_pixmap(
    centre: QPointF, radius: float, pens: list[QPen], ratio: float
) -> tuple[QPointF, QPixmap]:
    """The circle on a transparent picture of its own, and where to lay it: an
    antialiased circle costs several times more to stroke than to copy."""
    corner = QPointF(int(centre.x() - radius) - 3, int(centre.y() - radius) - 3)
    side = int(2 * radius) + 8
    pixmap = QPixmap(int(side * ratio), int(side * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    for pen in pens:
        painter.setPen(pen)
        painter.drawEllipse(centre - corner, radius, radius)
    painter.end()
    return corner, pixmap


def _dashed(color: QColor, width: int) -> QPen:
    pen = QPen(color, width)
    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    pen.setDashPattern([_DASH_PX / width, _DASH_PX / width])  # counted in pen widths
    return pen


def _faded(color: QColor, alpha: int) -> QColor:
    faded = QColor(color)
    faded.setAlpha(alpha)
    return faded
