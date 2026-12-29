"""Mode Livre : l'écran assemblé. La colonne des ouvertures à gauche, et à droite la zone
d'image fournie par l'écran de capture entre les bandeaux et les gestes.

Aucune règle de la suite ici : chaque clic appelle `BookActions`, puis l'écran relit
`snapshot()`."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget

from scanassistant.core.book_types import BookActions, BookSnapshot, Gesture, Side, ViewRef
from scanassistant.gui.widgets.book_gestures import BookKeys, GesturePanel, skip_name
from scanassistant.gui.widgets.book_strip import BookStrip
from scanassistant.gui.widgets.book_views import (
    AlertNote,
    BookImages,
    OpenPieceBar,
    PieceBand,
    SubjectGrid,
    ViewBar,
    find_view,
    item_label,
    key_name,
    make_palette,
    short_name,
    shown_view,
)
from scanassistant.journal.techlog import get_logger

_COMPACT_BELOW_PX = 1500
_STRIP_WIDTH = 340
_STRIP_COMPACT_WIDTH = 290
_LEAST_WIDTH = 1040  # en dessous, les boutons eux-mêmes ne tiennent plus

_GESTURES = {"piece": Gesture.PIECE, "same": Gesture.SAME, "double": Gesture.DOUBLE}
_CAN = {
    "piece": "can_piece",
    "same": "can_same",
    "keep_open": "can_keep_open",
    "double": "can_double",
    "later": "can_later",
    "alert": "can_alert",
}


class BookPanel(QWidget):
    """Les composants du mode Livre réunis, alimentés par un même instantané."""

    acted = Signal()  # après chaque geste ou clic, l'écran déjà relu
    failed = Signal(str)  # un geste a échoué : à dire dans le bandeau, la prise continue
    shoot_requested = Signal()
    view_changed = Signal(object)  # nom de la vue à montrer dans la zone d'image, ou None
    grid_shown = Signal(bool)  # la grille remplace l'image : cacher ce qui la surplombe
    note_closed = Signal()  # la saisie du motif est finie : rendre le clavier à la prise
    reject_requested = Signal()  # « Rejeter » : l'écran de capture s'en charge
    skipped = Signal(str)  # la photo rejetée de ce nom ne sera pas refaite

    def __init__(
        self,
        actions: BookActions,
        images: BookImages,
        keys: BookKeys,
        *,
        brightness: str = "normal",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        palette = make_palette(brightness)
        self._actions = actions
        self._images = images
        self._snapshot: BookSnapshot | None = None
        self._shown: str | None = None
        self._grid_on = False

        self.strip = BookStrip(palette, images, key_name(keys.side), key_name(keys.shoot))
        self.open_bar = OpenPieceBar(palette, key_name(keys.keep_open), key_name(keys.side))
        self.view_bar = ViewBar(
            palette, key_name(keys.previous), key_name(keys.next), key_name(keys.resume)
        )
        self.note = AlertNote(palette, shoot_key=keys.shoot)
        self.grid = SubjectGrid(palette, images, key_name(keys.resume))
        self.band = PieceBand(palette, images)
        self.gestures = GesturePanel(palette, keys)

        self._image_page = QWidget()
        self._image_layout = QVBoxLayout(self._image_page)
        self._image_layout.setContentsMargins(0, 0, 0, 0)
        self.stage = QStackedWidget()
        self.stage.addWidget(self._image_page)
        self.stage.addWidget(self.grid)

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.open_bar)
        column.addWidget(self.view_bar)
        column.addWidget(self.note)
        column.addWidget(self.stage, 1)
        column.addWidget(self.band)
        self._below = QVBoxLayout()
        self._below.setSpacing(0)
        column.addLayout(self._below)
        column.addWidget(self.gestures)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.strip)
        row.addLayout(column, 1)
        self.strip.setFixedWidth(_STRIP_WIDTH)
        # Le panneau peut se réduire sous la largeur d'une ligne : les gestes se replient.
        self.setMinimumWidth(_LEAST_WIDTH)

        self.strip.side_chosen.connect(lambda side: self._do(lambda a: a.set_side(side)))
        self.strip.filter_chosen.connect(lambda value: self._do(lambda a: a.set_filter(value)))
        self.strip.item_chosen.connect(lambda item: self._do(lambda a: a.select(item)))
        self.strip.view_chosen.connect(self._select_view)
        self.grid.view_chosen.connect(self._select_view)
        self.grid.closed.connect(lambda: self._do(lambda a: a.select(None)))
        self.band.view_chosen.connect(self._select_view)
        self.open_bar.side_chosen.connect(lambda side: self._do(lambda a: a.set_open_side(side)))
        self.open_bar.live_requested.connect(lambda: self.trigger("resume"))
        self.open_bar.close_requested.connect(lambda: self.trigger("keep_open"))
        self.view_bar.step_requested.connect(
            lambda step: self.trigger("previous" if step < 0 else "next")
        )
        self.view_bar.close_requested.connect(lambda: self.trigger("resume"))
        self.note.submitted.connect(
            lambda view, text: self._do(lambda a: a.set_alert_text(view, text))
        )
        self.note.closed.connect(self.note_closed)
        self.note.shoot_requested.connect(self.shoot_requested)
        self.strip.first_page_chosen.connect(
            lambda number: self._do(lambda a: a.set_first_page(number))
        )
        self.strip.first_page_closed.connect(self.note_closed)
        self.strip.shoot_requested.connect(self.shoot_requested)
        self.gestures.action_requested.connect(self.trigger)
        self.gestures.shoot_requested.connect(self.shoot_requested)
        self.gestures.name_clicked.connect(self.strip.reveal_next)

    # --- ce que l'écran de capture branche --------------------------------------------------

    def set_center_widget(self, widget: QWidget) -> None:
        """La zone d'image existante (live view et photo affichée)."""
        self._image_layout.addWidget(widget)

    def add_below_center(self, widget: QWidget) -> None:
        """Les bandeaux de l'écran de capture, entre l'image et les gestes."""
        self._below.addWidget(widget)

    def refresh(self) -> None:
        """Relit la suite et met l'écran à jour ; en cas d'échec, l'écran garde son dernier état."""
        try:
            self.set_snapshot(self._actions.snapshot())
        except Exception as error:
            get_logger().exception("book screen: refresh failed")
            self.failed.emit(str(error))

    @property
    def snapshot(self) -> BookSnapshot | None:
        """Ce qui est affiché ; None avant le premier `refresh`."""
        return self._snapshot

    def set_snapshot(self, snapshot: BookSnapshot) -> None:
        previous, self._snapshot = self._snapshot, snapshot
        self._forget_retaken(previous, snapshot)
        self.strip.set_snapshot(snapshot)
        self.gestures.set_snapshot(snapshot)
        self.open_bar.set_snapshot(snapshot)
        self.view_bar.set_snapshot(snapshot)
        self.band.set_snapshot(snapshot)
        self.note.set_snapshot(snapshot)
        self.grid.set_snapshot(snapshot)
        grid_on = SubjectGrid.wanted(snapshot) is not None
        self.stage.setCurrentWidget(self.grid if grid_on else self._image_page)
        if grid_on != self._grid_on:
            self._grid_on = grid_on
            self.grid_shown.emit(grid_on)
        view = shown_view(snapshot)
        name = view.name if view is not None else None
        if name != self._shown:
            self._shown = name
            self.view_changed.emit(name)

    def trigger(self, action: str) -> bool:
        """Un geste, au clavier comme à la souris : "piece", "same", "keep_open", "double",
        "later", "alert", "resume", "reject", "side", "previous" ou "next". Faux s'il est
        impossible ici."""
        snapshot = self._snapshot
        if snapshot is None:
            return False
        if action == "reject":
            self.reject_requested.emit()
            return True
        if action == "side":
            if not snapshot.idno:
                return False
            if snapshot.open_side is not None:
                other = Side.LEFT if snapshot.open_side is Side.RIGHT else Side.RIGHT
                self._do(lambda a: a.set_open_side(other))
            else:
                other = Side.LEFT if snapshot.side is Side.RIGHT else Side.RIGHT
                self._do(lambda a: a.set_side(other))
            return True
        if action in ("previous", "next"):
            if snapshot.selected is None and snapshot.open_piece is None:
                return False
            step = -1 if action == "previous" else 1
            self._do(lambda a: a.step_view(step))
            return True
        if action == "resume":
            if snapshot.can_resume:
                passed = skip_name(snapshot)
                self._do(lambda a: a.resume())
                if passed:
                    self.skipped.emit(passed)
            self.strip.reveal_next()
            return snapshot.can_resume
        if action not in _CAN or not getattr(snapshot, _CAN[action]):
            return False
        if action in _GESTURES:
            gesture = _GESTURES[action]
            self._do(lambda a: a.toggle_gesture(gesture))
        elif action == "keep_open":
            self._do(lambda a: a.toggle_keep_open())
        elif action == "later":
            self._do(lambda a: a.toggle_later())
        else:
            self._toggle_alert()
        return True

    def field_focused(self) -> bool:
        return self.note.field_focused() or self.strip.field_focused()

    def commit_fields(self) -> None:
        """Ce qui est tapé et pas encore validé vaut avant une photo ou un rejet."""
        self.strip.commit_first_page()

    def set_keys(self, keys: BookKeys) -> None:
        self.gestures.set_keys(keys)
        self.open_bar.close_button.set_key(key_name(keys.keep_open))
        self.open_bar.set_side_key(key_name(keys.side))
        self.strip.set_keys(key_name(keys.side), key_name(keys.shoot))
        self.note.set_shoot_key(keys.shoot)
        self.view_bar.previous_button.set_key(key_name(keys.previous))
        self.view_bar.next_button.set_key(key_name(keys.next))
        self.view_bar.close_button.set_key(key_name(keys.resume))
        self.grid.close_button.set_key(key_name(keys.resume))

    def stop(self) -> None:
        """À la sortie de la prise : plus aucune lecture de vignette."""
        self.note.commit()
        self._images.stop()

    # --- interne ----------------------------------------------------------------------------

    def _do(self, call: Callable[[BookActions], object]) -> object:
        result = None
        try:
            result = call(self._actions)
        except Exception as error:  # Qt avalerait l'exception : la journaliser et la dire
            get_logger().exception("book screen: action failed")
            self.failed.emit(str(error))
        self.refresh()
        self.acted.emit()
        return result

    def _select_view(self, ref: ViewRef) -> None:
        self._do(lambda a: a.select(ref.item, ref.number))

    def _toggle_alert(self) -> None:
        ref = self._do(lambda a: a.toggle_alert())
        if isinstance(ref, ViewRef) and self._snapshot is not None:
            view = find_view(self._snapshot, ref)
            name = (
                short_name(view.name, self._snapshot.prefix)
                if view is not None
                else item_label(ref.item)
            )
            self.note.open(ref, name)

    def _forget_retaken(self, previous: BookSnapshot | None, snapshot: BookSnapshot) -> None:
        """Une vue de nouveau attendue, ou dont le nom a changé, est relue sur le disque."""
        # D'une cote à l'autre, les mêmes places portent d'autres photos : rien à reprendre.
        same_cote = previous is not None and previous.idno == snapshot.idno
        before = _names(previous) if same_cote else {}
        for ref, (name, pending) in _names(snapshot).items():
            old = before.get(ref)
            if pending:
                self._images.forget(name)
            elif old is not None and old[0] != name:
                self._images.rename(old[0], name)

    def resizeEvent(self, event: QResizeEvent) -> None:
        compact = event.size().width() < _COMPACT_BELOW_PX
        strip = _STRIP_COMPACT_WIDTH if compact else _STRIP_WIDTH
        self.strip.setFixedWidth(strip)
        self.gestures.set_compact(compact)
        self.gestures.set_narrow(event.size().width() - strip < self.gestures.one_row_width())
        super().resizeEvent(event)


def _names(snapshot: BookSnapshot | None) -> dict[ViewRef, tuple[str, bool]]:
    if snapshot is None:
        return {}
    names: dict[ViewRef, tuple[str, bool]] = {}
    for opening in snapshot.openings:
        for column in (opening.left, opening.right):
            if column is None:
                continue
            for info in (column.page, *column.pieces):
                for view in info.views:
                    names[view.ref] = (view.name, view.pending)
    return names
