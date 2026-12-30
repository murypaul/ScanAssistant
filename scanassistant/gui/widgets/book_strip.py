"""Mode Livre : la colonne des ouvertures, pages gauches et droites en vis-à-vis.

Les cartes sont dessinées à la demande : le coût d'une mise à jour reste de quelques
millisecondes sur un registre de plusieurs centaines de pages."""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIntValidator, QResizeEvent, QShowEvent
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from scanassistant.core.book_types import (
    BookSnapshot,
    Filter,
    Item,
    ItemInfo,
    PageColumn,
    Side,
    ViewInfo,
    ViewRef,
)
from scanassistant.gui.widgets.book_views import (
    SCROLL_BAR_PX,
    BookImages,
    Card,
    CardCanvas,
    KeyButton,
    Palette,
    ShootingEdit,
    caption_metrics,
    piece_code,
    short_name,
    tile_height,
    views_count,
)
from scanassistant.i18n import t

_MARGIN = 10
_SIDES_SPACING = 6
_GAP = 10
_PIECE_INDENT = 4
_PIECE_HEIGHT = 53
_COVERS = {1: "book.cover_front", 2: "book.cover_inside"}


def _alerts(views: tuple[ViewInfo, ...]) -> str | None:
    """Les motifs des vues signalées, réunis ; None sans alerte."""
    reasons = [view.alert for view in views if view.alert is not None]
    return None if not reasons else ", ".join(reason for reason in reasons if reason)


def _placeholder(info: ItemInfo) -> tuple[str, bool]:
    """(mot d'une case sans photo, case « plus tard »)."""
    if info.is_next:
        return t("book.to_take"), False
    if info.later or info.item.is_piece:
        return t("book.later_state"), True
    if info.in_double:
        return t("book.in_double"), False
    return t("book.empty"), False


def _page_caption(info: ItemInfo) -> str:
    number = info.item.page
    text = str(number)
    if number in _COVERS:
        text += f" {t(_COVERS[number])}"
    if info.is_last:
        text += f", {t('book.last')}"
    if len(info.views) > 1:
        text += f" ({views_count(len(info.views))})"
    return text


def _card(info: ItemInfo, rect: QRect) -> Card:
    word, later = ("", False) if info.views else _placeholder(info)
    first = info.views[0] if info.views else None
    card = Card(
        key=("piece" if info.item.is_piece else "page", info.item),
        rect=rect,
        kind="piece" if info.item.is_piece else "page",
        image=first.name if first else None,
        placeholder=word,
        later=later,
        next=info.is_next,
        last=info.is_last,
        selected=info.selected,
        alert=_alerts(info.views),
        pending=first.pending if first else False,
    )
    if info.item.is_piece:
        card.caption = piece_code(info.item)
        card.detail = views_count(len(info.views)) if info.views else word
        if info.is_last:
            card.detail += f", {t('book.last')}"
    else:
        card.caption = _page_caption(info)
    return card


class BookStrip(QWidget):
    """Colonne gauche : cote, côté de la suite, filtres et ouvertures."""

    side_chosen = Signal(object)  # Side
    filter_chosen = Signal(object)  # Filter
    item_chosen = Signal(object)  # Item cliqué
    view_chosen = Signal(object)  # ViewRef d'une double page
    first_page_chosen = Signal(int)
    first_page_closed = Signal()  # saisie finie : rendre le clavier à la prise
    shoot_requested = Signal()

    def __init__(
        self,
        palette: Palette,
        images: BookImages,
        key_side: str = "",
        key_shoot: str = "Space",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._images = images
        self._snapshot: BookSnapshot | None = None
        self._ratio: float | None = None
        self._next_rect: QRect | None = None
        self._next_margin = 0  # hauteur de son ouverture
        self._shown_once = False
        self._side_key = key_side

        def label(style: str) -> QLabel:
            widget = QLabel()
            widget.setStyleSheet(f"background: transparent; {style}")
            return widget

        self.title = label(f"color: {palette.text}; font-size: 17px; font-weight: 600;")
        self.count = label(f"color: {palette.secondary}; font-size: 14px;")
        heading = QHBoxLayout()
        heading.addWidget(self.title, 1)
        heading.addWidget(self.count)

        self.side_buttons: dict[Side, KeyButton] = {}
        sides = QHBoxLayout()
        sides.setSpacing(_SIDES_SPACING)
        for side, key in ((Side.LEFT, "book.left_pages"), (Side.RIGHT, "book.right_pages")):
            button = KeyButton(palette, t(key))
            button.clicked.connect(lambda _checked=False, s=side: self.side_chosen.emit(s))
            self.side_buttons[side] = button
            sides.addWidget(button, 1)

        # Cote encore sans photo : un registre peut être repris à n'importe quelle page.
        self.first_edit = ShootingEdit(key_shoot)
        self.first_edit.setValidator(QIntValidator(1, 99999, self.first_edit))
        self.first_edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.first_edit.setFixedWidth(96)
        self.first_edit.setStyleSheet(
            f"background: {palette.background}; color: {palette.text};"
            f" border: 1px solid {palette.button_border}; border-radius: 5px; padding: 4px;"
        )
        self.first_edit.editingFinished.connect(self.commit_first_page)
        self.first_edit.returnPressed.connect(self._close_first_page)
        self.first_edit.dismissed.connect(self._dismiss_first_page)
        self.first_edit.shoot_pressed.connect(self._shoot_from_first_page)
        self.first_edit.always_shoots = True  # des chiffres seulement : rien à écrire
        self.first_row = QWidget()
        self.first_row.setStyleSheet("background: transparent;")
        first = QHBoxLayout(self.first_row)
        first.setContentsMargins(0, 0, 0, 0)
        heading_first = label(f"color: {palette.text}; font-size: 14px;")
        heading_first.setText(t("book.first_page"))
        first.addWidget(heading_first)
        first.addWidget(self.first_edit)
        first.addStretch(1)
        self.first_row.hide()

        self.filter_buttons: dict[Filter, KeyButton] = {}
        filters = QHBoxLayout()
        filters.setSpacing(6)
        for value in Filter:
            button = KeyButton(palette, "", size=13, pad=5)
            button.clicked.connect(lambda _checked=False, v=value: self.filter_chosen.emit(v))
            self.filter_buttons[value] = button
            filters.addWidget(button)

        columns = QHBoxLayout()
        columns.setContentsMargins(_MARGIN, 0, _MARGIN + SCROLL_BAR_PX, 0)
        columns.setSpacing(_GAP)
        for key in ("book.column_left", "book.column_right"):
            column = label(f"color: {palette.secondary}; font-size: 13px;")
            column.setText(t(key))
            column.setAlignment(Qt.AlignmentFlag.AlignCenter)
            columns.addWidget(column, 1)

        self.canvas = CardCanvas(palette, images)
        self.canvas.empty_text = t("book.nothing_here")
        self.canvas.clicked.connect(self._on_clicked)
        self.canvas.resized.connect(self._on_resized)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 1, 0)
        layout.setSpacing(6)
        for row in (heading, sides, filters):
            row.setContentsMargins(9, 0, 9, 0)
            layout.addLayout(row)
        first.setContentsMargins(9, 0, 9, 0)
        layout.insertWidget(2, self.first_row)
        layout.addLayout(columns)
        layout.addWidget(self.canvas, 1)
        self.setObjectName("bookStrip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"QWidget#bookStrip {{ background: {palette.panel};"
            f" border-right: 1px solid {palette.border}; }}"
        )
        images.ready.connect(self._on_image_ready)

    # --- mise à jour ------------------------------------------------------------------------

    def set_snapshot(self, snapshot: BookSnapshot) -> None:
        previous = self._snapshot
        self._snapshot = snapshot
        self.title.setText(snapshot.idno)
        self.count.setText(
            t("book.photos_one")
            if snapshot.photo_count == 1
            else t("book.photos", count=snapshot.photo_count)
        )
        self._show_side_keys()
        self.first_row.setVisible(snapshot.can_set_first and bool(snapshot.idno))
        if not self.first_edit.hasFocus() or previous is None or previous.idno != snapshot.idno:
            self.first_edit.setText(str(snapshot.next_item.page))
        texts = {
            Filter.ALL: t("book.filter_all"),
            Filter.LATER: t("book.filter_later", count=snapshot.later_count),
            Filter.ALERTS: t("book.filter_alerts", count=snapshot.alert_count),
        }
        for value, button in self.filter_buttons.items():
            button.set_state(text=texts[value], armed=value == snapshot.filter)

        following = self._shows_next()
        anchor = self.canvas.anchor()
        self._relayout()
        changed_view = previous is None or (
            previous.idno,
            previous.side,
            previous.filter,
        ) != (snapshot.idno, snapshot.side, snapshot.filter)
        if changed_view:
            self.reveal_next()
            return
        self.canvas.restore(anchor)
        if following:  # la disposition a pu la repousser sans que le nom change
            self.reveal_next()

    def set_keys(self, key_side: str, key_shoot: str) -> None:
        self._side_key = key_side
        self.first_edit.shoot_key = key_shoot
        self._show_side_keys()

    def _show_side_keys(self) -> None:
        """La touche s'écrit sur le bouton qu'elle choisirait."""
        current = self._snapshot.side if self._snapshot is not None else Side.RIGHT
        for side, button in self.side_buttons.items():
            button.set_key(self._side_key if side != current else "")
            button.set_state(armed=side == current)
        self._fit_sides()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit_sides()

    def _fit_sides(self) -> None:
        """Narrow column: the key goes under the label, so that neither label is cut."""
        buttons = list(self.side_buttons.values())
        keys = [button.key_text for button in buttons]
        for button in buttons:
            button.set_look(14, stacked=False)
        need = []
        for keyed in buttons:  # either side may be the one that shows the key
            for button in buttons:
                button.set_key(self._side_key if button is keyed else "")
            need.append(sum(button.sizeHint().width() for button in buttons))
        stacked = max(need) + _SIDES_SPACING > self.width() - 2 * 9 - 1
        for button, key in zip(buttons, keys, strict=True):
            button.set_key(key)
            button.set_look(14, stacked=stacked)

    # --- page de départ ---------------------------------------------------------------------

    def field_focused(self) -> bool:
        return self.first_edit.hasFocus()

    def commit_first_page(self) -> None:
        snapshot = self._snapshot
        text = self.first_edit.text()
        if snapshot is None or not snapshot.can_set_first or not text.isdigit():
            return
        if self.first_edit.isModified() and int(text) >= 1:
            self.first_edit.setModified(False)
            self.first_page_chosen.emit(int(text))

    def _close_first_page(self) -> None:
        self.first_edit.clearFocus()
        self.first_page_closed.emit()

    def _dismiss_first_page(self) -> None:
        if self._snapshot is not None:
            self.first_edit.setText(str(self._snapshot.next_item.page))
        self._close_first_page()

    def _shoot_from_first_page(self) -> None:
        self.commit_first_page()
        self._close_first_page()
        self.shoot_requested.emit()

    def _shows_next(self) -> bool:
        """La colonne suit la prochaine photo seulement si elle la montrait déjà : un
        opérateur parti regarder ailleurs n'est pas ramené."""
        rect = self._next_rect
        return rect is not None and self.canvas.visible_area().intersects(rect)

    def reveal_next(self) -> None:
        """Ramène la prochaine photo à l'écran, entière, avec une ouverture de marge."""
        rect = self._next_rect
        if rect is not None:
            room = (self.canvas.viewport().height() - rect.height()) // 2
            margin = max(0, min(self._next_margin, room))
            self.canvas.reveal(rect.adjusted(0, -margin, 0, margin))

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._shown_once:
            # La disposition n'a sa taille définitive qu'une fois affichée.
            self._shown_once = True
            QTimer.singleShot(0, self, self.reveal_next)

    @property
    def next_rect(self) -> QRect | None:
        return self._next_rect

    # --- disposition ------------------------------------------------------------------------

    def _relayout(self) -> None:
        snapshot = self._snapshot
        if snapshot is None:
            return
        # La place de la barre est toujours réservée : son apparition ne recompose rien.
        width = self.canvas.width() - SCROLL_BAR_PX
        column_width = (width - 2 * _MARGIN - _GAP) // 2
        self._ratio = self._images.ratio
        ratio = min(max(self._ratio or 4 / 3, 0.66), 1.34)
        metrics = caption_metrics(self)
        cards: list[Card] = []
        y = 2
        self._next_margin = 0
        ghost = snapshot.next_item if snapshot.next_item.is_piece else None
        for opening in snapshot.openings:
            height = 0
            for index, column in enumerate((opening.left, opening.right)):
                if column is None:
                    continue
                x = _MARGIN + index * (column_width + _GAP)
                bottom = self._lay_column(
                    cards, column, QRect(x, y, column_width, 0), ratio, metrics, ghost
                )
                height = max(height, bottom - y)
            if any(card.next and card.rect.top() >= y for card in cards):
                self._next_margin = height
            y += height + 6
            y = self._lay_doubles(cards, opening.left, opening.right, y, width, metrics)
            y += 4
        self._next_rect = next((card.rect for card in cards if card.next), None)
        self.canvas.set_cards(cards, QSize(width, y + 10))

    def _lay_column(self, cards, column: PageColumn, at: QRect, ratio, metrics, ghost) -> int:
        caption = _page_caption(column.page)
        height = tile_height(metrics, at.width(), ratio, caption)
        cards.append(_card(column.page, QRect(at.x(), at.y(), at.width(), height)))
        pieces = list(column.pieces)
        if (
            ghost is not None
            and ghost.page == column.page.item.page
            and all(info.item != ghost for info in pieces)
        ):
            pieces.append(ItemInfo(ghost, is_next=True))
        y = at.y() + height + 3
        for info in pieces:
            rect = QRect(at.x() + _PIECE_INDENT, y, at.width() - _PIECE_INDENT, _PIECE_HEIGHT)
            cards.append(_card(info, rect))
            y += _PIECE_HEIGHT + 3
        return y - 3

    def _lay_doubles(self, cards, left, right, y: int, width: int, metrics) -> int:
        snapshot = self._snapshot
        assert snapshot is not None
        for column in (left, right):
            if column is None:
                continue
            for view in column.page.views:
                if not view.double:
                    continue
                name = short_name(view.name, snapshot.prefix)
                caption = t("book.double_caption", name=name)
                height = tile_height(metrics, width - 2 * _MARGIN, 0.5, caption)
                cards.append(
                    Card(
                        key=("double", view.ref),
                        rect=QRect(_MARGIN, y, width - 2 * _MARGIN, height),
                        kind="double",
                        caption=caption,
                        image=view.name,
                        last=snapshot.last == view.ref,
                        selected=snapshot.selected == view.ref.item
                        and snapshot.selected_view == view.ref.number,
                        alert=view.alert,
                        pending=view.pending,
                    )
                )
                y += height + 3
        return y

    def _on_resized(self) -> None:
        following = self._shows_next()
        anchor = self.canvas.anchor()
        self._relayout()
        self.canvas.restore(anchor)
        if following:
            self.reveal_next()

    def _on_image_ready(self, _name: str) -> None:
        # La forme des cases suit celle des vues, connue à la première vignette lue.
        if self._images.ratio != self._ratio and self._snapshot is not None:
            anchor = self.canvas.anchor()
            following = self._shows_next()
            self._relayout()
            self.canvas.restore(anchor)
            if following:
                self.reveal_next()

    def _on_clicked(self, key: tuple[str, Item | ViewRef]) -> None:
        kind, target = key
        if kind == "double":
            self.view_chosen.emit(target)
            return
        self.item_chosen.emit(target)
