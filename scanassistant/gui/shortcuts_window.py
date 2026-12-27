"""F1: every shortcut in a table, keys on the left, grouped by what they act on.

The actions come from the same table as Preferences > Shortcuts; those the open
campaign does not use are greyed.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from scanassistant.gui.shortcuts import (
    ACTION_LABEL_KEYS,
    BOOK,
    CAPTURE,
    CAPTURE_IN_BOOK,
    DEFAULT_SHORTCUTS,
    GLOBAL,
    NAME_CONFLICT,
)
from scanassistant.gui.widgets.pin_checkbox import make_pin_checkbox
from scanassistant.i18n import display_key, t
from scanassistant.project.campaign import MODE_BOOK, MODE_MASTER, MODE_SIMPLE

_KEY_WIDTH = 150
_WIDTH, _HEIGHT = 900, 700
_GREY = "#6b7280"

# (title, actions) per column. A capture or global action listed nowhere is added
# to the last group of its column, so that none can be missing.
_COLUMNS: tuple[tuple[tuple[str, tuple[str, ...]], ...], ...] = (
    (
        (
            "shot",
            (
                "trigger_capture", "finalize", "reject", "rotate", "go_to_name",
                "rename_current", "focus_idno", "mark_chart", "pick_white_balance",
                "recompute_frame", "pause_resume", "stop_capture",
            ),
        ),
        ("frame", ()),
    ),
    (
        (
            "view",
            (
                "toggle_live_view", "toggle_live_view_panel", "toggle_live_view_zoom",
                "toggle_center_cross", "cycle_live_view_gain", "master_preview",
                "cycle_preview", "toggle_guides",
            ),
        ),
        ("application", tuple(DEFAULT_SHORTCUTS[GLOBAL])),
        ("conflict", ()),
    ),
)  # fmt: skip
# Fixed keys of the frame: (keys, label, turns the frame).
_FRAME_KEYS = (
    ("arrows", "move", False),
    ("shift_arrows", "move_fast", False),
    ("resize", "resize", False),
    ("resize_fast", "resize_fast", False),
    ("turn", "turn", True),
    ("drag", "drag", False),
)
# Stitching, Image step: (fixed keys or None, key of the keys label, label).
_STITCHING_KEYS = (
    ("F", "", "fit"),
    ("1", "", "full_size"),
    ("", "wheel", "zoom"),
    ("", "drag", "pan"),
    ("rotate", "", "rotate"),
    ("", "turn", "straighten"),
    ("toggle_guides", "", "grid"),
    ("", "right_drag", "line"),
    ("Ctrl+S", "", "save"),
    ("Esc", "", "cancel"),
)
_WITH_SHIFT = ("rotate", "cycle_preview")  # Shift goes the other way round
_CAMERA_ACTIONS = (
    "trigger_capture", "toggle_live_view", "toggle_live_view_panel",
    "toggle_live_view_zoom", "toggle_center_cross", "cycle_live_view_gain",
)  # fmt: skip
_NOT_IN_SIMPLE = (
    "rotate", "recompute_frame", "master_preview", "cycle_preview", "pick_white_balance",
    "toggle_guides",
)  # fmt: skip


@dataclass(frozen=True)
class Row:
    keys: str
    label: str
    used: bool = True  # by the open campaign


def shortcut_columns(
    shortcuts: dict[str, dict[str, str]],
    *,
    mode: str = "",
    by_idno: bool | None = None,
    camera: bool = True,
    stitching: bool = False,
) -> list[list[tuple[str, list[Row]]]]:
    """Columns of (title, rows). `mode` and `by_idno` describe the open campaign;
    left empty when none is open, and nothing is then greyed on their account.
    `stitching` adds the keys of the Post-processing mode, when it is shown."""

    def used(action: str) -> bool:
        if not camera and action in _CAMERA_ACTIONS:
            return False
        if by_idno is False and action in ("focus_idno", "mark_chart"):
            return False
        if mode == MODE_BOOK:
            return action in CAPTURE_IN_BOOK
        if mode and mode != MODE_SIMPLE and action == "rename_current":
            return False
        return not (mode == MODE_SIMPLE and action in _NOT_IN_SIMPLE)

    def row(context: str, action: str) -> Row:
        key = shortcuts[context].get(action, "")
        if key and action in _WITH_SHIFT:
            key = f"{key}  Shift+{key}"
        return Row(
            display_key(key) if key else t("shortcuts_window.unassigned"),
            t(
                "shortcuts_window.focus_cote"
                if mode == MODE_BOOK and action == "focus_idno"
                else ACTION_LABEL_KEYS[context][action]
            ),
            used(action) if context == CAPTURE else camera or action != "book_swap_view",
        )

    listed = {action for column in _COLUMNS for _, actions in column for action in actions}
    columns = []
    for index, column in enumerate(_COLUMNS):
        groups = []
        for title, actions in column:
            context = GLOBAL if title == "application" else CAPTURE
            rows = [row(context, action) for action in actions]
            if title == "frame" and mode == MODE_BOOK:
                title = "book"  # no frame in a book: its own keys take the place
                rows = [row(BOOK, action) for action in DEFAULT_SHORTCUTS[BOOK]]
            elif title == "frame":
                rows = [
                    Row(
                        t(f"shortcuts_window.keys_{keys}"),
                        t(f"shortcuts_window.frame_{name}"),
                        mode not in (MODE_SIMPLE, MODE_BOOK)
                        and not (turns and mode == MODE_MASTER),
                    )
                    for keys, name, turns in _FRAME_KEYS
                ]
            elif title == "conflict":
                rows = [row(NAME_CONFLICT, action) for action in DEFAULT_SHORTCUTS[NAME_CONFLICT]]
                rows.append(Row(display_key("Tab"), t("shortcuts_window.next_field")))
            if index == 0 and title == "shot":
                rows += [row(CAPTURE, a) for a in DEFAULT_SHORTCUTS[CAPTURE] if a not in listed]
            groups.append((t(f"shortcuts_window.{title}"), rows))
        columns.append(groups)
    if not mode:  # no campaign open: every key of the application is listed
        rows = [row(BOOK, action) for action in DEFAULT_SHORTCUTS[BOOK]]
        columns.append([(t("shortcuts_window.book"), rows)])
    if stitching:
        columns[-1].append((t("shortcuts_window.stitching"), _stitching_rows(shortcuts)))
    return columns


def _stitching_rows(shortcuts: dict[str, dict[str, str]]) -> list[Row]:
    rows = []
    for keys, keys_label, name in _STITCHING_KEYS:
        if keys_label:
            shown = t(f"shortcuts_window.keys_{keys_label}")
        else:
            # "rotate" and "toggle_guides" follow the key chosen in Preferences.
            key = shortcuts[CAPTURE].get(keys, "") if keys in DEFAULT_SHORTCUTS[CAPTURE] else keys
            if key and keys in _WITH_SHIFT:
                key = f"{key}  Shift+{key}"
            shown = display_key(key) if key else t("shortcuts_window.unassigned")
        rows.append(Row(shown, t(f"shortcuts_window.stitching_{name}")))
    return rows


class ShortcutsWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(t("menu.help_shortcuts"))
        self.resize(_WIDTH, _HEIGHT)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.note = QLabel(t("shortcuts_window.greyed"))
        self.note.setStyleSheet(f"color: {_GREY};")
        layout = QVBoxLayout(self)
        layout.addWidget(make_pin_checkbox(self))
        layout.addWidget(self.scroll, 1)
        layout.addWidget(self.note)

    def show_columns(self, columns: list[list[tuple[str, list[Row]]]]) -> None:
        content = QWidget()
        sides = QHBoxLayout(content)
        sides.setSpacing(32)
        greyed = False
        for groups in columns:
            grid = QGridLayout()
            grid.setColumnMinimumWidth(0, _KEY_WIDTH)
            grid.setColumnStretch(1, 1)
            grid.setVerticalSpacing(4)
            line = 0
            for title, rows in groups:
                heading = QLabel(f"<b>{title}</b>")
                heading.setContentsMargins(0, 10 if line else 0, 0, 2)
                grid.addWidget(heading, line, 0, 1, 2)
                line += 1
                for row in rows:
                    for column, text in enumerate((row.keys, row.label)):
                        cell = QLabel(text)
                        cell.setTextFormat(Qt.TextFormat.PlainText)
                        if not row.used:
                            cell.setStyleSheet(f"color: {_GREY};")
                        elif column == 0:
                            cell.setStyleSheet("font-weight: bold;")
                        grid.addWidget(cell, line, column)
                    greyed = greyed or not row.used
                    line += 1
            grid.setRowStretch(line, 1)
            sides.addLayout(grid, 1)
        self.scroll.setWidget(content)  # the former content is deleted by Qt
        self.note.setVisible(greyed)
        if self.isVisible():
            self._fit_width()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._fit_width()

    def _fit_width(self) -> None:
        """Widens the window when the labels of the active language need it."""
        content = self.scroll.widget()
        if content is None:
            return
        for child in content.findChildren(QWidget):
            child.ensurePolished()  # bold keys are wider than the unstyled text
        margins = self.layout().contentsMargins()
        needed = content.minimumSizeHint().width() + margins.left() + margins.right()
        if needed > self.width():
            self.resize(needed, self.height())
