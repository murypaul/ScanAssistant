"""Book capture mode: the page column and the gestures around the capture screen.

`CaptureScreen` keeps the polling loop, the camera and the banners. What differs
here: every shot asked from the PC fixes its name first (`session.book`), the
centre shows either the live view with the last photo inset, or a photo with the
live view inset, and nothing frames, inverts or renames.
"""

from __future__ import annotations

import textwrap
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import shiboken6
from PySide6.QtCore import QEvent, QObject, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from scanassistant.camera.backend import LiveViewFrame
from scanassistant.core import book_rename
from scanassistant.core.book import Book
from scanassistant.core.book_capture import BookCapture
from scanassistant.core.book_reject import NotRejected
from scanassistant.core.book_types import (
    BookActions,
    BookSnapshot,
    Filter,
    Gesture,
    Item,
    ItemInfo,
    Shot,
    Side,
    ViewRef,
)
from scanassistant.core.crash_recovery import RecoveryReport
from scanassistant.core.events import (
    BookCheckNames,
    BookExtraFiles,
    BookFilesLeft,
    BookLoaded,
    BookNameTaken,
    BookRenameFailed,
    BookRenumbered,
    BookShotDropped,
    BookShotSaved,
    IdnoChanged,
    ImageRejected,
    ImageRenamed,
    ImageStateChanged,
    SessionEvent,
    Warning,
    WarningCleared,
)
from scanassistant.gui.errors import format_warning
from scanassistant.gui.screens.capture import CaptureScreen
from scanassistant.gui.shortcuts import BOOK, CAPTURE, matches
from scanassistant.gui.widgets.book_fixes import FixBar
from scanassistant.gui.widgets.book_gestures import BookKeys
from scanassistant.gui.widgets.book_panel import BookPanel
from scanassistant.gui.widgets.book_views import (
    BookImages,
    KeyButton,
    Palette,
    find_item,
    find_view,
    item_label,
    key_name,
    make_palette,
    short_name,
    shown_view,
)
from scanassistant.i18n import Message, display_key, localized, t
from scanassistant.journal.techlog import get_logger
from scanassistant.watcher.monitor import is_candidate_file

# Banner codes of this screen. A refused shot is obsolete once the next one goes;
# the others stay until dismissed, as the warnings of the other modes.
_CODE = "BOOK"
_CODE_REFUSED = "BOOK-SHOT"
_BANNER_LINES = 4
_SMALL_SCREEN_PX = 1500
# Long edge of a photo shown large from the disk (the last one comes from the preview).
_LARGE_LONG_EDGE_PX = 1600
_LARGE_CACHE_BYTES = 48 * 1024 * 1024
# Leaving capture waits this long at most for a shot the camera is still sending.
_STOP_WAIT_S = 12.0
_STOP_STEP_S = 0.1
_CARD_WAIT_S = 3.0  # the camera answers at once when it has nothing else to do
_BANNER_WIDTH_CHARS = 120
_NAMES_IN_BANNER = 3
_INSET_MARGIN_PX = 8
_INSET_WIDTH_PX = (110, 210)

_GESTURES = {
    "book_side": "side",
    "book_piece": "piece",
    "book_same": "same",
    "book_keep_open": "keep_open",
    "book_later": "later",
    "book_alert": "alert",
    "book_double": "double",
    "book_resume": "resume",
    "book_previous_view": "previous",
    "book_next_view": "next",
}
_REPEATABLE = ("previous", "next")
# Keys of the frame in the other modes: nothing to move in a book.
_FRAME_KEYS = (
    Qt.Key.Key_Left,
    Qt.Key.Key_Right,
    Qt.Key.Key_Up,
    Qt.Key.Key_Down,
    Qt.Key.Key_Plus,
    Qt.Key.Key_Equal,
    Qt.Key.Key_Minus,
)


def _empty_snapshot(name: str) -> BookSnapshot:
    """What the panel shows without a cote."""
    return BookSnapshot(
        idno="",
        side=Side.RIGHT,
        openings=(),
        next_name=name,
        next_item=Item(1),
        next_view=1,
        next_is_view=False,
        photo_count=0,
        later_count=0,
        alert_count=0,
        can_piece=False,
        can_later=False,
    )


def _shown_names(names: list[str]) -> str:
    shown = ", ".join(names[:_NAMES_IN_BANNER])
    if len(names) > _NAMES_IN_BANNER:
        shown += t("book.and_more", count=len(names) - _NAMES_IN_BANNER)
    return shown


@dataclass
class _Note:
    """One line of the banner of this screen; `text` gives None once it is out of date."""

    key: tuple
    text: Callable[[BookSnapshot | None], str | None]
    names: list[str] = field(default_factory=list)  # photos it is waiting for


def _fixed_note(message: str) -> _Note:
    return _Note(("text", message), lambda _snapshot: message)


class _BookActions:
    """`BookActions` of the cote in hand, whichever session and cote that is."""

    def __init__(self, screen: BookCaptureScreen) -> None:
        self._screen = screen

    def _book(self) -> BookActions | None:
        session = self._screen.session
        if session is None or session.book is None:
            return None
        return session.book.actions

    def snapshot(self) -> BookSnapshot:
        book = self._book()
        if book is not None:
            return book.snapshot()
        return _empty_snapshot(t("book.no_cote", key=self._screen.key_of("focus_idno")))

    def set_side(self, side: Side) -> None:
        if book := self._book():
            book.set_side(side)

    def set_filter(self, value: Filter) -> None:
        if book := self._book():
            book.set_filter(value)

    def toggle_gesture(self, gesture: Gesture) -> None:
        if book := self._book():
            book.toggle_gesture(gesture)

    def toggle_keep_open(self) -> None:
        if book := self._book():
            book.toggle_keep_open()

    def set_open_side(self, side: Side | None) -> None:
        if book := self._book():
            book.set_open_side(side)

    def toggle_later(self) -> None:
        if book := self._book():
            book.toggle_later()

    def toggle_alert(self) -> ViewRef | None:
        book = self._book()
        return None if book is None else book.toggle_alert()

    def set_alert_text(self, view: ViewRef, text: str) -> None:
        if book := self._book():
            book.set_alert_text(view, text)

    def select(self, item: Item | None, view: int | None = None) -> None:
        if book := self._book():
            book.select(item, view)

    def step_view(self, step: int) -> None:
        if book := self._book():
            book.step_view(step)

    def resume(self) -> None:
        if book := self._book():
            book.resume()

    def set_first_page(self, number: int) -> None:
        if book := self._book():
            book.set_first_page(number)


class _PhotoInset(QWidget):
    """The photo shown small over the live view, with its name; a click exchanges them."""

    clicked = Signal()

    def __init__(self, palette: Palette, parent: QWidget) -> None:
        super().__init__(parent)
        self._colors = palette
        self.image: QImage | None = None
        self.caption = ""
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide()

    def set_content(self, image: QImage | None, caption: str) -> None:
        if image is not self.image or caption != self.caption:
            self.image, self.caption = image, caption
            self.update()

    def height_for(self, width: int) -> int:
        ratio = 4 / 3
        if self.image is not None and self.image.width() > 0:
            ratio = self.image.height() / self.image.width()
        return round(width * min(max(ratio, 0.66), 1.5)) + self.fontMetrics().height() + 14

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setPen(QPen(QColor(self._colors.button_border)))
        painter.setBrush(QColor(self._colors.panel))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        line = self.fontMetrics().height()
        box = self.rect().adjusted(5, 5, -5, -(line + 8))
        if self.image is not None and not self.image.isNull():
            size = self.image.size().scaled(box.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRect(0, 0, size.width(), size.height())
            target.moveCenter(box.center())
            painter.drawImage(target, self.image)
        painter.setPen(QColor(self._colors.text))
        text = self.fontMetrics().elidedText(
            self.caption, Qt.TextElideMode.ElideLeft, self.width() - 8
        )
        painter.drawText(
            QRect(4, self.height() - line - 4, self.width() - 8, line),
            Qt.AlignmentFlag.AlignCenter,
            text,
        )


class _TriggerBridge(QObject):
    """Carries the end of a shot from the camera thread to the screen."""

    triggerDone = Signal(object, object)  # token, list[Path] | None


class BookCaptureScreen(CaptureScreen):
    def __init__(self, *args: object, brightness: str = "normal", **kwargs: object) -> None:
        self._center: QWidget | None = None  # read by the repositioning done by the base
        # Answers of the camera: token, files, watched folder content at that moment.
        self._done: deque[tuple[object, list[Path] | None, frozenset[str] | None]] = deque()
        self._watched: Path | None = None
        self._bridge: _TriggerBridge | None = None
        super().__init__(*args, **kwargs)
        self._bridge = _TriggerBridge(self)
        self._bridge.triggerDone.connect(lambda _token, _files: self._drain_trigger_done())

        self._serial = 0  # a shot answered after its capture was left is ignored
        self._batch = 0
        self._dirty = False
        self._notices: list[str | _Note] = []
        self._drops: list[tuple[str, str]] = []
        self._other_warning = ""
        self._other_code = ""
        self._told: list[_Note] = []  # lines of the banner of this screen, while shown
        self._told_text = ""
        self._carried: dict[Path, list[str]] = {}  # given up by a stop, told at the next start
        self._left: deque[tuple[list[str], bool, str]] = deque()  # from the camera thread
        self._card_asked = False
        self._stop_notice = ""
        self._prefer_live = True
        self._syncing = False
        self._grid = False
        self._view_name: str | None = None  # view chosen by the operator, shown large
        self._photo_name: str | None = None  # photo the centre is about
        self._last_saved: str | None = None
        self._shown_key: tuple | None = None

        palette = make_palette(brightness)
        self._images = BookImages(self._view_path, self._decoder, parent=self)
        self._large = BookImages(
            self._view_path,
            self._decoder,
            long_edge=_LARGE_LONG_EDGE_PX,
            max_bytes=_LARGE_CACHE_BYTES,
            parent=self,
        )
        self._large.ready.connect(lambda _name: self._update_center())
        self._images.ready.connect(lambda _name: self._update_center())
        self.panel = BookPanel(
            _BookActions(self),
            self._images,
            self._book_keys(),
            brightness=brightness,
            parent=self,
        )
        self._build_layout(palette)
        self._build_fixes(palette)

        self.panel.acted.connect(self._on_acted)
        self.panel.failed.connect(self._on_panel_failed)
        self.panel.shoot_requested.connect(self.trigger_capture_remote)
        self.panel.view_changed.connect(self._on_view_changed)
        self.panel.grid_shown.connect(self._on_grid_shown)
        self.panel.note_closed.connect(self.setFocus)
        self.panel.reject_requested.connect(self.reject_current_image)
        self.panel.skipped.connect(self._on_skipped)
        # A cote already begun is taken as first written; the controller of the field
        # reads it through this, then the slot below runs.
        self._cote_note: Message | None = None
        self.idno.canonical = self._canonical_cote
        self.idno_edit.returnPressed.connect(lambda: self._safely("cote", self._after_cote))

    def _build_layout(self, palette: Palette) -> None:
        """Header, panel, console: the image area and the banners move into the panel."""
        layout = self.layout()
        layout.removeWidget(self.preview_area)
        self._center = QWidget()
        center_layout = QVBoxLayout(self._center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.addWidget(self.preview_area)
        self._center.installEventFilter(self)  # the preview is hidden behind the live view
        # The window must fit a 768 pixel high screen with every band shown.
        self.preview_area.setMinimumHeight(96)
        self.panel.set_center_widget(self._center)
        for banner in (
            self.go_to_name_edit,
            self.rename_edit,
            self.conflict_panel,
            self.warning_banner_widget,
            self.series_reset_banner,
            self.critical_banner,
        ):
            layout.removeWidget(banner)
            self.panel.add_below_center(banner)
        layout.insertWidget(1, self.panel, 1)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        if self.live_view_widget is not None:
            self.live_view_widget.setParent(self._center)
            self.live_view_widget.show()
        self.histogram_widget.setVisible(False)
        self.inset = _PhotoInset(palette, self._center)
        self.inset.clicked.connect(self.swap_views)
        self.inset.setToolTip(t("book.swap_tooltip", key=self.key_of("book_swap_view", BOOK)))

        # Header: the cote only; names and next photo are in the panel.
        for widget in (self.name_label, self.confidence_label, self.chart_button):
            widget.setVisible(False)
        self.idno_next_label.setVisible(False)
        self.stage_header_widget.layout().setContentsMargins(12, 2, 12, 2)

        # Console on one line: a book has no queue, list or progress to count.
        console = self.console_widget.layout()
        status_row, info_row = console.itemAt(0).layout(), console.itemAt(1).layout()
        status_row.removeWidget(self.status_label)
        info_row.insertWidget(0, self.status_label, 1)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        for widget in (self.next_label, self.queue_label, self.progress_label):
            widget.setVisible(False)
        console.setContentsMargins(9, 2, 9, 2)

    # --- correcting names ----------------------------------------------------------

    def _build_fixes(self, palette: Palette) -> None:
        """Rare actions, by click only: a band under the image, and one button by the
        call number."""
        self._asked: book_rename.Summary | None = None  # what the sentence on screen says
        self._asked_on: tuple[object, ...] = ()
        self._asked_gap = 0  # page the sentence would leave empty
        self.fixes = FixBar(palette)
        self.panel.add_below_center(self.fixes)
        self.cote_fix_button = KeyButton(palette, t("book.fix_cote"))
        self.stage_header_widget.layout().addWidget(self.cote_fix_button)
        self.cote_fix_button.clicked.connect(lambda: self._safely("fix", self._ask_cote))
        self.fixes.insert_requested.connect(lambda page: self._safely("fix", self._ask, page, 2))
        self.fixes.close_requested.connect(lambda page: self._safely("fix", self._ask, page, -2))
        self.fixes.cote_typed.connect(lambda cote: self._safely("fix", self._cote_typed, cote))
        self.fixes.confirmed.connect(lambda: self._safely("fix", self._confirm_fix))
        self.fixes.cancelled.connect(lambda: self._safely("fix", self._cancel_fix))

    def _fix_context(self) -> tuple[object, ...]:
        """A question is dropped as soon as the book or the chosen page changes."""
        snapshot = self.panel.snapshot
        if snapshot is None:
            return ()
        return snapshot.idno, snapshot.selected, snapshot.gesture, snapshot.photo_count

    def _update_fixes(self) -> None:
        session = self.session
        snapshot = self.panel.snapshot
        if session is None or session.book is None or snapshot is None:
            return
        if self.fixes.asking and self._fix_context() != self._asked_on:
            self._dismiss_fix()
        book = session.book.actions
        self.cote_fix_button.setVisible(book is not None)
        page = 0
        if snapshot.selected is not None:
            page = snapshot.selected.page
        elif snapshot.redo_name and isinstance(book, Book) and book.record.redo:
            page = book.record.redo[0].page  # just rejected: its gap may be closed
        offer = book_rename.offers(book, page) if isinstance(book, Book) and page else None
        insert = page if offer is not None and offer.insert else 0
        close = page if offer is not None and offer.close else 0
        # The gap just opened can be closed again without clicking it, until a photo.
        if not close and self._gap is not None and isinstance(book, Book):
            idno, gap, photos = self._gap
            here = (snapshot.idno, snapshot.photo_count) == (idno, photos)
            if here and book_rename.offers(book, gap).close:
                close = gap
        self.fixes.set_offers(insert, close)

    def _ask(self, page: int, step: int) -> None:
        summary = self._preview(lambda capture: capture.preview_shift(page, step))
        if summary is None:
            return
        self._asked_gap = page if step > 0 else 0
        self._asked, self._asked_on = summary, self._fix_context()
        self.fixes.ask(_fix_sentence(summary))

    def _ask_cote(self) -> None:
        if self.session is None or self.session.book is None:
            return
        self._asked, self._asked_on = None, self._fix_context()
        self.fixes.ask(t("book.fix_cote_hint"), cote=True)

    def _cote_typed(self, cote: str) -> None:
        try:
            summary = self.session.book.preview_cote(cote)
        except book_rename.Refused as refused:
            self._asked = None
            self.fixes.answer(_fix_refusal(refused), confirm=False)
            return
        self._asked = summary
        self.fixes.answer(_fix_sentence(summary), confirm=True)

    def _preview(
        self, ask: Callable[[BookCapture], book_rename.Summary]
    ) -> book_rename.Summary | None:
        session = self.session
        if session is None or session.book is None:
            return None
        try:
            return ask(session.book)
        except book_rename.Refused as refused:
            self._refuse_fix(refused)
            return None

    def _refuse_fix(self, refused: book_rename.Refused) -> None:
        self._dismiss_fix()
        self.session.journal.log(
            "NAMING", "book_renumber_refused", level="warn", details={"reason": refused.reason}
        )
        self._show_banner(_fix_refusal(refused), _CODE_REFUSED)

    def _confirm_fix(self) -> None:
        summary = self._asked
        session = self.session
        if summary is None or session is None or session.book is None:
            return
        self._dismiss_fix()
        try:
            events = session.book.renumber(summary)
        except book_rename.Refused as refused:
            self._refuse_fix(refused)
            return
        self._hide_refusal()
        snapshot = self.panel.snapshot
        if summary.kind == book_rename.INSERT and snapshot is not None:
            self._gap = (snapshot.idno, self._asked_gap, snapshot.photo_count)
        self._dispatch(events)
        self.setFocus()

    def _cancel_fix(self) -> None:
        self._dismiss_fix()
        self.setFocus()

    def _dismiss_fix(self) -> None:
        typing = self.fixes.cote_edit.hasFocus()
        self._asked = None
        self.fixes.dismiss()
        if typing:
            self.setFocus()

    def _on_renumbered(self, event: BookRenumbered) -> None:
        """Names now stand for other photos: nothing read under a name is kept."""
        self._images.clear()
        self._large.clear()
        self._view_name = self._photo_name = self._last_saved = None
        self._shown_key = None
        self.inset.set_content(None, "")
        self._loaded_preview_for = None
        self._current_preview_pixels = None
        self._refresh_preview_state()
        if self.session is not None and not self.idno.field_focused():
            self.idno_edit.setText(self.session.state.current_idno)
            self.idno.refresh_status(force=True)
        if event.status == "undone":
            self._notices.append(t("book.fix_undone", error=event.error))
        elif event.status == "stuck":
            self._notices.append(self._renaming_note(t("book.fix_stuck", error=event.error)))
        elif event.status == "blocked":
            text = t("book.fix_blocked", idno=event.idno)
            self._notices.append(self._renaming_note(text))
        elif event.status == "plan_dropped":
            self._notices.append(t("book.fix_plan_dropped"))
        elif event.error:
            self._notices.append(t("book.fix_done_missing", names=event.error))
        else:
            self._set_status(t("book.fix_done", photos=_photos(event.photos)))

    def _renaming_note(self, text: str) -> _Note:
        """Said as long as the renaming is unfinished."""

        def said(_snapshot: BookSnapshot | None) -> str | None:
            session = self.session
            unfinished = session is not None and session.book is not None and session.book.renaming
            return text if unfinished else None

        return _Note(("renaming",), said)

    def _disk_note(self, text: str) -> _Note:
        """Said as long as the disk trouble holds something up."""

        def said(_snapshot: BookSnapshot | None) -> str | None:
            return text if self.session is not None and self.session.disk_trouble else None

        return _Note(("disk",), said)

    # --- keys and texts ----------------------------------------------------------

    def key_of(self, action: str, context: str = CAPTURE) -> str:
        """The key of an action, as written on screen."""
        key = self._shortcuts[context].get(action, "")
        name = key_name(key)
        return display_key(key) if name == key else name

    def _book_keys(self) -> BookKeys:
        book = self._shortcuts[BOOK]
        return BookKeys(
            piece=book["book_piece"],
            same=book["book_same"],
            keep_open=book["book_keep_open"],
            later=book["book_later"],
            alert=book["book_alert"],
            double=book["book_double"],
            resume=book["book_resume"],
            previous=book["book_previous_view"],
            next=book["book_next_view"],
            shoot=self._shortcuts[CAPTURE]["trigger_capture"],
            reject=self._shortcuts[CAPTURE]["reject"],
            side=book["book_side"],
        )

    def set_shortcuts(self, shortcuts: dict[str, dict[str, str]]) -> None:
        super().set_shortcuts(shortcuts)
        self.panel.set_keys(self._book_keys())
        self.inset.setToolTip(t("book.swap_tooltip", key=self.key_of("book_swap_view", BOOK)))
        self._name_cote_field()
        self.panel.refresh()

    def _name_cote_field(self) -> None:
        key = self.key_of("focus_idno")
        self.idno_edit.setToolTip(t("book.cote_tooltip", shortcut=key))
        self.idno_edit.setPlaceholderText(t("book.cote_placeholder", shortcut=key))

    # --- lifecycle ---------------------------------------------------------------

    def start(self, **kwargs: object) -> None:
        self._reset_book_state()
        self._batch += 1  # what the start says is gathered into one banner
        try:
            super().start(**kwargs)
        finally:
            self._batch -= 1
        self._safely("start", self._after_start)

    def _show_recovery_report(self, report: RecoveryReport) -> None:
        """No window in a book: the banner names the photo, there is nothing to check."""
        if report.is_empty:
            return
        lines = report.summary_lines()
        if report.finalized_image:
            lines = lines[1:]  # that line asks to finalize an image
            self._notices.append(t("book.recovered", name=report.finalized_image))
        self._notices += [localized(line) for line in lines]

    def _after_start(self) -> None:
        session = self.session
        if session is None or session.book is None:
            return
        self._watched = Path(session.campaign.capture.watched_folder)
        self._name_cote_field()
        if self._camera_controller is None and not self._camera_unavailable:
            self._notices.append(t("book.camera_off", stop=self.key_of("stop_capture")))
        book = session.book.actions
        if book is not None and book.snapshot().redo_name:  # left to retake last time
            self._notices.append(self._redo_note())
        carried = self._carried.pop(session.paths.root, [])
        if carried:
            self._drops += [(name, "stopped") for name in carried]
        self._safely("leftover", self._tell_leftover)
        self._stop_notice = ""
        left = session.book.take_left_on_card()
        if left:
            self._notices.append(t("book.left_on_card", names=_shown_names(left)))
        _ = session.book.actions  # loads book.json now: what it lost is told at the start
        self._dirty = True
        self._dispatch(session.book.events())
        self.setFocus()

    def _tell_leftover(self) -> None:
        """Files still in the watched folder that no name is waiting for: never stored."""
        session = self.session
        folder = Path(session.campaign.capture.watched_folder)
        extensions = {e.lower() for e in session.campaign.capture.extensions}
        extra = tuple(session.campaign.capture.extra_ignored_suffixes)
        known = set(session.state.file_marks)
        known |= {f.name for f in session.state.ignored_files if f.reason == "leftover"}
        count = sum(
            1
            for path in session.fs.list_dir(folder)
            if is_candidate_file(path, extensions, extra_ignored_suffixes=extra)
            and path.name not in known
        )
        if count:
            session.journal.log(
                "CAPTURE", "book_leftover_files", level="warn", details={"count": count}
            )
            self._notices.append(t("book.leftover", count=count, folder=folder.name))

    def stop(self, *, wait_for_exports: bool = True) -> None:
        self._safely("stop", self._collect_pending_shots)
        self._batch += 1
        try:
            super().stop(wait_for_exports=wait_for_exports)
        finally:
            self._batch -= 1
            self._safely("leave", self._leave)

    def begin_shutdown(self) -> int:
        self._safely("stop", self._collect_pending_shots)
        return super().begin_shutdown()

    def finish_shutdown(self, *, wait_for_exports: bool) -> None:
        super().finish_shutdown(wait_for_exports=wait_for_exports)
        self._safely("leave", self._leave)

    def _collect_pending_shots(self) -> None:
        """A photo taken just before leaving is stored before the session closes."""
        session = self.session
        if session is None or session.book is None or self._camera_controller is None:
            return
        self._receive_last_shot()
        self._check_card()

    def _check_card(self) -> None:
        """A last photo that arrived too late is still on the card: it must be known."""
        if not self._camera_controller.is_connected():
            return
        self._card_asked = True
        self._camera_controller.check_card()
        deadline = time.perf_counter() + _CARD_WAIT_S
        while True:
            self._drain_files_left()  # shot answers keep their own path
            if not self._card_asked or time.perf_counter() >= deadline:
                break
            time.sleep(_STOP_STEP_S / 10)
        if self._card_asked:
            get_logger().warning("book screen: card not checked at stop")
            self._card_asked = False

    def _receive_last_shot(self) -> None:
        session = self.session
        if session.paused or not session.book.pending():
            return  # a paused file keeps its name and is stored at the next start
        self.status_label.setText(t("book.receiving_last"))
        self.status_label.repaint()
        deadline = time.perf_counter() + _STOP_WAIT_S
        while time.perf_counter() < deadline:
            self._drain_trigger_done()
            if not session.book.pending():
                break
            self._dispatch(
                session.pump(time.monotonic(), before_finalize_current=self._flush_pending_edits)
            )
            time.sleep(_STOP_STEP_S)
        self.status_label.setText("")

    def _leave(self) -> None:
        self.panel.stop()
        self._large.stop()
        self._reset_book_state()

    def _reset_book_state(self) -> None:
        self._serial += 1
        self._done.clear()
        self._notices.clear()
        self._drops.clear()
        self._other_warning = ""
        self._view_name = self._photo_name = self._last_saved = None
        self._shown_key = None
        self._shots = 0
        self._gap: tuple[str, int, int] | None = None  # call number, page, photo count
        self.preview_area.setVisible(True)
        self._images.clear()
        self._large.clear()
        self.inset.set_content(None, "")
        self.inset.hide()
        self.panel.note.dismiss()
        self._dismiss_fix()
        self._told.clear()
        self._told_text = ""
        if self._last_warning is not None and self._last_warning[0] in (_CODE, _CODE_REFUSED):
            self._hide_warning_banner()

    # --- the shutter ------------------------------------------------------------

    def trigger_capture_remote(self) -> None:
        """The shutter key and the "Shoot" button: the name is fixed, then the camera fires."""
        self._safely("shoot", self._shoot)

    def _shoot(self) -> None:
        session = self.session
        if session is None or session.book is None:
            return
        self.panel.commit_fields()  # a first page typed and not validated yet
        self._dismiss_fix()  # a photo changes what the sentence on screen announced
        refusal = self._shot_refusal()
        if refusal is None:
            shot = session.book.request_shot()
            self._dispatch(session.book.events())
            if shot is not None:
                self._fire(shot)
                return
            refusal = "no_book"
        session.journal.log(
            "NAMING", "book_shot_refused", level="warn", details={"reason": refusal}
        )
        message = t(
            f"book.shot_{refusal}",
            key=self.key_of("trigger_capture"),
            cote=self.key_of("focus_idno"),
            pause=self.key_of("pause_resume"),
            stop=self.key_of("stop_capture"),
        )
        self._show_banner(message, _CODE_REFUSED)

    def _shot_refusal(self) -> str | None:
        """Why no photo can be asked now; None when it can. No page is used up."""
        session = self.session
        if self._camera_controller is None:
            return "no_camera"
        if not self._camera_controller.is_connected():
            return "not_connected"
        if session.exports_suspended:
            return "suspended"
        if session.paused:
            return "paused"
        idno = session.state.current_idno
        if session.book.renaming:
            return "renaming"
        if self.idno.refused:
            return "bad_cote"
        if self.idno.field_focused() and self.idno_edit.text().strip() != idno:
            return "typing_cote"
        if not idno:
            self.idno.set_attention(True)
            return "no_cote"
        if session.book.actions is None:
            return "no_book"
        return None

    def _fire(self, shot: Shot) -> None:
        self._camera_trace.action("shutter requested")
        try:
            self._camera_controller.trigger_capture((self._serial, shot))
        except Exception:
            self.session.book.cancel_shot(shot)  # never sent: the page stays free
            self._dirty = True
            self._dispatch(self.session.book.events())
            raise
        self._hide_refusal()
        self._shots += 1
        self._gap = None
        if shot.over_limit:
            digits = self.session.campaign.book.digits
            self._tell([t("book.number_too_long", name=shot.name, digits=digits)])
        self._refresh_book()
        self._retell()

    def _on_camera_trigger_done(self, token: object, files: list[Path] | None) -> None:
        # Camera thread: queued, then carried to the screen. The queue also serves the
        # wait done when capture is left, where no signal can be delivered. The folder is
        # read here, before the next shot writes into it: a screen busy for a moment must
        # not take the next photo of a burst for the one that failed.
        present = None
        if files is not None and not files and self._watched is not None:
            try:
                present = frozenset(path.name for path in self._watched.iterdir())
            except OSError:
                get_logger().warning("book screen: watched folder unreadable", exc_info=True)
        self._done.append((token, files, present))
        if self._bridge is not None:
            try:
                self._bridge.triggerDone.emit(token, files)
            except RuntimeError:  # the screen is being destroyed
                get_logger().warning("book screen: shot answered after the screen closed")

    def take_stop_notice(self) -> str:
        notice, self._stop_notice = self._stop_notice, ""
        return notice

    def _on_camera_files_left(self, names: list[str], asked: bool, error: str) -> None:
        # Camera thread: queued like the shot answers.
        self._left.append((names, asked, error))
        if self._bridge is not None:
            try:
                self._bridge.triggerDone.emit(None, None)
            except RuntimeError:  # the screen is being destroyed
                get_logger().warning("book screen: card answered after the screen closed")

    def _card_answered(self, names: list[str], asked: bool, error: str) -> None:
        if asked:
            self._card_asked = False
        session = self.session
        if session is None or session.book is None:
            return
        session.book.left_on_card(names, error, keep=asked)
        if asked and names:
            self._stop_notice = t("book.left_on_card", names=_shown_names(names))
        self._dispatch(session.book.events())

    def _drain_files_left(self) -> None:
        while self._left:
            self._safely("card", self._card_answered, *self._left.popleft())

    def _drain_trigger_done(self) -> None:
        self._drain_files_left()
        while self._done:
            self._safely("trigger_done", self._trigger_answered, *self._done.popleft())

    def _trigger_answered(
        self, token: object, files: list[Path] | None, present: frozenset[str] | None
    ) -> None:
        if not (isinstance(token, tuple) and len(token) == 2):
            return
        serial, shot = token
        session = self.session
        if serial != self._serial or session is None or session.book is None:
            return
        session.book.trigger_done(shot, files, present=present)
        if files is not None and not files:
            self._clear_capture_trigger_deadline()
        self._dirty = True
        self._dispatch(session.book.events())

    # --- session events and banner -----------------------------------------------

    def _dispatch(self, events: list[SessionEvent]) -> None:
        self._batch += 1
        try:
            super()._dispatch(events)
        finally:
            self._batch -= 1
            self._safely("flush", self._flush_book)

    def _handle_event(self, event: object) -> None:
        if isinstance(event, ImageStateChanged) and event.new == "COMPLETED":
            return  # a book makes no export: nothing to say about them
        if isinstance(event, Warning) and event.code == "E-28" and "reason" in event.details:
            details = {**event.details, "message": self._cote_refusal(event.details)}
            event = Warning(code=event.code, details=details)
        super()._handle_event(event)
        self._safely("event", self._handle_book_event, event)

    def _handle_book_event(self, event: object) -> None:
        if isinstance(event, BookShotSaved):
            self._last_saved = event.name
            for note in self._told:
                if event.name in note.names:
                    note.names.remove(event.name)
            if self.session is not None and not self.session.book.pending():
                self._hide_refusal()
        elif isinstance(event, BookShotDropped):
            self._drops.append((event.name, event.reason))
            if event.reason == "stopped" and self.session is not None:
                self._carried.setdefault(self.session.paths.root, []).append(event.name)
        elif isinstance(event, BookRenameFailed):
            self._notices.append(t("book.rename_refused", old=event.old, new=event.new))
        elif isinstance(event, BookNameTaken):
            self._notices.append(t("book.name_taken", name=event.name, used=event.used))
        elif isinstance(event, BookCheckNames):
            self._notices.append(t("book.check_names", name=event.name, count=event.files))
        elif isinstance(event, BookExtraFiles):
            self._notices.append(
                t(
                    "book.extra_files",
                    name=event.name,
                    kept=event.kept,
                    left=_shown_names(list(event.left)),
                )
            )
        elif isinstance(event, BookFilesLeft):
            self._notices.append(t("book.left_on_card", names=_shown_names(list(event.names))))
        elif isinstance(event, BookLoaded):
            self._notices.extend(_load_notices(event))
        elif isinstance(event, BookRenumbered):
            self._on_renumbered(event)
        elif isinstance(event, ImageRenamed):
            self._images.rename(event.old, event.new)
            self._large.rename(event.old, event.new)
            if self._last_saved == event.old:
                self._last_saved = event.new
            self._shown_key = None
        elif isinstance(event, ImageRejected):
            self._images.forget(event.name)
            self._large.forget(event.name)
            if self._last_saved == event.name:
                self._last_saved = None
            self._shown_key = None
            self._notices.append(self._redo_note())
        elif isinstance(event, IdnoChanged):
            self._last_saved = None
            self._shown_key = None
            self._hide_refusal()
        elif not isinstance(event, ImageStateChanged | WarningCleared):
            return
        self._dirty = True

    def _flush_book(self) -> None:
        if self._batch:
            return
        if self._dirty:  # first: a notice depends on what the next photo now is
            self._dirty = False
            self._refresh_book()
        lines: list[str | _Note] = [
            self._drop_note(reason, [name for name, why in self._drops if why == reason])
            for reason in dict.fromkeys(r for _, r in self._drops)
        ]
        lines += self._notices
        other, self._other_warning = self._other_warning, ""
        if other and self._other_code == "E-32":
            other = self._disk_note(other)
        self._drops.clear()
        self._notices.clear()
        if lines:
            self._tell(([other] if other else []) + lines)
        else:
            self._retell()

    def _drop_note(self, reason: str, names: list[str]) -> _Note:
        note = _Note(("drop", reason, tuple(names)), lambda _snapshot: None, list(names))

        def text(snapshot: BookSnapshot | None) -> str | None:
            if not note.names:
                return None  # all of them have been taken since
            is_next = snapshot is not None and note.names == [snapshot.next_name]
            return t(
                "book.dropped_next" if is_next else "book.dropped",
                names=_shown_names(note.names),
                reason=t(f"book.drop_{reason}"),
                key=self.key_of("trigger_capture"),
            )

        note.text = text
        return note

    def _redo_note(self) -> _Note:
        """Said as long as a rejected photo is the next one to take."""

        def text(snapshot: BookSnapshot | None) -> str | None:
            if snapshot is None or not snapshot.redo_name:
                return None
            return t(
                "book.rejected_note",
                name=short_name(snapshot.redo_name, snapshot.prefix),
                key=self.key_of("trigger_capture"),
                back=self.key_of("book_resume", BOOK),
            )

        return _Note(("rejected",), text)

    def _banner_is_mine(self) -> bool:
        return (
            not self.warning_banner_widget.isHidden()
            and self._last_warning is not None
            and self._last_warning[0] == _CODE
        )

    def _show_warning_banner(self, code: str, details: dict[str, object]) -> None:
        if code == "E-28" and "message" in details:  # said in full, on as many lines
            wrapped = textwrap.fill(str(details["message"]), _BANNER_WIDTH_CHARS)
            details = {**details, "message": wrapped}
        if code not in (_CODE, _CODE_REFUSED) and self._batch:
            self._other_warning = format_warning(code, details)
            self._other_code = code
        super()._show_warning_banner(code, details)

    def _cote_refusal(self, details: dict[str, object]) -> str:
        """The refusal of a cote, in the words of this mode and in full."""
        reason = details["reason"]
        text = localized(reason)
        if not (isinstance(reason, Message) and reason.key.startswith("msg.book.cote_")):
            text = t("book.cote_refused", cote=details.get("idno", ""), reason=text)
        return text

    def _tell(self, lines: list[str | _Note]) -> None:
        """Adds to what the banner of this screen already says, while it is shown."""
        new = [_fixed_note(line) if isinstance(line, str) else line for line in lines]
        keys = {note.key for note in new}
        kept = self._told if self._banner_is_mine() else []
        self._told = [*(n for n in kept if n.key not in keys), *new][-_BANNER_LINES:]
        self._write_banner(force=True)

    def _retell(self) -> None:
        """Takes out of the banner what has stopped being true."""
        if self._told and self._banner_is_mine():
            self._write_banner(force=False)

    def _write_banner(self, *, force: bool) -> None:
        snapshot = self.panel.snapshot
        written = [(note, note.text(snapshot)) for note in self._told]
        self._told = [note for note, line in written if line]
        message = "\n".join(line for _, line in written if line)
        if not message:
            if self._banner_is_mine():
                self._hide_warning_banner()
        elif force or message != self._told_text:
            self._show_banner(message, _CODE)
        self._told_text = message

    def _show_banner(self, message: str, code: str) -> None:
        wrapped = "\n".join(
            textwrap.fill(line, _BANNER_WIDTH_CHARS) for line in message.split("\n")
        )
        self._show_warning_banner(code, {"message": wrapped})

    def _hide_refusal(self) -> None:
        if self._last_warning is not None and self._last_warning[0] == _CODE_REFUSED:
            self._hide_warning_banner()

    def toggle_pause(self) -> None:
        super().toggle_pause()
        if self.session is not None and not self.session.paused:
            self._hide_refusal()

    def _canonical_cote(self, typed: str) -> str:
        self._cote_note = None
        session = self.session
        if session is None or session.book is None:
            return typed
        check = session.book.canonical_cote(typed)
        if check is None:
            return typed
        self._cote_note = check.note
        return check.cote

    def _after_cote(self) -> None:
        """A refused cote stays being typed; what was made of an accepted one is said."""
        note, self._cote_note = self._cote_note, None
        if self.idno.refused:
            self.idno_edit.setFocus()
            self.idno_edit.selectAll()
        elif note is not None and self.session is not None and self.session.book is not None:
            self._tell([self._passing_note(localized(note))])

    def _passing_note(self, message: str) -> _Note:
        """Said until the next photo, or another call number."""

        def moment(snapshot: BookSnapshot | None) -> tuple[object, ...]:
            where = (snapshot.idno, snapshot.photo_count) if snapshot is not None else ()
            return (self._shots, *where)

        said = moment(self.panel.snapshot)
        return _Note(("cote",), lambda snapshot: message if moment(snapshot) == said else None)

    def _on_camera_connected(self) -> None:
        super()._on_camera_connected()
        self._hide_refusal()

    def _safely(self, action: str, call: Callable[..., object], *args: object) -> None:
        """Qt swallows an exception raised in a slot: logged, journaled and shown."""
        try:
            call(*args)
        except Exception as exc:
            get_logger().exception("book screen: %s failed", action)
            self._tell_failure(action, f"{type(exc).__name__}: {exc}")

    def _on_panel_failed(self, error: str) -> None:
        self._tell_failure("panel", error)

    def _tell_failure(self, action: str, error: str) -> None:
        try:
            if self.session is not None:
                self.session.journal.log(
                    "SYSTEM",
                    "error",
                    level="error",
                    details={"code": "E-09", "action": action, "error": error},
                    result="error",
                )
        except OSError:
            get_logger().exception("book screen: failure not journaled")
        self._tell([t("book.screen_error", error=error)])

    # --- the panel ----------------------------------------------------------------

    def _refresh_book(self) -> None:
        self.panel.refresh()
        self._update_center()
        self._update_fixes()

    def _on_skipped(self, name: str) -> None:
        idno = self.panel.snapshot.idno if self.panel.snapshot is not None else ""
        self._set_status(t("book.skipped", name=short_name(name, idno)))
        if self.session is not None:
            self.session.journal.log("REJECT", "retake_skipped", image=name)

    def _on_acted(self) -> None:
        self._hide_refusal()
        session = self.session
        if session is not None and session.book is not None:
            self._dispatch(session.book.events())
        self._safely("center", self._update_center)
        self._safely("fixes", self._update_fixes)

    def _on_view_changed(self, name: object) -> None:
        self._view_name = name if isinstance(name, str) else None
        self._safely("view", self._update_center)

    def _on_grid_shown(self, shown: bool) -> None:
        self._grid = shown

    # --- the two images -----------------------------------------------------------

    def _view_path(self, name: str) -> Path | None:
        session = self.session
        if session is None:
            return None
        for extension in session.campaign.capture.extensions:
            for variant in (extension, extension.upper()):
                path = session.paths.raw_dir / f"{name}{variant}"
                if path.is_file():
                    return path
        return None

    def _wanted_photo(self, snapshot: BookSnapshot) -> tuple[str | None, bool]:
        """(name, chosen by the operator) of the photo the centre is about."""
        view = shown_view(snapshot)
        if view is not None:
            return view.name, True
        subject: ItemInfo | None = snapshot.open_piece
        if subject is None and snapshot.selected is not None:
            subject = find_item(snapshot, snapshot.selected)
        if subject is not None:
            received = [v for v in subject.views if not v.pending]
            if received:
                return received[-1].name, snapshot.open_piece is None
        if snapshot.last is None:
            return None, False
        last = find_view(snapshot, snapshot.last)
        if last is not None and not last.pending:
            return last.name, False
        return self._last_saved, False  # on its way, or hidden by the filter

    def _update_center(self) -> None:
        snapshot = self.panel.snapshot
        session = self.session
        if self._center is None or snapshot is None or session is None:
            return
        name, chosen = self._wanted_photo(snapshot)
        self._photo_name = name
        current = session.state.current_image
        current_name = current.assigned_name if current is not None else None
        self._show_large(name, current_name, snapshot)
        pending = session.book.pending() if session.book is not None else []
        receiving = pending[0].name if pending and not chosen else None
        self._sync_live_view(receiving or name)
        caption = ""
        image = None
        if receiving is not None:  # never the previous photo under this name
            caption = t("book.inset_receiving", name=short_name(receiving, snapshot.prefix))
        elif name is not None:
            key = "book.inset_chosen" if chosen else "book.inset_last"
            caption = t(key, name=short_name(name, snapshot.prefix))
            image = self._images.image(name)
        self.inset.set_content(image, caption)

    def _show_large(self, name: str | None, current: str | None, snapshot: BookSnapshot) -> None:
        if name is not None and name == current:
            # The preview of the image at hand is already loading or loaded.
            ready = self._current_preview_pixels is not None
            if ready and self._loaded_preview_for == name and self._shown_key != ("current", name):
                self._shown_key = ("current", name)
                self._display_current_preview()
            elif not ready and self._shown_another(name):
                # Never left on another photo, rejected since or no longer looked at.
                self._shown_key = ("pending", name)
                self.preview_area.show_processing(name)
            return
        if name is not None:
            image = self._large.image(name)
            if image is not None:
                key = ("large", name, image.cacheKey())
                if key != self._shown_key:
                    self._shown_key = key
                    self.preview_area.show_image(_pixels(image))
                    self.preview_area.set_frame_overlay(None)
                return
            key = ("unreadable" if self._large.is_unreadable(name) else "loading", name)
            if key != self._shown_key:
                self._shown_key = key
                if key[0] == "unreadable":
                    self.preview_area.show_message(t("book.photo_unreadable", name=name))
                else:
                    self.preview_area.show_processing(name)
            return
        if self._stabilizing:
            source = next(iter(self._stabilizing)).name
            key = ("copying", source)
        else:
            key = ("waiting", snapshot.next_name if snapshot.idno else "")
        if key != self._shown_key:
            self._shown_key = key
            if key[0] == "copying":
                self.preview_area.show_stabilizing(key[1])
            else:
                self.preview_area.show_waiting(key[1])

    def _display_current_preview(self) -> None:
        # Another photo is on screen: the preview of the image at hand waits its turn.
        if self._photo_name is None or self._photo_name != self._loaded_preview_for:
            return
        self._shown_key = ("current", self._photo_name)
        super()._display_current_preview()

    def _refresh_preview_state(self) -> None:
        session = self.session
        if session is None:
            return
        current = session.state.current_image
        if current is None:
            self._loaded_preview_for = None
            self._current_frame_result = None
            self._current_preview_pixels = None
            self._end_frame_wait()
            self._reset_highlights()
        elif self._loaded_preview_for != current.assigned_name:
            self._load_preview(current.assigned_name, current.extension)
        self._safely("center", self._update_center)

    def _load_preview(self, name: str, extension: str, *, journal_action: str = "auto") -> None:
        self._current_preview_pixels = None  # never the previous photo under the new name
        self._shown_key = None
        super()._load_preview(name, extension, journal_action=journal_action)

    def _on_preview_failed(self, error: str, number: int) -> None:
        super()._on_preview_failed(error, number)
        if shiboken6.isValid(self) and self._photo_name != self._loaded_preview_for:
            self._shown_key = None  # the chosen photo comes back on screen

    def swap_views(self) -> None:
        """Live view large or photo large; a chosen photo goes back to the live view."""
        snapshot = self.panel.snapshot
        if self._view_name is not None or self._grid:
            self._prefer_live = True
            for _ in range(3):  # the view, then the grid it came from
                if self._view_name is None and not self._grid:
                    break
                if not self.panel.trigger("resume") or self.panel.snapshot is snapshot:
                    break
        elif self.live_view_widget is not None and self.live_view_widget.is_live():
            self._prefer_live = not self._prefer_live
        else:
            self._set_status(t("book.no_live", key=self.key_of("toggle_live_view")))
        self._safely("center", self._update_center)

    def _shown_another(self, name: str) -> bool:
        key = self._shown_key
        return key is not None and key[0] in ("large", "loading", "unreadable") and key[1] != name

    def _sync_live_view(self, photo: str | None) -> None:
        """Live view large between shots unless the operator prefers the photo."""
        widget = self.live_view_widget
        large = (
            widget is not None
            and widget.is_live()
            and not widget.isHidden()
            and self._prefer_live
            and self._view_name is None
        )
        if widget is not None and widget.expanded != large:
            self._syncing = True
            try:
                widget.expand() if large else widget.collapse()
            finally:
                self._syncing = False
        if self.preview_area.isHidden() != large:  # never two large images on top of each other
            self.preview_area.setVisible(not large)
        visible = large and photo is not None
        if self.inset.isHidden() == visible:
            self.inset.setVisible(visible)
        self._reposition_live_view()

    def _reposition_live_view(self) -> None:
        if self._center is None:
            return
        area = self._center.rect()
        container = QRectF(area)
        widget = self.live_view_widget
        inset = self.inset if hasattr(self, "inset") else None
        if inset is not None and not inset.isHidden():
            low, high = _INSET_WIDTH_PX
            width = max(low, min(high, area.width() // 6))
            height = inset.height_for(width)
            room = area.height() - 2 * _INSET_MARGIN_PX
            if height > room > 0:
                width, height = max(low // 2, width * room // height), room
            inset.setGeometry(
                area.width() - width - _INSET_MARGIN_PX,
                area.height() - height - _INSET_MARGIN_PX,
                width,
                height,
            )
            # The live view takes what the photo leaves: neither covers the other.
            container.setWidth(max(0, area.width() - width - 2 * _INSET_MARGIN_PX))
        if widget is not None:
            # On a full-size screen the panel keeps all its settings.
            widget.hides_cramped_controls = self.width() < _SMALL_SCREEN_PX
            widget.setGeometry(widget.size_for(container).toRect())
            widget.raise_()
        if inset is not None:
            inset.raise_()

    def _reposition_histogram(self) -> None:
        pass  # no histogram: the clipping warning stays in the console line

    def _on_live_view_expanded_changed(self, expanded: bool) -> None:
        super()._on_live_view_expanded_changed(expanded)
        widget = self.live_view_widget
        if self._syncing or widget is None or not widget.is_live():
            return
        self._prefer_live = expanded
        if expanded and self._view_name is not None:
            self.panel.trigger("resume")
        self._safely("center", self._update_center)

    def _on_camera_frame(self, frame: LiveViewFrame) -> None:
        was_live = self.live_view_widget is not None and self.live_view_widget.is_live()
        super()._on_camera_frame(frame)
        if not was_live:
            self._safely("center", self._update_center)

    def toggle_live_view(self) -> None:
        super().toggle_live_view()
        self._safely("center", self._update_center)

    def toggle_live_view_panel_visibility(self) -> None:
        super().toggle_live_view_panel_visibility()
        self._safely("center", self._update_center)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._center and event.type() == QEvent.Type.Resize:
            self._reposition_live_view()
        return False

    # --- keys ---------------------------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self.panel.field_focused():  # typing an alert reason or the first page
            if not self.take_idno_key(event):  # a barcode reading starts with that key
                QWidget.keyPressEvent(self, event)
            return
        typing = (
            self._suppress_next_capture_key
            or self.session is None
            or self._pending_conflict is not None
            or self.idno.field_focused()
        )
        leaving_cote = self.idno.field_focused() and event.key() == Qt.Key.Key_Escape
        if typing or not self._book_key(event):
            super().keyPressEvent(event)
        if leaving_cote and self._last_warning is not None and self._last_warning[0] == "E-28":
            self._hide_warning_banner()  # the refusal of what has just been given up

    def _book_key(self, event: QKeyEvent) -> bool:
        """The keys of this screen, read before those of the frame; true if consumed."""
        book = self._shortcuts[BOOK]
        capture = self._shortcuts[CAPTURE]
        repeat = event.isAutoRepeat()
        if matches(event, capture["trigger_capture"]):
            if not repeat:  # a key held down is one photo
                self.trigger_capture_remote()
        elif matches(event, capture["reject"]):
            if not repeat:
                self.reject_current_image()
        elif action := next((g for a, g in _GESTURES.items() if matches(event, book[a])), None):
            if not repeat or action in _REPEATABLE:
                self._safely(action, self.panel.trigger, action)
        elif matches(event, book["book_swap_view"]):
            if not repeat:
                self.swap_views()
        elif event.key() == Qt.Key.Key_Escape:
            if not repeat and not self._give_up_choice():
                return False  # nothing open nor chosen: the capture stops
        elif event.key() not in _FRAME_KEYS:
            return False
        event.accept()
        return True

    def _give_up_choice(self) -> bool:
        """Escape first closes what is open or chosen; false when there was nothing."""
        snapshot = self.panel.snapshot
        if self.fixes.asking:
            self._safely("fix", self._cancel_fix)
        elif self.panel.note.view is not None:
            self.panel.note.dismiss()
        elif (
            snapshot is not None
            and snapshot.can_resume
            and (snapshot.selected, snapshot.selected_view, snapshot.gesture) != (None,) * 3
        ):
            self._safely("resume", self.panel.trigger, "resume")
        else:
            return False
        return True

    def reject_current_image(self) -> None:
        """R, the button or the menu: the chosen photo, else the last one."""
        self._safely("reject", self._reject)

    def _reject(self) -> None:
        session = self.session
        if session is None or session.book is None:
            return
        self.panel.commit_fields()
        self.panel.refresh()  # what the button names is what goes
        snapshot = self.panel.snapshot
        keys = {
            "key": self.key_of("reject"),
            "pause": self.key_of("pause_resume"),
            "shoot": self.key_of("trigger_capture"),
            "back": self.key_of("book_resume", BOOK),
        }
        if session.book.pending() or self._stabilizing:
            why = "reject_paused" if session.paused else "reject_receiving"
            return self._refuse_reject(why, t(f"book.{why}", **keys))
        target = snapshot.reject if snapshot is not None else None
        if target is None or target.reason:
            why = "reject_none" if target is None else f"reject_{target.reason}"
            if target is not None and target.item is not None:
                keys["subject"] = item_label(target.item)
                keys["count"] = target.count
            if target is not None and target.name:
                keys["name"] = short_name(target.name, snapshot.prefix)
            return self._refuse_reject(why, t(f"book.{why}", **keys))
        try:
            events = session.book.reject(target.ref)
        except NotRejected as exc:
            name = short_name(target.name, snapshot.prefix)
            message = t("book.reject_failed", name=name, error=str(exc))
            self._dispatch(session.book.events())
            return self._show_banner(message, _CODE_REFUSED)
        self._hide_refusal()
        self._dirty = True
        self._dispatch(events)
        self._refresh_banner()
        self._refresh_preview_state()

    def _refuse_reject(self, reason: str, message: str) -> None:
        self.session.journal.log(
            "REJECT", "reject_refused", level="warn", details={"reason": reason}
        )
        self._show_banner(message, _CODE_REFUSED)

    # --- nothing is framed, inverted, renamed or listed in a book -----------------

    def toggle_master_preview(self) -> None:
        pass

    def cycle_preview_action(self, *, direction: int = 1) -> None:
        pass

    def recompute_frame(self) -> None:
        pass

    def rotate_image_action(self, *, direction: int = 1) -> None:
        pass

    def toggle_white_balance_picker(self) -> None:
        pass

    def _toggle_guides(self) -> None:
        pass

    def rename_current_image(self) -> None:
        pass

    def open_go_to_name(self) -> None:
        pass

    def reopen_image_for_correction(self, name: str) -> None:
        pass

    def toggle_chart(self, *_args: object) -> None:
        pass

    def request_series_reset(self, *_args: object) -> None:
        pass


def _photos(count: int) -> str:
    return t("book.photos_one") if count == 1 else t("book.photos", count=count)


def _fix_sentence(summary: book_rename.Summary) -> str:
    values = vars(summary) | {"photos": _photos(summary.photos)}
    if summary.kind == book_rename.COTE:
        return t("book.fix_names" if summary.photos else "book.fix_no_names", **values)
    one = summary.first == summary.last
    return t("book.fix_one_page" if one else "book.fix_pages", **values)


def _fix_refusal(refused: book_rename.Refused) -> str:
    if refused.reason == "cote":
        return localized(refused.details["text"].args[0])
    return t(f"book.fix_refused_{refused.reason}", **refused.details)


def _load_notices(event: BookLoaded) -> list[str]:
    """What `book.json` lost or got back, in the operator's words."""
    report = event.report
    lines = []
    if report.source == "backup":
        lines.append(t("book.loaded_backup"))
    elif report.source == "rebuilt":
        lines.append(t("book.loaded_rebuilt"))
    if report.source != "rebuilt" and (report.added or report.missing):
        lines.append(
            t("book.loaded_repaired", added=len(report.added), missing=len(report.missing))
        )
    if report.lost:
        lines.append(t("book.loaded_lost", count=len(report.lost)))
    return lines


def _pixels(image: QImage) -> np.ndarray:
    """RGB array of an image, as `PreviewArea.show_image` takes it."""
    rgb = image.convertToFormat(QImage.Format.Format_RGB888)
    height, width, stride = rgb.height(), rgb.width(), rgb.bytesPerLine()
    data = np.frombuffer(rgb.constBits(), dtype=np.uint8, count=stride * height)
    return data.reshape(height, stride)[:, : width * 3].reshape(height, width, 3).copy()
