"""Live view overlay: remote framing aid for a tethered camera (D750, PTP/USB).

The camera's own rear screen goes dark as soon as it is connected in
PTP/USB mode — this widget is the replacement viewfinder. Sits over
`PreviewArea` as a small picture-in-picture vignette by default; clicking
it expands it to check focus in detail (mouse wheel to zoom, drag to
pan). `CaptureScreen` owns the `CameraController` and feeds frames/state
into this widget through plain method calls — this widget only reports
UI-originated intent (opacity/fps changed, toggle requested) back out
through signals, the same shape as `SliderField`/`ToggleSwitch`.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from functools import lru_cache

import numpy as np
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QImage,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QResizeEvent,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from scanassistant.camera.backend import LiveViewFrame
from scanassistant.config import LIVE_VIEW_FPS_CHOICES, CameraConfig
from scanassistant.gui.theme import (
    ACCENT,
    ACCENT_WARNING,
    BORDER,
    LIVE_VIEW_GUIDE_ALPHA_FULL,
    LIVE_VIEW_GUIDE_COLORS,
    LIVE_VIEW_GUIDE_HALO_ALPHA,
    LIVE_VIEW_GUIDE_HALO_ALPHA_FULL,
)
from scanassistant.gui.widgets.live_view_marks import MarksDrawing
from scanassistant.gui.widgets.slider_field import SliderField
from scanassistant.i18n import display_key, t
from scanassistant.journal.techlog import get_logger


def _floating_text_shadow() -> QGraphicsDropShadowEffect:
    """A soft black shadow behind overlay text/icons — QSS has no
    `text-shadow`, and these sit directly over the live video with no
    backing band, unlike normal chrome elsewhere in the app."""
    effect = QGraphicsDropShadowEffect()
    effect.setBlurRadius(6)
    effect.setOffset(0, 1)
    effect.setColor(QColor(0, 0, 0, 220))
    return effect


_COLLAPSED_WIDTH_FRACTION = 0.32
_EXPANDED_SIZE_FRACTION = 0.9
_ASPECT = 4 / 3
_MEASURED_FPS_WINDOW = 8  # rolling average over this many inter-frame gaps
_FPS_LABEL_UPDATE_INTERVAL_S = 1.0  # display refresh — separate from the averaging window itself
_ZOOM_MIN, _ZOOM_MAX = 1.0, 6.0
_ZOOM_STEP = 1.15
# Live view on but no image for this long: the badge and a centred label say so
# instead of leaving the last picture on screen as if it were current.
_NO_IMAGE_AFTER_S = 2.0
_NO_IMAGE_CHECK_INTERVAL_MS = 500
_NO_IMAGE_COLOR = "#f0b429"
_MIN_OPACITY_PERCENT = 15
_GUIDE_RETICLE_GAP = 5  # px left empty around the centre of the reticle
_GUIDE_RETICLE_MIN_ARM = 14
_GUIDE_DOT_RADIUS = 3
# Software-only brightening of the displayed live view: multiples of the
# light (about one stop per doubling), never sent to the camera.
GAIN_STEPS: tuple[int, ...] = (1, 2, 4, 8)
_GAIN_GAMMA = 2.2
# Stretching the vignette by its edges.
_RESIZE_MARGIN_PX = 6
_MIN_WIDTH_FRACTION = 0.15
_MIN_VIGNETTE_WIDTH_PX = 240


def _overlay_button_style(color: str) -> str:
    return (
        f"QPushButton {{ background: rgba(0, 0, 0, 120); border: 1px solid transparent;"
        f" border-radius: 4px; color: {color}; font-weight: bold; font-size: 10pt;"
        " padding: 0 7px; }"
        f" QPushButton:hover {{ color: {ACCENT}; }}"
        f" QPushButton:checked {{ color: {ACCENT_WARNING}; border-color: {ACCENT_WARNING}; }}"
    )


def _guide_color(color_name: str, alpha: int = 255) -> QColor:
    color = QColor(LIVE_VIEW_GUIDE_COLORS.get(color_name, LIVE_VIEW_GUIDE_COLORS["red"]))
    color.setAlpha(alpha)
    return color


def _draw_guide(painter: QPainter, rect: QRectF, symbol: str, color_name: str) -> None:
    """Centering symbol at the middle of `rect` (the displayed image): 1 px
    lines over a dark halo, readable on bright and dark images alike. Lines
    sit on the centre pixel. `full`: two light semi-transparent lines over
    the whole height and width, to square a subject up."""
    full = symbol == "full"
    color = _guide_color(color_name, LIVE_VIEW_GUIDE_ALPHA_FULL if full else 255)
    halo = QColor(0, 0, 0, LIVE_VIEW_GUIDE_HALO_ALPHA_FULL if full else LIVE_VIEW_GUIDE_HALO_ALPHA)
    cx = int(rect.center().x())
    cy = int(rect.center().y())
    left, right = int(rect.left()), int(rect.right())
    top, bottom = int(rect.top()), int(rect.bottom())
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    if symbol == "dot":
        centre = QPoint(cx, cy)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(centre, _GUIDE_DOT_RADIUS + 2, _GUIDE_DOT_RADIUS + 2)
        painter.setBrush(color)
        painter.drawEllipse(centre, _GUIDE_DOT_RADIUS, _GUIDE_DOT_RADIUS)
    else:
        if symbol == "reticle":
            arm = max(_GUIDE_RETICLE_MIN_ARM, int(min(rect.width(), rect.height()) * 0.1))
            gap = _GUIDE_RETICLE_GAP
            segments = [
                (cx - gap - arm, cy, cx - gap, cy),
                (cx + gap, cy, cx + gap + arm, cy),
                (cx, cy - gap - arm, cx, cy - gap),
                (cx, cy + gap, cx, cy + gap + arm),
            ]
        else:
            segments = [(left, cy, right, cy), (cx, top, cx, bottom)]
        for pen in (QPen(halo, 3), QPen(color, 1)):
            painter.setPen(pen)
            for x1, y1, x2, y2 in segments:
                painter.drawLine(x1, y1, x2, y2)
    painter.restore()


def resolve_guide_symbol(symbol: str, *, master: bool) -> str:
    """`auto` is the full cross in master mode and the plain cross otherwise."""
    if symbol == "auto":
        return "full" if master else "cross"
    return symbol


@lru_cache(maxsize=len(GAIN_STEPS))
def _gain_lut(gain: int) -> np.ndarray:
    """Maps 8-bit values to the same picture lit `gain` times as strongly:
    the multiplication is done on linear light, not on the encoded values."""
    x = np.arange(256, dtype=np.float64) / 255.0
    y = np.minimum(1.0, (x**_GAIN_GAMMA) * gain) ** (1.0 / _GAIN_GAMMA)
    return np.rint(y * 255.0).astype(np.uint8)


def brighten_rgb(rgb_bytes: bytes, gain: int) -> bytes:
    """`rgb_bytes` brightened `gain` times (see `_gain_lut`); `gain` 1 returns it as is."""
    if gain <= 1:
        return rgb_bytes
    lut = _gain_lut(gain)
    return lut[np.frombuffer(rgb_bytes, dtype=np.uint8)].tobytes()


def image_rect_in(target: QRectF, image_width: int, image_height: int) -> QRectF:
    """Largest rectangle of the image's aspect ratio centred in `target`."""
    if image_width <= 0 or image_height <= 0:
        return QRectF(target)
    scale = min(target.width() / image_width, target.height() / image_height)
    width, height = image_width * scale, image_height * scale
    return QRectF(
        target.x() + (target.width() - width) / 2,
        target.y() + (target.height() - height) / 2,
        width,
        height,
    )


def image_from_live_view_frame(frame: LiveViewFrame) -> QImage:
    """`QImage` copy of a `LiveViewFrame` — copied immediately: `rgb_bytes`
    is not guaranteed to outlive the frame it arrived with, and a `QImage`
    built straight from raw data only ever references that buffer."""
    image = QImage(
        frame.rgb_bytes, frame.width, frame.height, frame.width * 3, QImage.Format.Format_RGB888
    )
    return image.copy()


_CLICK_FOCUS = Qt.FocusPolicy.ClickFocus.value


def _row_width(row: QHBoxLayout, widgets: list[QWidget]) -> int:
    """Width these widgets need side by side in `row`, shown or not."""
    margins = row.contentsMargins()
    widths = (w.minimumSizeHint().expandedTo(w.minimumSize()).width() for w in widgets)
    return sum(widths) + row.spacing() * (len(widgets) - 1) + margins.left() + margins.right()


class _MeasuredFps:
    """Rolling average of real inter-frame arrival gaps — never the
    configured target, which the camera/USB link may not actually reach."""

    def __init__(self, window: int = _MEASURED_FPS_WINDOW) -> None:
        self._gaps: deque[float] = deque(maxlen=window)
        self._last_at: float | None = None

    def record(self, now: float) -> None:
        if self._last_at is not None and now > self._last_at:
            self._gaps.append(now - self._last_at)
        self._last_at = now

    def reset(self) -> None:
        self._gaps.clear()
        self._last_at = None

    def value(self) -> float | None:
        if not self._gaps:
            return None
        average_gap = sum(self._gaps) / len(self._gaps)
        return 1.0 / average_gap if average_gap > 0 else None


class _LiveViewStage(QWidget):
    """The image itself: displays the latest frame, handles expanded-mode
    zoom (wheel) and pan (drag), and — collapsed only — a drag anywhere on
    it moves the whole vignette instead (a plain click still expands it)."""

    clicked = Signal()
    panelDragMoved = Signal(QPointF)  # delta from the press point, global pixels
    panelDragFinished = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        guide: CameraConfig | None = None,
        is_master: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._pixmap: QPixmap | None = None
        # Read at each paint (three attribute reads): a change made in
        # Preferences or by the shortcut shows without any further wiring.
        self._guide = guide
        self._is_master = is_master
        self.expanded = False
        self.focus_zoomed = False  # the camera sends its 100 % crop
        self.marks = MarksDrawing()
        # (x, y, radius) of the first face in the frame as the camera sends it.
        self.reference: tuple[float, float, float] | None = None
        self._zoom = 1.0
        self._pan = QPointF(0.5, 0.5)  # normalized center of the visible crop
        self._drag_start: QPointF | None = None
        self._drag_start_pan: QPointF | None = None
        self._move_drag_start_global: QPointF | None = None
        self._move_dragged = False
        self._top_overlay: QWidget | None = None
        self._center_overlays: list[QWidget] = []
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_top_overlay(self, widget: QWidget) -> None:
        """A control bar (live badge/fps/close) drawn over the top edge of
        the image instead of a row taking up space above it — reparented
        here so it always tracks the stage's own size, the space it used to
        need going to the image itself instead."""
        self._top_overlay = widget
        widget.setParent(self)
        self._position_top_overlay()

    def set_center_overlay(self, widget: QWidget) -> None:
        """The "Capturing…" label, centered over the image — reparented
        here rather than left parentless (its previous state made it an
        unparented top-level widget: `show_capturing()` popped up a stray,
        unstyled little window at an arbitrary screen position instead of
        overlaying the live view)."""
        self._center_overlays.append(widget)
        widget.setParent(self)
        self._position_center_overlay()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._position_top_overlay()
        self._position_center_overlay()

    def _position_top_overlay(self) -> None:
        if self._top_overlay is None:
            return
        height = self._top_overlay.sizeHint().height()
        self._top_overlay.setGeometry(0, 0, self.width(), height)

    def _position_center_overlay(self) -> None:
        for overlay in self._center_overlays:
            overlay.setGeometry(0, 0, self.width(), self.height())

    def set_image(self, image: QImage) -> None:
        self._pixmap = QPixmap.fromImage(image)
        self.update()

    def reset_view(self) -> None:
        self._zoom = 1.0
        self._pan = QPointF(0.5, 0.5)

    def zoom_in(self) -> None:
        self._set_zoom(self._zoom * _ZOOM_STEP)

    def zoom_out(self) -> None:
        self._set_zoom(self._zoom / _ZOOM_STEP)

    def _set_zoom(self, zoom: float) -> None:
        self._zoom = max(_ZOOM_MIN, min(_ZOOM_MAX, zoom))
        self._clamp_pan()
        self.update()

    def _clamp_pan(self) -> None:
        half = 0.5 / self._zoom
        x = min(max(self._pan.x(), half), 1 - half) if half < 0.5 else 0.5
        y = min(max(self._pan.y(), half), 1 - half) if half < 0.5 else 0.5
        self._pan = QPointF(x, y)

    def source_rect(self) -> QRectF:
        """Visible crop of `_pixmap`, in its own pixel coordinates."""
        assert self._pixmap is not None
        width, height = self._pixmap.width(), self._pixmap.height()
        crop_w, crop_h = width / self._zoom, height / self._zoom
        cx, cy = self._pan.x() * width, self._pan.y() * height
        return QRectF(cx - crop_w / 2, cy - crop_h / 2, crop_w, crop_h)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        if self.expanded and self._zoom > 1.0:
            self._drag_start = event.position()
            self._drag_start_pan = QPointF(self._pan)
            event.accept()
            return
        if not self.expanded:
            self._move_drag_start_global = event.globalPosition()
            self._move_dragged = False
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_start is not None and self._drag_start_pan is not None and self._pixmap:
            delta = event.position() - self._drag_start
            # Dragging right/down should reveal what's to the left/above —
            # panning the crop the opposite way of the mouse motion.
            dx = -delta.x() / max(1, self.width()) / self._zoom
            dy = -delta.y() / max(1, self.height()) / self._zoom
            self._pan = QPointF(self._drag_start_pan.x() + dx, self._drag_start_pan.y() + dy)
            self._clamp_pan()
            self.update()
            event.accept()
            return
        if self._move_drag_start_global is not None:
            delta = event.globalPosition() - self._move_drag_start_global
            if abs(delta.x()) + abs(delta.y()) > 3:
                self._move_dragged = True
            self.panelDragMoved.emit(delta)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        was_panning = self._drag_start is not None
        was_moving = self._move_dragged
        self._drag_start = None
        self._drag_start_pan = None
        self._move_drag_start_global = None
        self._move_dragged = False
        if event.button() == Qt.MouseButton.LeftButton and not was_panning and not was_moving:
            self.clicked.emit()
        if was_moving:
            self.panelDragFinished.emit()
        event.accept()

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self.expanded:
            super().wheelEvent(event)
            return
        if event.angleDelta().y() > 0:
            self.zoom_in()
        else:
            self.zoom_out()
        event.accept()

    def image_rect(self) -> QRectF:
        """Where the image really sits on the stage (letterboxed: the stage
        is not always of the image's aspect ratio)."""
        target = QRectF(self.rect())
        if self._pixmap is None or self._pixmap.isNull():
            return target
        return image_rect_in(target, self._pixmap.width(), self._pixmap.height())

    def zoomed(self) -> bool:
        """Only part of the picture is shown: nothing drawn on it would mean anything."""
        return self.focus_zoomed or (self.expanded and self._zoom > 1.0)

    def master(self) -> bool:
        if self._is_master is None:
            return False
        try:
            return bool(self._is_master())
        except Exception:  # a failing mode probe only costs the marks
            get_logger().warning("live view: mode probe failed", exc_info=True)
            return False

    def guide_symbol(self) -> str:
        """The style actually drawn (`auto` resolved)."""
        guide = self._guide
        if guide is None:
            return "cross"
        return resolve_guide_symbol(guide.live_view_guide_symbol, master=self.master())

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(BORDER).darker(160))
        if self._pixmap is None or self._pixmap.isNull():
            return
        target = self.image_rect()
        if self.expanded and self._zoom > 1.0:
            painter.drawPixmap(target, self._pixmap, self.source_rect())
        else:
            scaled = self._pixmap.scaled(
                target.size().toSize(),
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawPixmap(int(target.x()), int(target.y()), scaled)
        guide = self._guide
        if guide is None or not guide.live_view_guide_visible or self.zoomed():
            return
        # Middle of the displayed image: unaffected by the 180 degree flip.
        _draw_guide(painter, target, self.guide_symbol(), guide.live_view_guide_color)
        if not self.master():
            return
        reference = self.reference
        if reference is not None and guide.live_view_rotate_180:
            reference = (1 - reference[0], 1 - reference[1], reference[2])
        self.marks.draw(painter, target, _guide_color(guide.live_view_guide_color), reference)


class LiveViewWidget(QWidget):
    toggleRequested = Signal()  # L key / on-widget toggle button
    opacityChanged = Signal(float)  # 0.0-1.0, already persisted to `camera_config`
    fpsChanged = Signal(object)  # int | None, already persisted to `camera_config`
    # Expand/collapse changes this widget's own preferred geometry
    # (`size_for()`), but resizing an absolutely-positioned overlay is the
    # parent's job (`CaptureScreen._reposition_live_view`) — it only ever
    # gets called on the parent's own resize otherwise, so without this
    # signal, expanding never actually grows the widget until some
    # unrelated resize happens to trigger one.
    expandedChanged = Signal(bool)
    closeRequested = Signal()  # × button — panel hidden until View menu / shortcut
    # Dragged to a new spot or stretched to a new size, already stored in `camera_config`.
    positionChanged = Signal()
    stretched = Signal()  # resized by an edge, once the drag ends
    guideToggled = Signal(bool)  # centering symbol shown/hidden, already stored in `camera_config`
    gainChanged = Signal(int)  # display-only brightening step (see `GAIN_STEPS`)
    focusZoomToggled = Signal(bool)  # camera-side 100% zoom requested / released

    def __init__(
        self,
        camera_config: CameraConfig,
        parent: QWidget | None = None,
        is_master: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._camera_config = camera_config
        self._gain = 1
        self._last_frame: LiveViewFrame | None = None
        self._last_container: QRectF | None = None
        self._resize_edges: tuple[int, int] | None = None
        self._resize_start_global: QPointF | None = None
        self._resize_start_geometry: QRectF | None = None
        self._measured_fps = _MeasuredFps()
        self._live = False
        self._capturing = False
        self._last_image_at = time.monotonic()
        self._no_image = False
        self._stall_timer = QTimer(self)
        self._stall_timer.setInterval(_NO_IMAGE_CHECK_INTERVAL_MS)
        self._stall_timer.timeout.connect(self.check_stall)
        self._drag_start_widget_pos: QPointF | None = None
        self._expanded_by_zoom_key = False

        self.stage = _LiveViewStage(guide=camera_config, is_master=is_master)
        self.stage.setToolTip(t("live_view.expand_tooltip"))
        self.stage.clicked.connect(self._on_stage_clicked)
        self.stage.panelDragMoved.connect(self._on_panel_drag_moved)
        self.stage.panelDragFinished.connect(self._on_panel_drag_finished)
        # Applied to the whole widget, not just `stage`: this is a plain
        # child overlay sitting on top of `PreviewArea`, not a top-level
        # window (`setWindowOpacity` wouldn't apply here) — fading the
        # whole thing is what actually lets the still preview underneath
        # show through, controls included.
        self._opacity_effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._opacity_effect)

        self.live_badge = QLabel(f"● {t('live_view.live_badge')}")
        self.live_badge.setStyleSheet("color: #e2685c; font-weight: bold; font-size: 9pt;")
        self.live_badge.setGraphicsEffect(_floating_text_shadow())
        self.live_badge.setVisible(False)

        self.capturing_label = QLabel(t("live_view.capturing"))
        self.capturing_label.setStyleSheet(
            "color: white; background: rgba(0, 0, 0, 160); font-weight: bold;"
        )
        self.capturing_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.capturing_label.setVisible(False)
        self.stage.set_center_overlay(self.capturing_label)

        self.no_image_label = QLabel(t("live_view.no_image"))
        self.no_image_label.setStyleSheet(
            f"color: {_NO_IMAGE_COLOR}; background: rgba(0, 0, 0, 120); "
            "font-weight: bold; font-size: 12pt;"
        )
        self.no_image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.no_image_label.setVisible(False)
        self.stage.set_center_overlay(self.no_image_label)

        self.fps_measured_label = QLabel(t("live_view.fps_measured_pending"))
        self.fps_measured_label.setStyleSheet("color: white; font-size: 8pt;")
        self.fps_measured_label.setGraphicsEffect(_floating_text_shadow())
        self._fps_label_updated_at: float | None = None

        self.fps_combo = QComboBox()
        self.fps_combo.addItem(t("live_view.fps_unlimited"), None)
        for choice in LIVE_VIEW_FPS_CHOICES:
            self.fps_combo.addItem(str(choice), choice)
        self._select_fps_combo(camera_config.live_view_fps)
        self.fps_combo.currentIndexChanged.connect(self._on_fps_combo_changed)

        # Floor above 0: at 0 the *whole* widget fades out (see
        # `_apply_opacity`), controls included — with nothing left visible
        # to click, there would be no way back short of editing
        # config.json by hand.
        self.opacity_slider = SliderField(_MIN_OPACITY_PERCENT, 100, decimals=0, default=100)
        self.opacity_slider.setValue(round(camera_config.live_view_opacity * 100))
        self.opacity_slider.committed.connect(self._on_opacity_committed)

        self.toggle_button = QPushButton("●")
        self.toggle_button.setToolTip(t("live_view.toggle_tooltip"))
        self.toggle_button.setProperty("role", "live-view-icon")
        self.toggle_button.setFixedWidth(28)
        self.toggle_button.clicked.connect(self.toggleRequested.emit)

        # Floating directly over the video, not on a backing band: no box,
        # a soft shadow instead (`_floating_text_shadow`) — same reasoning
        # as `live_badge`/`fps_measured_label` above.
        self.shrink_button = QPushButton("⤡")
        self.shrink_button.setToolTip(t("live_view.collapse_tooltip"))
        self.shrink_button.setFixedSize(24, 24)
        self.shrink_button.setStyleSheet(
            # The theme's button padding would push the glyph out of so small a button.
            "QPushButton { background: transparent; border: none; color: white;"
            " font-size: 12pt; padding: 0; }"
            f" QPushButton:hover {{ color: {ACCENT}; }}"
        )
        self.shrink_button.setGraphicsEffect(_floating_text_shadow())
        self.shrink_button.clicked.connect(self.collapse)
        self.shrink_button.setVisible(False)

        self.guide_button = self._overlay_text_button("+", t("live_view.guide_tooltip"))
        self.guide_button.setCheckable(True)
        self.guide_button.setChecked(camera_config.live_view_guide_visible)
        self.guide_button.clicked.connect(lambda _checked=False: self.toggle_guide())

        self.gain_button = self._overlay_text_button("", t("live_view.gain_tooltip"))
        self.gain_button.clicked.connect(self.cycle_gain)
        self._refresh_gain_button()

        self.focus_zoom_button = self._overlay_text_button(
            "100%", t("live_view.focus_zoom_tooltip")
        )
        self.focus_zoom_button.setCheckable(True)
        self.focus_zoom_button.toggled.connect(self._on_focus_zoom_toggled)
        self.focus_zoom_button.setVisible(False)

        # The one overlay control kept as a small filled shape rather than
        # a bare glyph — a close button floating with nothing but a shadow
        # reads as part of the image, not as something to click.
        self.close_button = QPushButton("×")
        self.close_button.setToolTip(t("live_view.close_tooltip"))
        self.close_button.setFixedSize(22, 22)
        self.close_button.setStyleSheet(
            "QPushButton { background: rgba(0, 0, 0, 110); border: none;"
            " border-radius: 11px; color: white; font-weight: bold; padding: 0; }"
            " QPushButton:hover { background: rgba(0, 0, 0, 170); }"
        )
        self.close_button.clicked.connect(self.closeRequested.emit)

        # No backing band: the global QSS fills every plain QWidget with
        # the app's opaque background, which would otherwise paint a grey
        # bar over the top of the video — floating text/icons carry their
        # own shadow or rond instead (see `_floating_text_shadow`,
        # `close_button`), so nothing is lost by making this transparent.
        top_overlay = QWidget()
        top_overlay.setStyleSheet("background: transparent;")
        top_row = QHBoxLayout(top_overlay)
        top_row.setContentsMargins(6, 3, 6, 3)
        top_row.addWidget(self.live_badge)
        top_row.addStretch(1)
        top_row.addWidget(self.fps_measured_label)
        top_row.addWidget(self.focus_zoom_button)
        top_row.addWidget(self.gain_button)
        top_row.addWidget(self.guide_button)
        top_row.addWidget(self.shrink_button)
        top_row.addWidget(self.close_button)
        self.stage.set_top_overlay(top_overlay)

        controls_row = QHBoxLayout()
        controls_row.addWidget(QLabel(t("live_view.fps_label")))
        controls_row.addWidget(self.fps_combo)
        controls_row.addWidget(QLabel(t("live_view.opacity_label")))
        controls_row.addWidget(self.opacity_slider, 1)
        controls_row.addWidget(self.toggle_button)
        self._controls_row = controls_row
        self._top_row = top_row
        # Set by a screen whose panel can be too small for its settings.
        self.hides_cramped_controls = False
        self._cramped = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            _RESIZE_MARGIN_PX, _RESIZE_MARGIN_PX, _RESIZE_MARGIN_PX, _RESIZE_MARGIN_PX
        )
        layout.setSpacing(4)
        layout.addWidget(self.stage, 1)
        layout.addLayout(controls_row)

        # Without this, a plain `QWidget` subclass never paints its own
        # stylesheet background/border (only its children) — same fix as
        # `conflict_panel`/`critical_banner` in `capture.py`.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"LiveViewWidget {{ background: #14171c; border: 1px solid {BORDER}; }}")
        self.expanded = False
        self.setMouseTracking(True)
        self._apply_opacity()
        self._keep_keys_on_screen()

    def _keep_keys_on_screen(self) -> None:
        """A click on a control of the panel leaves the keys to the screen; the opacity
        value, the one place to type, gives them back once entered."""
        for widget in self.findChildren(QWidget):
            if isinstance(widget, QLineEdit):
                widget.installEventFilter(self)
            else:
                widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.KeyPress or not isinstance(watched, QLineEdit):
            return super().eventFilter(watched, event)
        key = event.key()
        if key not in (
            Qt.Key.Key_Space,
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Escape,
        ):
            return super().eventFilter(watched, event)
        screen = self.parentWidget()
        while screen is not None and not screen.focusPolicy().value & _CLICK_FOCUS:
            screen = screen.parentWidget()
        if screen is None:
            watched.clearFocus()
            return True
        screen.setFocus()  # leaving the field enters what was typed
        if key == Qt.Key.Key_Space:
            QApplication.sendEvent(screen, event)
        return True

    @staticmethod
    def _overlay_text_button(text: str, tooltip: str) -> QPushButton:
        """A small text control over the video on a dim backing, so it reads
        as a button; lit in the warning colour while on."""
        button = QPushButton(text)
        button.setToolTip(tooltip)
        button.setMinimumHeight(22)
        button.setStyleSheet(_overlay_button_style("white"))
        return button

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self.hides_cramped_controls or self._cramped:
            self._fit_controls()

    def _fit_controls(self) -> None:
        """Settings that would be cut are hidden: the image and the close button stay."""
        room = self.width() - 2 * _RESIZE_MARGIN_PX
        settings = [
            self._controls_row.itemAt(i).widget() for i in range(self._controls_row.count())
        ]
        extras = [self.fps_measured_label, self.gain_button, self.guide_button]
        cramped = self.hides_cramped_controls and room < max(
            _row_width(self._controls_row, settings),
            _row_width(self._top_row, [self.live_badge, *extras, self.close_button]),
        )
        self._cramped = cramped
        for widget in (*settings, *extras):
            widget.setVisible(not cramped)
        if cramped:
            self.focus_zoom_button.setVisible(False)
        elif self.expanded:
            self.focus_zoom_button.setVisible(True)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        # Deferred to actually showing, not set once in `__init__`: a bare
        # `sizeHint()` measured before the widget is shown in its real
        # parent chain (and styled by the app's global stylesheet) doesn't
        # reliably match `fps_combo`'s own final rendered height.
        self.toggle_button.setFixedHeight(self.fps_combo.height())

    # --- fed by CaptureScreen from CameraController callbacks --------------

    def show_frame(self, frame: LiveViewFrame, *, now: float | None = None) -> None:
        self._last_frame = frame
        self._display(frame)
        current = time.monotonic() if now is None else now
        self._last_image_at = time.monotonic()
        self._set_no_image(False)
        self._measured_fps.record(current)
        # The rolling average (`_MeasuredFps`) already smooths the value
        # itself — this throttles how often the *label* repaints, since a
        # number changing every single frame reads as jittery noise rather
        # than a measurement, however stable the underlying value is.
        if (
            self._fps_label_updated_at is None
            or current - self._fps_label_updated_at >= _FPS_LABEL_UPDATE_INTERVAL_S
        ):
            self._fps_label_updated_at = current
            measured = self._measured_fps.value()
            self.fps_measured_label.setText(
                t("live_view.fps_measured", fps=measured)
                if measured is not None
                else t("live_view.fps_measured_pending")
            )

    def _display(self, frame: LiveViewFrame) -> None:
        """Puts `frame` on the stage, brightened by the display gain. Only the
        picture shown changes: the camera, the histogram and the highlight
        alert (which describe the RAW file) never see the gain."""
        shown = frame
        if self._gain > 1:
            try:
                shown = replace(frame, rgb_bytes=brighten_rgb(frame.rgb_bytes, self._gain))
            except Exception:  # an odd buffer must not stop the live view: show it as received
                get_logger().warning("live view gain not applied", exc_info=True)
        image = image_from_live_view_frame(shown)
        if self._camera_config.live_view_rotate_180:
            image = image.mirrored(True, True)
        self.stage.set_image(image)

    def set_reference_coin(self, reference: tuple[float, float, float] | None) -> None:
        """Circle of the number's first face, `None` to remove it."""
        if reference != self.stage.reference:
            self.stage.reference = reference
            self.stage.update()

    # --- camera zoom 100 % ------------------------------------------------------

    def _on_focus_zoom_toggled(self, zoomed: bool) -> None:
        self.stage.focus_zoomed = zoomed
        self.stage.update()
        self.focusZoomToggled.emit(zoomed)

    def toggle_focus_zoom(self) -> None:
        """Zoom key: 100 % from either size (the vignette is enlarged first), and
        back to the view it was pressed from."""
        if not self._live or self.isHidden():
            return
        if not self.focus_zoom_button.isChecked():
            if not self.expanded:
                self.expand()
                self._expanded_by_zoom_key = True
            self.focus_zoom_button.setChecked(True)
        elif self._expanded_by_zoom_key:
            self.collapse()
        else:
            self.focus_zoom_button.setChecked(False)

    def set_zoom_key(self, key: str) -> None:
        tooltip = t("live_view.focus_zoom_tooltip")
        self.focus_zoom_button.setToolTip(f"{tooltip} ({display_key(key)})" if key else tooltip)

    # --- centering symbol ----------------------------------------------------

    def toggle_guide(self) -> bool:
        """Shows/hides the centering symbol; returns the new state."""
        config = self._camera_config
        config.live_view_guide_visible = not config.live_view_guide_visible
        self.guide_button.setChecked(config.live_view_guide_visible)
        self.stage.update()
        self.guideToggled.emit(config.live_view_guide_visible)
        return config.live_view_guide_visible

    # --- display gain ----------------------------------------------------------

    @property
    def gain(self) -> int:
        return self._gain

    def cycle_gain(self) -> int:
        """Next display brightening step (x1, x2, x4, x8, back to x1)."""
        index = GAIN_STEPS.index(self._gain) if self._gain in GAIN_STEPS else 0
        self.set_gain(GAIN_STEPS[(index + 1) % len(GAIN_STEPS)])
        return self._gain

    def set_gain(self, gain: int) -> None:
        gain = gain if gain in GAIN_STEPS else 1
        if gain == self._gain:
            return
        self._gain = gain
        self._refresh_gain_button()
        if self._last_frame is not None:
            self._display(self._last_frame)  # also on a frozen image
        self.gainChanged.emit(gain)

    def _refresh_gain_button(self) -> None:
        """Always shown; lit in the warning colour when not x1 so a brightened
        picture is never mistaken for the real exposure."""
        self.gain_button.setText(t("live_view.gain_button", gain=self._gain))
        self.gain_button.setStyleSheet(
            _overlay_button_style(ACCENT_WARNING if self._gain > 1 else "white")
        )

    def check_stall(self, now: float | None = None) -> None:
        """Shows "no image" when live view is on and no frame arrived for
        `_NO_IMAGE_AFTER_S`. Not while a shot is being taken: no frame is
        expected then (the post-shot restart gets its own 2 s from the end)."""
        if not self._live or self._capturing:
            return
        current = time.monotonic() if now is None else now
        if current - self._last_image_at >= _NO_IMAGE_AFTER_S:
            self._set_no_image(True)

    def is_no_image(self) -> bool:
        return self._no_image

    def _set_no_image(self, no_image: bool) -> None:
        if no_image == self._no_image:
            return
        self._no_image = no_image
        self.no_image_label.setVisible(no_image)
        if no_image:
            self.no_image_label.raise_()
        self.live_badge.setText(
            f"● {t('live_view.no_image' if no_image else 'live_view.live_badge')}"
        )
        color = _NO_IMAGE_COLOR if no_image else "#e2685c"
        self.live_badge.setStyleSheet(f"color: {color}; font-weight: bold; font-size: 9pt;")

    def set_live(self, live: bool) -> None:
        if live and not self._live:
            self._last_image_at = time.monotonic()
        self._live = live
        self.live_badge.setVisible(live)
        if live:
            self._stall_timer.start()
        else:
            self._stall_timer.stop()
            self._set_no_image(False)
            self._measured_fps.reset()
            self._fps_label_updated_at = None
            self.fps_measured_label.setText(t("live_view.fps_measured_pending"))
            # Nothing left to check focus against once the feed itself
            # stops — an expanded panel showing a frozen last frame would
            # otherwise just sit there with no way to tell it's stale.
            if self.expanded:
                self.collapse()

    def is_live(self) -> bool:
        return self._live

    def show_capturing(self) -> None:
        self._capturing = True
        self.capturing_label.setVisible(True)
        self.capturing_label.raise_()

    def clear_capturing(self) -> None:
        self._capturing = False
        self._last_image_at = time.monotonic()
        self.capturing_label.setVisible(False)

    # --- expand/collapse ----------------------------------------------------

    def _on_stage_clicked(self) -> None:
        # Only while actually live: a click on a static (non-streaming)
        # vignette has nothing to check focus against, and would otherwise
        # risk misfiring during normal capture-screen interaction near it.
        if not self._live:
            return
        if self.expanded:
            self.collapse()
        else:
            self.expand()

    def _on_panel_drag_moved(self, delta: QPointF) -> None:
        if self._drag_start_widget_pos is None:
            self._drag_start_widget_pos = QPointF(self.pos())
        parent = self.parentWidget()
        target = self._drag_start_widget_pos + delta
        x, y = target.x(), target.y()
        if parent is not None:
            x = max(0.0, min(parent.width() - self.width(), x))
            y = max(0.0, min(parent.height() - self.height(), y))
        self.move(round(x), round(y))

    def _on_panel_drag_finished(self) -> None:
        self._drag_start_widget_pos = None
        parent = self.parentWidget()
        if parent is None:
            return
        available_w = parent.width() - self.width()
        available_h = parent.height() - self.height()
        self._camera_config.live_view_x_fraction = (
            self.x() / available_w if available_w > 0 else 0.0
        )
        self._camera_config.live_view_y_fraction = (
            self.y() / available_h if available_h > 0 else 0.0
        )
        self.positionChanged.emit()

    def expand(self) -> None:
        self.expanded = True
        self.stage.expanded = True
        self.stage.reset_view()
        self.focus_zoom_button.setVisible(not self._cramped)
        self.shrink_button.setVisible(True)
        self._apply_opacity()
        self.expandedChanged.emit(True)

    def collapse(self) -> None:
        self._expanded_by_zoom_key = False
        self.expanded = False
        self.stage.expanded = False
        self.stage.reset_view()
        self.focus_zoom_button.setVisible(False)
        if self.focus_zoom_button.isChecked():
            self.focus_zoom_button.setChecked(False)  # releases the camera zoom
        self.shrink_button.setVisible(False)
        self._apply_opacity()
        self.expandedChanged.emit(False)

    def size_for(self, container: QRectF) -> QRectF:
        """This widget's target geometry within `container` (the preview
        area's rect, in the same parent coordinate space): a small vignette
        when collapsed — the operator's last dragged-to spot if there is
        one, the bottom-right corner otherwise — most of the area, always
        centered, when expanded (both aspect-ratio-correct)."""
        self._last_container = QRectF(container)
        fraction = _EXPANDED_SIZE_FRACTION if self.expanded else self._collapsed_fraction()
        width = container.width() * fraction
        height = width / _ASPECT
        # The built-in sizes are fractions of both sides; a stretched size only has to fit.
        height_cap = container.height() * (
            1.0
            if self._camera_config.live_view_width_fraction is not None and not self.expanded
            else fraction
        )
        if height > height_cap:
            height = height_cap
            width = height * _ASPECT
        x_fraction = self._camera_config.live_view_x_fraction
        y_fraction = self._camera_config.live_view_y_fraction
        if self.expanded:
            x = container.x() + (container.width() - width) / 2
            y = container.y() + (container.height() - height) / 2
        elif x_fraction is not None and y_fraction is not None:
            x = container.x() + (container.width() - width) * x_fraction
            y = container.y() + (container.height() - height) * y_fraction
        else:
            margin = 10
            x = container.right() - width - margin
            y = container.bottom() - height - margin
        return QRectF(x, y, width, height)

    # --- stretching the vignette by its edges ----------------------------------

    def _collapsed_fraction(self) -> float:
        stored = self._camera_config.live_view_width_fraction
        if stored is None:
            return _COLLAPSED_WIDTH_FRACTION
        return max(_MIN_WIDTH_FRACTION, min(1.0, stored))

    def _edges_at(self, pos: QPointF) -> tuple[int, int]:
        """(-1 left / +1 right / 0, -1 top / +1 bottom / 0) of the border strip under `pos`."""
        margin = _RESIZE_MARGIN_PX
        x, y = pos.x(), pos.y()
        horizontal = -1 if x < margin else (1 if x >= self.width() - margin else 0)
        vertical = -1 if y < margin else (1 if y >= self.height() - margin else 0)
        return horizontal, vertical

    @staticmethod
    def _resize_cursor(edges: tuple[int, int]) -> Qt.CursorShape | None:
        horizontal, vertical = edges
        if horizontal and vertical:
            same = horizontal == vertical
            return Qt.CursorShape.SizeFDiagCursor if same else Qt.CursorShape.SizeBDiagCursor
        if horizontal:
            return Qt.CursorShape.SizeHorCursor
        if vertical:
            return Qt.CursorShape.SizeVerCursor
        return None

    def _can_resize(self) -> bool:
        return not self.expanded and self.parentWidget() is not None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        edges = self._edges_at(event.position())
        if event.button() == Qt.MouseButton.LeftButton and any(edges) and self._can_resize():
            self._resize_edges = edges
            self._resize_start_global = event.globalPosition()
            self._resize_start_geometry = QRectF(self.geometry())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._resize_edges is not None:
            self._resize_to(event.globalPosition())
            event.accept()
            return
        shape = (
            self._resize_cursor(self._edges_at(event.position())) if self._can_resize() else None
        )
        if shape is None:
            self.unsetCursor()
        else:
            self.setCursor(QCursor(shape))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._resize_edges is not None:
            self._resize_edges = None
            self._resize_start_global = None
            self._resize_start_geometry = None
            self._store_geometry()
            self.stretched.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        if self._resize_edges is None:
            self.unsetCursor()
        super().leaveEvent(event)

    def _resize_to(self, global_pos: QPointF) -> None:
        """Follows the drag: the opposite side stays put, the aspect ratio is kept."""
        start = self._resize_start_geometry
        origin = self._resize_start_global
        edges = self._resize_edges
        parent = self.parentWidget()
        if start is None or origin is None or edges is None or parent is None:
            return
        horizontal, vertical = edges
        delta = global_pos - origin
        if horizontal:
            width = start.width() + horizontal * delta.x()
        else:
            width = (start.height() + vertical * delta.y()) * _ASPECT
        bounds = self._last_container if self._last_container is not None else QRectF(parent.rect())
        max_width = min(bounds.width(), bounds.height() * _ASPECT)
        min_width = min(
            max_width, max(_MIN_VIGNETTE_WIDTH_PX, bounds.width() * _MIN_WIDTH_FRACTION)
        )
        width = max(min_width, min(max_width, width))
        height = width / _ASPECT
        x = start.right() - width if horizontal < 0 else start.left()
        y = start.bottom() - height if vertical < 0 else start.top()
        x = max(bounds.left(), min(bounds.right() - width, x))
        y = max(bounds.top(), min(bounds.bottom() - height, y))
        self.setGeometry(round(x), round(y), round(width), round(height))

    def _store_geometry(self) -> None:
        """Keeps the stretched size and the matching position in the configuration."""
        container = self._last_container
        if container is None or container.width() <= 0:
            return
        config = self._camera_config
        config.live_view_width_fraction = max(
            _MIN_WIDTH_FRACTION, min(1.0, self.width() / container.width())
        )
        available_w = container.width() - self.width()
        available_h = container.height() - self.height()
        config.live_view_x_fraction = (
            max(0.0, min(1.0, (self.x() - container.x()) / available_w)) if available_w > 0 else 0.0
        )
        config.live_view_y_fraction = (
            max(0.0, min(1.0, (self.y() - container.y()) / available_h)) if available_h > 0 else 0.0
        )
        self.positionChanged.emit()

    # --- controls ------------------------------------------------------------

    def _select_fps_combo(self, fps: int | None) -> None:
        index = self.fps_combo.findData(fps)
        self.fps_combo.setCurrentIndex(max(0, index))

    def _on_fps_combo_changed(self, _index: int) -> None:
        fps = self.fps_combo.currentData()
        self._camera_config.live_view_fps = fps
        self.fpsChanged.emit(fps)

    def _on_opacity_committed(self, value: float) -> None:
        opacity = value / 100
        self._camera_config.live_view_opacity = opacity
        self._apply_opacity()
        self.opacityChanged.emit(opacity)

    def _effective_opacity(self) -> float:
        # Expanded is meant to fully replace the still preview, not layer
        # translucently over it — the configured opacity only applies to
        # the small picture-in-picture vignette.
        if self.expanded:
            return 1.0
        # Floored here too, not just on the slider: a `config.json` written
        # before the floor existed could still carry a stored 0.0.
        return max(_MIN_OPACITY_PERCENT / 100, self._camera_config.live_view_opacity)

    def _apply_opacity(self) -> None:
        self._opacity_effect.setOpacity(self._effective_opacity())
