"""Mode Livre : la prochaine photo en très grand, le message de saut et les boutons de gestes."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QGridLayout, QSizePolicy, QWidget

from scanassistant.core.book_types import BookSnapshot, Gesture
from scanassistant.gui.widgets.book_views import (
    KeyButton,
    Palette,
    find_item,
    item_label,
    key_name,
    piece_code,
    pixel_font,
    short_name,
)
from scanassistant.i18n import t


@dataclass(frozen=True)
class BookKeys:
    """Les touches réglées, telles que la configuration les écrit ("J", "Backspace"...)."""

    piece: str
    same: str
    keep_open: str
    later: str
    alert: str
    double: str
    resume: str
    previous: str
    next: str
    shoot: str
    reject: str = "R"
    side: str = "S"


def skip_name(snapshot: BookSnapshot) -> str:
    """La photo à refaire que « Retour arrière » passerait ; vide s'il fait autre chose."""
    busy = snapshot.selected is not None or snapshot.gesture is not None
    return "" if busy or snapshot.selected_view is not None else snapshot.redo_name


def next_description(snapshot: BookSnapshot) -> str:
    """Ce que désigne le prochain nom."""
    item = snapshot.next_item
    if snapshot.gesture is Gesture.DOUBLE:
        left = item.page - item.page % 2
        return t("book.next_double", left=left, right=left + 1)
    text = item_label(item)
    if snapshot.next_is_view:
        info = find_item(snapshot, item)
        bound = (info is not None and info.bound) or (
            snapshot.open_piece is not None
            and snapshot.open_piece.item == item
            and snapshot.open_side is not None
        )
        key = "book.next_page_number" if bound else "book.next_view_number"
        text += t(key, number=snapshot.next_view)
    return text


def jump_message(snapshot: BookSnapshot) -> str:
    """Le saut de la suite ; vide quand l'opérateur est en train de faire autre chose."""
    jump = snapshot.jump
    if jump is None or snapshot.gesture is not None or snapshot.selected is not None:
        return ""
    if snapshot.selected_view is not None:
        return ""
    key = "book.jump_later" if jump.later else "book.jump_taken"
    return t(key, page=jump.page, next=jump.next_page)


_NAME_PX = 34
_NAME_COMPACT_PX = 28
_NAME_LEAST_PX = 14
_NAME_ONE_LINE_PX = 24
_HEIGHT = 84
_ONE_LINE_HEIGHT = 34


class NextName(QWidget):
    """Le prochain nom, jamais coupé : la police se réduit à la place disponible."""

    clicked = Signal()

    def __init__(self, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._colors = palette
        self.name = ""
        self.description = ""
        self.jump = ""
        self.over_limit = False
        self.unusual = False  # hors de la suite : geste, choix ou pièce ouverte
        self.name_px = _NAME_PX
        self._largest = _NAME_PX
        self.one_line = False
        self.setMinimumWidth(220)
        self.setMinimumHeight(_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_compact(self, compact: bool) -> None:
        self._largest = _NAME_COMPACT_PX if compact else _NAME_PX
        self.update()

    def set_one_line(self, one_line: bool) -> None:
        """Le nom et ce qu'il désigne côte à côte, quand la hauteur compte."""
        self.one_line = one_line
        self.setMinimumHeight(_ONE_LINE_HEIGHT if one_line else _HEIGHT)
        self.updateGeometry()
        self.update()

    def set_snapshot(self, snapshot: BookSnapshot) -> None:
        self.name = snapshot.next_name
        self.description = next_description(snapshot)
        self.jump = jump_message(snapshot)
        self.over_limit = snapshot.over_limit
        self.unusual = (
            snapshot.gesture is not None
            or snapshot.open_piece is not None
            or snapshot.selected is not None
        )
        self.setAccessibleName(f"{t('book.next_photo')}: {self.name}, {self.description}")
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(280, _ONE_LINE_HEIGHT if self.one_line else _HEIGHT + 8)

    def fitted_name_px(self, width: int) -> int:
        size = _NAME_ONE_LINE_PX if self.one_line else self._largest
        while size > _NAME_LEAST_PX:
            metrics = QFontMetrics(pixel_font(self, size, bold=True))
            if metrics.horizontalAdvance(self.name) <= width:
                break
            size -= 1
        return size

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.clicked.emit()

    def paintEvent(self, event: QPaintEvent) -> None:
        colors = self._colors
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.one_line:
            self._paint_one_line(painter)
            return
        width = self.width()
        small = pixel_font(self, 14, bold=bool(self.jump))
        small_metrics = QFontMetrics(small)
        self.name_px = self.fitted_name_px(width)
        big = pixel_font(self, self.name_px, bold=True)
        big_height = QFontMetrics(pixel_font(self, self._largest, bold=True)).height()
        line = small_metrics.height()
        top = max(0, (self.height() - 2 * line - big_height - 6) // 2)

        painter.setFont(small)
        heading = self.jump or t("book.next_photo")
        room = width - (16 if self.jump else 0)
        heading = small_metrics.elidedText(heading, Qt.TextElideMode.ElideRight, room)
        if self.jump:
            badge = QRect(0, top, small_metrics.horizontalAdvance(heading) + 16, line + 3)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(colors.next))
            painter.drawRoundedRect(QRectF(badge), 4, 4)
            painter.setPen(QColor(colors.on_next))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, heading)
        else:
            painter.setPen(QColor(colors.secondary))
            painter.drawText(QRect(0, top, width, line), Qt.AlignmentFlag.AlignLeft, heading)

        painter.setFont(big)
        painter.setPen(QColor(colors.next if self.unusual else colors.text))
        painter.drawText(
            QRect(0, top + line + 4, width, big_height),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.name,
        )
        font = pixel_font(self, 14)
        painter.setFont(font)
        painter.setPen(QColor(colors.next if self.over_limit else colors.secondary))
        painter.drawText(
            QRect(0, top + line + 6 + big_height, width, line + 2),
            Qt.AlignmentFlag.AlignLeft,
            QFontMetrics(font).elidedText(
                self._full_description(), Qt.TextElideMode.ElideRight, width
            ),
        )

    def _full_description(self) -> str:
        if not self.over_limit:
            return self.description
        return f"{t('book.over_limit')} · {self.description}"

    def _paint_one_line(self, painter: QPainter) -> None:
        colors = self._colors
        # Le nom garde au moins les deux tiers de la ligne.
        self.name_px = self.fitted_name_px(self.width() * 2 // 3)
        big = pixel_font(self, self.name_px, bold=True)
        name_width = QFontMetrics(big).horizontalAdvance(self.name)
        painter.setFont(big)
        painter.setPen(QColor(colors.next if self.unusual else colors.text))
        painter.drawText(
            self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.name
        )
        font = pixel_font(self, 14, bold=bool(self.jump))
        painter.setFont(font)
        warn = self.jump or self.over_limit
        painter.setPen(QColor(colors.next if warn else colors.secondary))
        rest = self.rect().adjusted(name_width + 16, 0, 0, 0)
        text = self.jump or self._full_description()
        painter.drawText(
            rest,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, rest.width()),
        )


_ACTIONS = ("piece", "same", "keep_open", "double", "later", "alert", "resume", "reject")
_LABELS = {
    "piece": "book.insert",
    "same": "book.same_subject",
    "keep_open": "book.keep_open",
    "double": "book.double_page",
    "later": "book.piece_later",
    "alert": "book.alert",
    "resume": "book.resume",
    "reject": "book.reject",
}


class GesturePanel(QWidget):
    """Le bas de l'écran : prochaine photo, gestes, déclenchement."""

    action_requested = Signal(str)  # "piece", "same", "keep_open", "double", "later"...
    shoot_requested = Signal()
    name_clicked = Signal()

    def __init__(self, palette: Palette, keys: BookKeys, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.next_name = NextName(palette)
        self.next_name.clicked.connect(self.name_clicked)
        self.buttons: dict[str, KeyButton] = {}
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(6)
        for index, action in enumerate(_ACTIONS):
            button = KeyButton(palette, t(_LABELS[action]))
            button.clicked.connect(lambda _checked=False, a=action: self.action_requested.emit(a))
            self.buttons[action] = button
            if action == "resume":
                grid.addWidget(button, 2, 0, 1, 2, Qt.AlignmentFlag.AlignLeft)
            elif action == "reject":
                grid.addWidget(button, 2, 2)
            else:
                grid.addWidget(button, index // 3, index % 3)
        for action, button in self.buttons.items():
            if action == "resume":
                continue
            button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        # Largeurs réservées : un libellé qui change ne déplace pas les autres boutons.
        self.buttons["keep_open"].reserve(t("book.keep_open"), t("book.back_to_pages"))
        self.buttons["later"].reserve(
            t("book.piece_later"),
            t("book.page_later", page=999),
            t("book.cancel_later"),
            t("book.remove_piece", piece="999_9"),
        )
        self.buttons["resume"].reserve(t("book.resume"), t("book.skip", name="999-999"))
        self.buttons["reject"].reserve(t("book.reject"), t("book.reject_name", name="999_9-999"))
        self.buttons["alert"].reserve(t("book.alert"), t("book.remove_alert"))

        self.shoot_button = KeyButton(palette, t("book.shoot"), size=20, primary=True, stacked=True)
        self.shoot_button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.shoot_button.setFixedHeight(88)
        self.shoot_button.clicked.connect(self.shoot_requested)

        self._buttons_box = QWidget()
        self._buttons_box.setLayout(grid)
        self._buttons_box.setStyleSheet("background: transparent;")
        self._layout = QGridLayout(self)
        self._layout.setContentsMargins(14, 10, 14, 10)
        self._layout.setHorizontalSpacing(14)
        self._layout.setVerticalSpacing(6)
        self._layout.setColumnStretch(0, 1)
        self.narrow: bool | None = None
        self.set_narrow(False)
        self.setObjectName("bookGestures")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"QWidget#bookGestures {{ background: {palette.panel};"
            f" border-top: 1px solid {palette.border}; }}"
        )
        self.set_keys(keys)

    def set_keys(self, keys: BookKeys) -> None:
        for action, button in self.buttons.items():
            button.set_key(key_name(getattr(keys, action)))
        self._resume_key = keys.resume
        self.shoot_button.set_key(key_name(keys.shoot))

    def one_row_width(self) -> int:
        """La largeur sous laquelle le nom passe au-dessus des boutons."""
        margins = 2 * 14 + 2 * 14
        return (
            self.next_name.minimumWidth()
            + self._buttons_box.sizeHint().width()
            + self.shoot_button.sizeHint().width()
            + margins
        )

    def set_narrow(self, narrow: bool) -> None:
        """Étroit : le nom sur sa propre ligne, au-dessus des boutons."""
        if narrow == self.narrow:
            return
        self.narrow = narrow
        self.next_name.set_one_line(narrow)
        for widget in (self.next_name, self._buttons_box, self.shoot_button):
            self._layout.removeWidget(widget)
        if narrow:
            self._layout.addWidget(self.next_name, 0, 0, 1, 2)
            self._layout.addWidget(self._buttons_box, 1, 0, Qt.AlignmentFlag.AlignLeft)
            self._layout.addWidget(self.shoot_button, 1, 1)
        else:
            self._layout.addWidget(self.next_name, 0, 0)
            self._layout.addWidget(self._buttons_box, 0, 1)
            self._layout.addWidget(self.shoot_button, 0, 2)

    def set_compact(self, compact: bool) -> None:
        for button in self.buttons.values():
            button.set_look(14 if not compact else 13, stacked=False)
        self.shoot_button.set_look(17 if compact else 20, stacked=True)
        self.next_name.set_compact(compact)

    def set_snapshot(self, snapshot: BookSnapshot) -> None:
        self.next_name.set_snapshot(snapshot)
        piece_open = snapshot.open_piece is not None
        self.buttons["piece"].set_state(
            enabled=snapshot.can_piece, armed=snapshot.gesture is Gesture.PIECE
        )
        self.buttons["same"].set_state(
            enabled=snapshot.can_same, armed=snapshot.gesture is Gesture.SAME
        )
        self.buttons["keep_open"].set_state(
            text=t("book.back_to_pages" if piece_open else "book.keep_open"),
            enabled=snapshot.can_keep_open,
            armed=piece_open,
        )
        self.buttons["double"].set_state(
            enabled=snapshot.can_double, armed=snapshot.gesture is Gesture.DOUBLE
        )
        if snapshot.remove_piece is not None:
            later = t("book.remove_piece", piece=piece_code(snapshot.remove_piece))
        elif snapshot.later_cancels:
            later = t("book.cancel_later")
        elif snapshot.later_page is not None:
            later = t("book.page_later", page=snapshot.later_page)
        else:
            later = t("book.piece_later")
        self.buttons["later"].set_state(text=later, enabled=snapshot.can_later)
        self.buttons["alert"].set_state(
            text=t("book.remove_alert" if snapshot.alert_on else "book.alert"),
            enabled=snapshot.can_alert,
        )
        skipped = skip_name(snapshot)
        self.buttons["resume"].set_state(
            text=t("book.skip", name=short_name(skipped, snapshot.prefix))
            if skipped
            else t("book.resume"),
            enabled=snapshot.can_resume,
        )
        target = snapshot.reject
        named = target.ref is not None and not target.reason
        self.buttons["reject"].set_state(
            text=t("book.reject_name", name=short_name(target.name, snapshot.prefix))
            if named
            else t("book.reject"),
            enabled=named or target.reason == "choose",
        )
