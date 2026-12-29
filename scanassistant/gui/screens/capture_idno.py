"""Idno naming of the capture screen: field, scanner input, colour chart, restart at 001.

`IdnoController` creates these widgets (the capture screen places them in its layout) and
owns their state. It reaches the screen only through `ScreenCalls`. Keys stay received by
the screen, which hands them over while the idno field has the focus.
"""

from __future__ import annotations

import contextlib
import functools
import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFocusEvent, QKeyEvent
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from scanassistant.core.events import (
    ChartArmedChanged,
    IdnoChanged,
    IdnoConfirmed,
    SeriesResetDone,
    SeriesResetExpired,
    SeriesResetRequested,
    SessionEvent,
)
from scanassistant.core.events import Warning as WarningEvent
from scanassistant.core.session import CaptureSession
from scanassistant.gui.shortcuts import matches
from scanassistant.i18n import display_key, t
from scanassistant.journal.techlog import get_logger

# Wide enough to read a 32-character idno at the idno field font size.
_IDNO_FIELD_MIN_WIDTH = 440
_IDNO_CONFIRMED_FLASH_MS = 1500
# Unexpected internal error: the code also used when the polling loop crashes.
_CODE_INTERNAL = "E-09"
# Warnings that describe the current idno (or the text refused for it): shown again for
# a new idno, never kept once they stop being true.
_IDNO_BOUND_WARNINGS = ("E-27", "E-28", "E-30", "A-10", "A-11", "A-12")


@dataclass(frozen=True)
class ScreenCalls:
    """What the idno controller needs from the capture screen."""

    session: Callable[[], CaptureSession | None]
    focus_shortcut: Callable[[], str]
    focus_screen: Callable[[], None]
    # The Enter that validated the field must not act on the capture afterwards.
    suppress_next_capture_key: Callable[[], None]
    dispatch: Callable[[list[SessionEvent]], None]
    set_status: Callable[[str], None]
    last_warning: Callable[[], tuple[str, dict[str, object]] | None]
    warning_hidden: Callable[[], bool]
    show_warning: Callable[[str, dict[str, object]], None]
    hide_warning: Callable[[], None]
    refresh_banner: Callable[[], None]
    refresh_preview: Callable[[], None]
    queue_changed: Callable[[], None]


class _IdnoEdit(QLineEdit):
    """Idno field: reports the loss of focus, and keeps Tab inside itself."""

    focus_lost = Signal()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        # Switching windows must not discard what the operator was typing.
        if event.reason() not in (
            Qt.FocusReason.ActiveWindowFocusReason,
            Qt.FocusReason.PopupFocusReason,
        ):
            self.focus_lost.emit()

    def focusNextPrevChild(self, next: bool) -> bool:  # noqa: A002
        # Tab in the field must neither pause the capture nor wander to a banner
        # button; Escape or a click on the screen leaves the field.
        return True


def _slot(action: str) -> Callable[[Callable[..., None]], Callable[..., None]]:
    """Slot of the idno field or banner: an exception is logged and shown, never lost.

    PySide6 swallows exceptions at the slot boundary, so a failure would otherwise leave
    the operator with a field that silently does nothing.
    """

    def decorate(method: Callable[..., None]) -> Callable[..., None]:
        @functools.wraps(method)
        def wrapper(self: IdnoController, *args: object, **kwargs: object) -> None:
            try:
                method(self, *args, **kwargs)
            except Exception as exc:
                self._slot_failed(action, exc)

        return wrapper

    return decorate


class IdnoController(QObject):
    """Idno widgets of the capture screen and the rules that drive them.

    The widgets exist for every campaign and are shown only when the running one names its
    images by idno; a CSV campaign never sees them.
    """

    def __init__(self, parent: QObject, calls: ScreenCalls) -> None:
        super().__init__(parent)
        self._calls = calls
        self.by_idno = False
        self.next_name = ""  # name the next photo will get, "" while unknown
        self._refused = False  # the text in the field was refused: keep it
        self._via = "click"  # "f2" once the field was focused by its shortcut
        self._first_key_at: float | None = None
        self._status_key: tuple[str, int, bool] | None = None
        # Text the entry stands for, when a mode reads it differently from how it was typed.
        self.canonical: Callable[[str], str] = lambda text: text
        self._build_header()
        self._build_restart()

    # --- widgets -------------------------------------------------------------------

    def _build_header(self) -> None:
        """Idno field, "Chart" button and next-name preview, for the stage header."""
        self.edit = _IdnoEdit()
        self.edit.setProperty("role", "idno")
        # Never reached by Tab (the screen keeps the focus); a click or F2 gives it the focus.
        self.edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.edit.setMinimumWidth(_IDNO_FIELD_MIN_WIDTH)
        self.edit.returnPressed.connect(self._submit)
        self.edit.textEdited.connect(self._on_edited)
        self.edit.focus_lost.connect(self._on_focus_lost)

        self.chart_button = QPushButton(t("capture.chart_button"))
        self.chart_button.setCheckable(True)
        self.chart_button.setProperty("role", "chart")
        self.chart_button.setToolTip(t("capture.chart_tooltip"))
        # A button that kept the focus would take Space and Enter from the screen.
        self.chart_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.chart_button.clicked.connect(self.toggle_chart)

        self.next_label = QLabel()
        self.next_label.setProperty("role", "secondary")
        self.chart_label = QLabel(t("capture.chart_armed"))
        self.chart_label.setProperty("role", "warning")
        self.chart_label.setVisible(False)
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._end_flash)

        field_row = QHBoxLayout()
        field_row.addWidget(self.edit, 1)
        field_row.addWidget(self.chart_button)
        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.addLayout(field_row)
        column.addWidget(self.next_label)
        column.addWidget(self.chart_label)
        self.container = QWidget()
        self.container.setLayout(column)
        self.container.setVisible(False)

    def _build_restart(self) -> None:
        """ "Restart at 001": the button offered in the warning banner, then a two-step
        confirmation in a banner with two buttons, no popup."""
        self.restart_button = QPushButton(t("capture.series_restart_button"))
        self.restart_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.restart_button.setProperty("role", "warning-banner-action")
        self.restart_button.setVisible(False)
        self.restart_button.clicked.connect(self.request_series_reset)

        self.reset_label = QLabel()
        self.reset_label.setWordWrap(True)
        # Mouse only: no key (Enter included) can confirm.
        self.confirm_button = QPushButton(t("capture.series_restart_confirm"))
        self.confirm_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.confirm_button.clicked.connect(self._confirm_series_reset)
        self.cancel_button = QPushButton(t("capture.series_restart_cancel"))
        self.cancel_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cancel_button.clicked.connect(self._cancel_series_reset)
        row = QHBoxLayout()
        row.addWidget(self.reset_label, 1)
        row.addWidget(self.confirm_button)
        row.addWidget(self.cancel_button)
        self.reset_banner = QWidget()
        self.reset_banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.reset_banner.setProperty("role", "warning-bar")
        self.reset_banner.setLayout(row)
        self.reset_banner.setVisible(False)
        self.reset_timer = QTimer(self)
        self.reset_timer.setSingleShot(True)
        self.reset_timer.timeout.connect(self._expire_series_reset)

    # --- campaign and display ------------------------------------------------------

    def configure(self, by_idno: bool) -> None:
        """Shows the idno widgets for an idno campaign, hides them for a CSV one."""
        self.by_idno = by_idno
        self.container.setVisible(by_idno)
        self.restart_button.setVisible(False)
        self.reset_series_banner()
        self._status_key = None
        self.next_name = ""
        self._refused = False
        self._via = "click"
        self._first_key_at = None
        self.set_attention(False)
        session = self._calls.session()
        if by_idno and session is not None:
            self.edit.setText(session.state.current_idno)
            self._sync_chart_button(session.state.chart_armed)
            self.refresh_tooltip()
            self.refresh_status(force=True)
        else:
            self.edit.clear()
            self._sync_chart_button(False)
            self.next_label.clear()

    def refresh_tooltip(self) -> None:
        key = display_key(self._calls.focus_shortcut())
        self.edit.setToolTip(t("capture.idno_tooltip", shortcut=key))
        self.edit.setPlaceholderText(t("capture.idno_placeholder", shortcut=key))

    def set_attention(self, attention: bool) -> None:
        """Highlights the field: a file waits for an idno, or its text was refused."""
        if bool(self.edit.property("attention")) == attention:
            return
        self.edit.setProperty("attention", attention)
        style = self.edit.style()
        style.unpolish(self.edit)
        style.polish(self.edit)

    def refresh_status(self, *, force: bool = False) -> None:
        """Next name and "waiting" highlight, recomputed only when something they depend on
        changed (the status reads the disk)."""
        session = self._calls.session()
        if session is None or not self.by_idno:
            return
        key = (session.state.current_idno, len(session.inventory.rows), session.state.chart_armed)
        if not force and key == self._status_key:
            return
        self._status_key = key
        status = session.idno_status()
        if not status.idno:
            text = t("capture.idno_next_waiting")
        elif status.next_name:
            text = t("capture.idno_next_name", name=status.next_name)
        else:
            text = t("capture.idno_next_problem", problem=status.problem or "?")
        self.next_name = status.next_name or ""
        self.next_label.setText(text)
        self.set_attention(status.files_without_idno > 0 or self._refused)
        self._sync_chart_button(status.chart_armed)

    def warning_shown(self, code: str) -> None:
        """The warning banner now shows `code`: the restart is offered with A-10 only."""
        self.restart_button.setVisible(code == "A-10" and self.by_idno)

    def refresh_warning(self) -> None:
        """Keeps a displayed idno banner true to the current idno.

        A banner about another idno disappears. The "already has n images" banner follows
        the series (count and next name), disappears when the series is empty, and replaces
        a restart refusal once nothing blocks the restart any more (the button is back).
        """
        session = self._calls.session()
        warning = self._calls.last_warning()
        if session is None or not self.by_idno or warning is None:
            return
        if self._calls.warning_hidden():
            return
        code, details = warning
        if code not in ("A-10", "A-11", "A-12", "E-30"):
            return
        status = session.idno_status()
        if details.get("idno") != status.idno:
            self._calls.hide_warning()
        elif code in ("A-10", "E-30"):
            if not status.existing or not status.next_name:
                self._calls.hide_warning()
            elif code == "A-10" or session.series_reset_blocker() is None:
                fresh = {"idno": status.idno, "n": len(status.existing), "next": status.next_name}
                if code != "A-10" or fresh != details:
                    self._calls.show_warning("A-10", fresh)

    def _sync_chart_button(self, armed: bool) -> None:
        blocked = self.chart_button.blockSignals(True)
        self.chart_button.setChecked(armed)
        self.chart_button.blockSignals(blocked)
        self.chart_label.setVisible(armed and self.by_idno)

    @_slot("idno_status")
    def _end_flash(self) -> None:
        self.refresh_status(force=True)

    def _hide_warning_about(self, *codes: str) -> None:
        warning = self._calls.last_warning()
        if warning is not None and warning[0] in codes:
            self._calls.hide_warning()

    # --- session events ------------------------------------------------------------

    def handle_idno_event(self, event: object) -> None:
        if isinstance(event, IdnoChanged):
            self._refused = False
            self.set_attention(False)
            self.edit.setText(event.idno)
            # A new idno answers a waiting file and a refused name, makes the previous
            # idno's banners false and withdraws a pending restart. The warnings of the new
            # idno follow in the same batch of events.
            self._hide_warning_about(*_IDNO_BOUND_WARNINGS)
            self.reset_series_banner(cancel_session=True)
            self.refresh_status(force=True)
            self._calls.refresh_preview()  # "next: <name>" of the waiting preview
        elif isinstance(event, IdnoConfirmed):
            self.edit.setText(event.idno)
            self._hide_warning_about("E-28")  # the refused text is replaced by the current idno
            self.next_label.setText(t("capture.idno_confirmed"))
            self._flash_timer.start(_IDNO_CONFIRMED_FLASH_MS)
        elif isinstance(event, ChartArmedChanged):
            self._sync_chart_button(event.armed)

    def handle_series_reset_event(self, event: object) -> None:
        if isinstance(event, SeriesResetRequested):
            self.reset_label.setText(
                t("capture.series_restart_question", idno=event.idno, count=event.count)
            )
            self.reset_banner.setVisible(True)
            self.reset_timer.start(round(event.expires_in_s * 1000))
        elif isinstance(event, SeriesResetExpired):
            self.reset_series_banner()
            self._calls.set_status(t("capture.series_restart_expired", idno=event.idno))
        elif isinstance(event, SeriesResetDone):
            self.reset_series_banner()
            self._hide_warning_about("A-10")
            self._calls.set_status(
                t(
                    "capture.series_restart_done",
                    idno=event.idno,
                    count=len(event.names),
                    files=event.files,
                )
            )

    # --- focus and keys ------------------------------------------------------------

    @property
    def refused(self) -> bool:
        """The last text given was refused and is still in the field."""
        return self._refused

    def field_focused(self) -> bool:
        return self.by_idno and self.edit.hasFocus()

    def focus_field(self) -> None:
        """F2: the field takes the focus with its whole text selected (the next reading or
        typing replaces it). Without effect for a CSV campaign."""
        if not self.by_idno:
            return
        self._via = "f2"
        self._first_key_at = None
        self.edit.setFocus()
        self.edit.selectAll()

    def handle_key(self, event: QKeyEvent) -> bool:
        """Keys reaching the screen while the idno field has the focus.

        The field consumes printable keys; what comes up here (Enter, Escape, F2, arrows
        up and down, shortcuts with modifiers) never acts on the capture. False for a key
        left to the default handling of the screen.
        """
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._restore_text()
            self._release_focus()
        elif matches(event, self._calls.focus_shortcut()):
            self.focus_field()
        elif key not in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            return False
        # Enter: `returnPressed` validates; it must never finalize the image.
        event.accept()
        return True

    def _restore_text(self) -> None:
        self._refused = False
        session = self._calls.session()
        if session is not None:
            self.edit.setText(session.state.current_idno)
        self.set_attention(False)

    def _release_focus(self) -> None:
        self._via = "click"
        self._first_key_at = None
        self._calls.focus_screen()

    def _on_edited(self, _text: str) -> None:
        if self._first_key_at is None:
            self._first_key_at = time.monotonic()
        self._refused = False

    @_slot("idno_focus_lost")
    def _on_focus_lost(self) -> None:
        """The field shows the current idno again unless its text was refused (kept to fix)."""
        session = self._calls.session()
        if self.by_idno and session is not None and not self._refused:
            self.edit.setText(session.state.current_idno)

    # --- actions -------------------------------------------------------------------

    @_slot("idno_submit")
    def _submit(self) -> None:
        session = self._calls.session()
        if session is None or not self.by_idno:
            return
        text = self.canonical(self.edit.text())
        started = self._first_key_at
        duration_ms = round((time.monotonic() - started) * 1000) if started is not None else None
        via = self._via
        # `returnPressed` leaves Enter unaccepted: it would reach the screen once the focus
        # is back on it and finalize the image.
        self._calls.suppress_next_capture_key()
        self._first_key_at = None
        self._via = "click"
        events = session.set_idno(text, via=via, chars=len(text.strip()), duration_ms=duration_ms)
        refused = any(isinstance(e, WarningEvent) and e.code == "E-28" for e in events)
        self._refused = refused
        self._calls.dispatch(events)
        if refused:
            self.set_attention(True)
        else:
            self._restore_text()
        self._calls.focus_screen()
        self._calls.refresh_banner()

    @_slot("chart")
    def toggle_chart(self, *_args: object) -> None:
        """ "Chart" button, menu or key: the next detected file is (or no longer is) a colour
        chart photo."""
        session = self._calls.session()
        if session is None or not self.by_idno:
            return
        self._calls.dispatch(session.set_chart_armed(not session.state.chart_armed))
        self._sync_chart_button(session.state.chart_armed)

    @_slot("series_reset_request")
    def request_series_reset(self, *_args: object) -> None:
        """First step of "Restart at 001" (banner button or menu): asks for confirmation."""
        session = self._calls.session()
        if session is None or not self.by_idno:
            return
        self._calls.dispatch(session.request_series_reset())

    @_slot("series_reset_confirm")
    def _confirm_series_reset(self) -> None:
        session = self._calls.session()
        self.reset_series_banner()
        if session is None or not self.by_idno:
            return
        self._calls.dispatch(session.confirm_series_reset())
        self._calls.refresh_banner()
        self._calls.refresh_preview()
        self.refresh_status(force=True)
        self._calls.queue_changed()

    @_slot("series_reset_cancel")
    def _cancel_series_reset(self) -> None:
        self.reset_series_banner(cancel_session=True)
        self._calls.set_status(t("capture.series_restart_cancelled"))

    @_slot("series_reset_expire")
    def _expire_series_reset(self) -> None:
        session = self._calls.session()
        if session is None:
            return
        idno = session.state.current_idno
        self.reset_series_banner(cancel_session=True)
        self.handle_series_reset_event(SeriesResetExpired(idno=idno))

    def reset_series_banner(self, *, cancel_session: bool = False) -> None:
        self.reset_timer.stop()
        self.reset_banner.setVisible(False)
        session = self._calls.session()
        if cancel_session and session is not None and self.by_idno:
            session.cancel_series_reset()

    def _slot_failed(self, action: str, exc: Exception) -> None:
        """An exception of an idno slot: technical log, JSONL and banner (never silent)."""
        with contextlib.suppress(Exception):  # reporting must not raise in its turn
            get_logger().exception("idno field: %s raised unexpectedly", action)
            session = self._calls.session()
            if session is not None:
                session.journal.log(
                    "SYSTEM",
                    "error",
                    level="error",
                    details={
                        "code": _CODE_INTERNAL,
                        "action": action,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                    result="error",
                )
            message = t("capture.idno_internal_error")
            self._calls.set_status(message)
            self._calls.show_warning(_CODE_INTERNAL, {"message": message})
