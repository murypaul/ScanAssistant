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

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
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
    QComboBox,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from scanassistant.camera.backend import LiveViewFrame
from scanassistant.config import LIVE_VIEW_FPS_CHOICES, CameraConfig
from scanassistant.gui.theme import ACCENT, BORDER
from scanassistant.gui.widgets.slider_field import SliderField
from scanassistant.i18n import t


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
_LIVE_DOT_COLOR = QColor("#e2685c")
# Live view on but no image for this long: the badge and a centred label say so
# instead of leaving the last picture on screen as if it were current.
_NO_IMAGE_AFTER_S = 2.0
_NO_IMAGE_CHECK_INTERVAL_MS = 500
_NO_IMAGE_COLOR = "#f0b429"
_MIN_OPACITY_PERCENT = 15
_GUIDE_COLORS = {
    "red": QColor("#ff2a2a"),
    "yellow": QColor("#ffe83a"),
    "green": QColor("#3aff5c"),
    "cyan": QColor("#3af0ff"),
    "white": QColor("#ffffff"),
}
_GUIDE_HALO = QColor(0, 0, 0, 170)
_GUIDE_RETICLE_GAP = 5  # px left empty around the centre of the reticle
_GUIDE_RETICLE_MIN_ARM = 14
_GUIDE_DOT_RADIUS = 3


def _draw_guide(painter: QPainter, rect: QRectF, symbol: str, color_name: str) -> None:
    """Centering symbol at the middle of `rect`: 1 px lines over a dark halo,
    readable on bright and dark images alike. Lines sit on the centre pixel."""
    color = _GUIDE_COLORS.get(color_name, _GUIDE_COLORS["red"])
    cx = int(rect.center().x())
    cy = int(rect.center().y())
    left, right = int(rect.left()), int(rect.right())
    top, bottom = int(rect.top()), int(rect.bottom())
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    if symbol == "dot":
        centre = QPoint(cx, cy)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_GUIDE_HALO)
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
        for pen in (QPen(_GUIDE_HALO, 3), QPen(color, 1)):
            painter.setPen(pen)
            for x1, y1, x2, y2 in segments:
                painter.drawLine(x1, y1, x2, y2)
    painter.restore()


def image_from_live_view_frame(frame: LiveViewFrame) -> QImage:
    """`QImage` copy of a `LiveViewFrame` — copied immediately: `rgb_bytes`
    is not guaranteed to outlive the frame it arrived with, and a `QImage`
    built straight from raw data only ever references that buffer."""
    image = QImage(
        frame.rgb_bytes, frame.width, frame.height, frame.width * 3, QImage.Format.Format_RGB888
    )
    return image.copy()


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

    def __init__(self, parent: QWidget | None = None, guide: CameraConfig | None = None) -> None:
        super().__init__(parent)
        self._pixmap: QPixmap | None = None
        # Read at each paint (three attribute reads): a change made in
        # Preferences or by the shortcut shows without any further wiring.
        self._guide = guide
        self.expanded = False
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

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(BORDER).darker(160))
        if self._pixmap is None or self._pixmap.isNull():
            return
        target = QRectF(self.rect())
        if self.expanded and self._zoom > 1.0:
            painter.drawPixmap(target, self._pixmap, self.source_rect())
        else:
            scaled = self._pixmap.scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            x = (self.width() - scaled.width()) / 2
            y = (self.height() - scaled.height()) / 2
            painter.drawPixmap(int(x), int(y), scaled)
        guide = self._guide
        if guide is not None and guide.live_view_guide_visible:
            # Middle of the displayed area: unaffected by the 180 degree flip,
            # and still the middle of the zoomed crop at hardware zoom.
            _draw_guide(
                painter,
                QRectF(self.rect()),
                guide.live_view_guide_symbol,
                guide.live_view_guide_color,
            )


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
    positionChanged = Signal()  # dragged to a new spot, already persisted to `camera_config`

    def __init__(self, camera_config: CameraConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._camera_config = camera_config
        self._measured_fps = _MeasuredFps()
        self._live = False
        self._capturing = False
        self._last_image_at = time.monotonic()
        self._no_image = False
        self._stall_timer = QTimer(self)
        self._stall_timer.setInterval(_NO_IMAGE_CHECK_INTERVAL_MS)
        self._stall_timer.timeout.connect(self.check_stall)
        self._drag_start_widget_pos: QPointF | None = None

        self.stage = _LiveViewStage(guide=camera_config)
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
            "QPushButton { background: transparent; border: none; color: white;"
            " font-size: 12pt; }"
            f" QPushButton:hover {{ color: {ACCENT}; }}"
        )
        self.shrink_button.setGraphicsEffect(_floating_text_shadow())
        self.shrink_button.clicked.connect(self.collapse)
        self.shrink_button.setVisible(False)

        # The one overlay control kept as a small filled shape rather than
        # a bare glyph — a close button floating with nothing but a shadow
        # reads as part of the image, not as something to click.
        self.close_button = QPushButton("×")
        self.close_button.setToolTip(t("live_view.close_tooltip"))
        self.close_button.setFixedSize(22, 22)
        self.close_button.setStyleSheet(
            "QPushButton { background: rgba(0, 0, 0, 110); border: none;"
            " border-radius: 11px; color: white; font-weight: bold; }"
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
        top_row.addWidget(self.shrink_button)
        top_row.addWidget(self.close_button)
        self.stage.set_top_overlay(top_overlay)

        controls_row = QHBoxLayout()
        controls_row.addWidget(QLabel(t("live_view.fps_label")))
        controls_row.addWidget(self.fps_combo)
        controls_row.addWidget(QLabel(t("live_view.opacity_label")))
        controls_row.addWidget(self.opacity_slider, 1)
        controls_row.addWidget(self.toggle_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        layout.addWidget(self.stage, 1)
        layout.addLayout(controls_row)

        # Without this, a plain `QWidget` subclass never paints its own
        # stylesheet background/border (only its children) — same fix as
        # `conflict_panel`/`critical_banner` in `capture.py`.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"LiveViewWidget {{ background: #14171c; border: 1px solid {BORDER}; }}")
        self.expanded = False
        self._apply_opacity()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        # Deferred to actually showing, not set once in `__init__`: a bare
        # `sizeHint()` measured before the widget is shown in its real
        # parent chain (and styled by the app's global stylesheet) doesn't
        # reliably match `fps_combo`'s own final rendered height.
        self.toggle_button.setFixedHeight(self.fps_combo.height())

    # --- fed by CaptureScreen from CameraController callbacks --------------

    def show_frame(self, frame: LiveViewFrame, *, now: float | None = None) -> None:
        image = image_from_live_view_frame(frame)
        if self._camera_config.live_view_rotate_180:
            image = image.mirrored(True, True)
        self.stage.set_image(image)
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

    def toggle_guide(self) -> bool:
        """Shows/hides the centering symbol; returns the new state."""
        config = self._camera_config
        config.live_view_guide_visible = not config.live_view_guide_visible
        self.stage.update()
        return config.live_view_guide_visible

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
        self.shrink_button.setVisible(True)
        self._apply_opacity()
        self.expandedChanged.emit(True)

    def collapse(self) -> None:
        self.expanded = False
        self.stage.expanded = False
        self.stage.reset_view()
        self.shrink_button.setVisible(False)
        self._apply_opacity()
        self.expandedChanged.emit(False)

    def size_for(self, container: QRectF) -> QRectF:
        """This widget's target geometry within `container` (the preview
        area's rect, in the same parent coordinate space): a small vignette
        when collapsed — the operator's last dragged-to spot if there is
        one, the bottom-right corner otherwise — most of the area, always
        centered, when expanded (both aspect-ratio-correct)."""
        fraction = _EXPANDED_SIZE_FRACTION if self.expanded else _COLLAPSED_WIDTH_FRACTION
        width = container.width() * fraction
        height = width / _ASPECT
        if height > container.height() * fraction:
            height = container.height() * fraction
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
