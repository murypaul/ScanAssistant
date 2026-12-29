"""Configurable keyboard shortcuts: the default map, validation, and matching.

A shortcut is stored as a plain `QKeySequence`-parseable string ("R",
"Ctrl+N", "F11"...). Contexts mirror the collision-priority stack already
used by `CaptureScreen.keyPressEvent` (text field > conflict > capture >
global): the same physical key can be assigned in two different contexts
without that counting as a duplicate, since only one context is ever
active at a time. The exception is a book campaign, whose screen reads its
own keys together with some of the capture ones (`CAPTURE_IN_BOOK`).

Scope: only the single named-key actions (letters, function keys, arrows
used as plain navigation, Enter/Escape/Space/Tab, and the digit options in
a name conflict) are remappable here. Crop move/resize/rotate (arrow keys
combined with Shift/Ctrl for magnitude) stay fixed and always active in
capture — those are spatial gestures, not a pick-a-letter shortcut, and
remapping them would add a lot of surface for very little real benefit.
"""

from __future__ import annotations

from PySide6.QtCore import QKeyCombination, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence

from scanassistant.journal.techlog import get_logger

CAPTURE = "capture"
BOOK = "book"
NAME_CONFLICT = "name_conflict"
GLOBAL = "global"

CONTEXTS = (CAPTURE, BOOK, NAME_CONFLICT, GLOBAL)

# Capture actions that also act on the screen of a book campaign: their keys and
# the book ones must differ. The others (frame, positive, list of names) do nothing there.
CAPTURE_IN_BOOK = (
    "trigger_capture",
    "finalize",
    "reject",
    "pause_resume",
    "stop_capture",
    "focus_idno",
    "toggle_live_view",
    "toggle_live_view_panel",
    "toggle_live_view_zoom",
    "toggle_center_cross",
    "cycle_live_view_gain",
)

DEFAULT_SHORTCUTS: dict[str, dict[str, str]] = {
    CAPTURE: {
        "finalize": "Return",
        "reject": "R",
        "rotate": "V",
        "recompute_frame": "C",
        "toggle_guides": "G",
        "master_preview": "T",
        "cycle_preview": "K",
        "go_to_name": "Ctrl+G",
        # Simple capture mode only (`gui.screens.capture_simple`) — full
        # mode keeps rename menu-only, no shortcut.
        "rename_current": "N",
        "trigger_capture": "Space",
        "pause_resume": "Tab",
        "toggle_live_view": "L",
        "toggle_live_view_panel": "H",
        "pick_white_balance": "W",
        "stop_capture": "Escape",
        # Idno campaigns only; without effect for a CSV campaign.
        "focus_idno": "F2",
        # No default key: empty means "unassigned" (the button on screen is the usual way).
        "mark_chart": "",
        # X: the cross, free in every context; a letter like the other live view keys (L, H).
        "toggle_center_cross": "X",
        # B: brighter. Display gain of the live view only; free in every context.
        "cycle_live_view_gain": "B",
        # Z: camera zoom 100 % of the live view; free in every context.
        "toggle_live_view_zoom": "Z",
    },
    # Book campaigns only; the shutter stays `trigger_capture`.
    BOOK: {
        "book_piece": "J",
        "book_same": "M",
        "book_keep_open": "O",
        "book_later": "P",
        "book_alert": "A",
        "book_double": "D",
        "book_resume": "Backspace",
        "book_previous_view": "Left",
        "book_next_view": "Right",
        # Exchanges the live view and the photo shown large.
        "book_swap_view": "I",
        # S: side (left or right pages), or side of a bound insert kept open.
        "book_side": "S",
    },
    NAME_CONFLICT: {
        "option_1": "1",
        "option_2": "2",
        "option_3": "3",
    },
    GLOBAL: {
        "new_campaign": "Ctrl+N",
        "open_campaign": "Ctrl+O",
        "quit": "Ctrl+Q",
        "search_csv": "Ctrl+F",
        "start_capture": "F5",
        "shortcuts_help": "F1",
        "fullscreen": "F11",
    },
}

# What each action does, as i18n keys: shared by Preferences and the F1 window.
ACTION_LABEL_KEYS: dict[str, dict[str, str]] = {
    "capture": {
        "finalize": "preferences.shortcut_finalize",
        "reject": "preferences.shortcut_reject",
        "rotate": "preferences.shortcut_rotate",
        "recompute_frame": "preferences.shortcut_recompute_frame",
        "toggle_guides": "preferences.shortcut_toggle_guides",
        "master_preview": "preferences.shortcut_master_preview",
        "cycle_preview": "preferences.shortcut_cycle_preview",
        "go_to_name": "preferences.shortcut_go_to_name",
        "rename_current": "preferences.shortcut_rename_current",
        "trigger_capture": "preferences.shortcut_trigger_capture",
        "pause_resume": "preferences.shortcut_pause_resume",
        "toggle_live_view": "preferences.shortcut_toggle_live_view",
        "toggle_live_view_panel": "preferences.shortcut_toggle_live_view_panel",
        "pick_white_balance": "preferences.shortcut_pick_white_balance",
        "stop_capture": "preferences.shortcut_stop_capture",
        "focus_idno": "preferences.shortcut_focus_idno",
        "mark_chart": "preferences.shortcut_mark_chart",
        "toggle_center_cross": "preferences.shortcut_toggle_center_cross",
        "cycle_live_view_gain": "preferences.shortcut_cycle_live_view_gain",
        "toggle_live_view_zoom": "preferences.shortcut_toggle_live_view_zoom",
    },
    "book": {action: f"preferences.shortcut_{action}" for action in DEFAULT_SHORTCUTS[BOOK]},
    "name_conflict": {
        "option_1": "preferences.shortcut_option_1",
        "option_2": "preferences.shortcut_option_2",
        "option_3": "preferences.shortcut_option_3",
    },
    "global": {
        "new_campaign": "preferences.shortcut_new_campaign",
        "open_campaign": "preferences.shortcut_open_campaign",
        "quit": "preferences.shortcut_quit",
        "search_csv": "preferences.shortcut_search_csv",
        "start_capture": "preferences.shortcut_start_capture",
        "shortcuts_help": "preferences.shortcut_shortcuts_help",
        "fullscreen": "preferences.shortcut_fullscreen",
    },
}

# Only named letters, digits, function keys, arrows, Enter/Escape/Space —
# never a position-dependent punctuation key (AZERTY/QWERTY independence).
_ALLOWED_BASE_KEYS = (
    {Qt.Key(k) for k in range(Qt.Key.Key_A, Qt.Key.Key_Z + 1)}
    | {Qt.Key(k) for k in range(Qt.Key.Key_0, Qt.Key.Key_9 + 1)}
    | {Qt.Key(k) for k in range(Qt.Key.Key_F1, Qt.Key.Key_F12 + 1)}
    | {
        Qt.Key.Key_Left,
        Qt.Key.Key_Right,
        Qt.Key.Key_Up,
        Qt.Key.Key_Down,
        Qt.Key.Key_Return,
        Qt.Key.Key_Enter,
        Qt.Key.Key_Escape,
        Qt.Key.Key_Space,
        Qt.Key.Key_Tab,
        Qt.Key.Key_Backspace,
    }
)

_FORBIDDEN = QKeySequence("Ctrl+S")

# Capture always reserves plain arrows plus +/-/= for the crop's move/
# resize (and Ctrl+arrows for its deskew rotation) — analog gestures, not
# remappable, see the module docstring: a remapped action bound to one of
# these would silently never fire, since those keys are consumed first.
_CAPTURE_RESERVED = {
    Qt.Key.Key_Left,
    Qt.Key.Key_Right,
    Qt.Key.Key_Up,
    Qt.Key.Key_Down,
    Qt.Key.Key_Plus,
    Qt.Key.Key_Equal,
    Qt.Key.Key_Minus,
}


def is_allowed_key(key_string: str, *, context: str | None = None) -> bool:
    """Rejects anything outside the allowed key class, and Ctrl+S specifically."""
    if not key_string:
        return False
    sequence = QKeySequence(key_string)
    if sequence.count() != 1 or sequence.isEmpty():
        return False
    if sequence == _FORBIDDEN:
        return False
    combination = sequence[0]
    key = Qt.Key(combination.key())
    if key not in _ALLOWED_BASE_KEYS:
        return False
    return not (context == CAPTURE and key in _CAPTURE_RESERVED)


# The main-keyboard Return and the numpad Enter are two distinct `Qt.Key`
# values that every physical keyboard layout still treats as "the same
# key" for this purpose — configuring one accepts both.
_RETURN_ENTER = {Qt.Key.Key_Return, Qt.Key.Key_Enter}


def matches(event: QKeyEvent, key_string: str) -> bool:
    """True if `event` is exactly the shortcut described by `key_string`."""
    if not key_string:
        return False
    configured = QKeySequence(key_string)
    if configured.isEmpty():
        return False
    combination = configured[0]
    configured_key = Qt.Key(combination.key())
    if configured_key in _RETURN_ENTER:
        return (
            Qt.Key(event.key()) in _RETURN_ENTER
            and event.modifiers() == combination.keyboardModifiers()
        )
    return QKeySequence(event.keyCombination()) == configured


def matches_shifted(event: QKeyEvent, key_string: str) -> bool:
    """True if `event` is `key_string` plus Shift — e.g. configured "V", event
    Shift+V. For the small set of actions with a "the other way round"
    variant (rotate, cycle preview): that variant isn't itself a separate
    remappable action, it's always whatever's configured plus Shift.
    """
    if not key_string:
        return False
    configured = QKeySequence(key_string)
    if configured.isEmpty():
        return False
    combination = configured[0]
    if combination.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier:
        return False  # the configured shortcut already includes Shift itself
    shifted = QKeySequence(
        QKeyCombination(
            combination.keyboardModifiers() | Qt.KeyboardModifier.ShiftModifier,
            Qt.Key(combination.key()),
        )
    )
    return QKeySequence(event.keyCombination()) == shifted


def default_shortcuts() -> dict[str, dict[str, str]]:
    return {context: dict(actions) for context, actions in DEFAULT_SHORTCUTS.items()}


def conflicting_action(
    actions: dict[str, str], key_string: str, *, exclude_action: str | None = None
) -> str | None:
    """The other action already bound to `key_string` in this context, if any.

    Only within the same context: the same physical key legitimately
    appears in two different contexts (only one is ever active at a time).
    """
    target = QKeySequence(key_string)
    for action, existing in actions.items():
        if action == exclude_action:
            continue
        if QKeySequence(existing) == target:
            return action
    return None


def conflict_in(
    shortcuts: dict[str, dict[str, str]], context: str, action: str, key_string: str
) -> tuple[str, str] | None:
    """`(context, action)` already using `key_string` among the keys read together
    with `action`, if any: its own context, and across capture and book mode."""
    if not key_string:
        return None
    other = conflicting_action(shortcuts[context], key_string, exclude_action=action)
    if other is not None:
        return context, other
    if context == BOOK:
        shared = {name: shortcuts[CAPTURE][name] for name in CAPTURE_IN_BOOK}
        other = conflicting_action(shared, key_string)
        return (CAPTURE, other) if other is not None else None
    if context == CAPTURE and action in CAPTURE_IN_BOOK:
        other = conflicting_action(shortcuts[BOOK], key_string)
        return (BOOK, other) if other is not None else None
    return None


def _yield_to_capture(merged: dict[str, dict[str, str]]) -> None:
    """A book key taken by a capture action of the book screen gives way to it.

    The capture key may be an operator's choice made before book mode existed: it is
    never changed. The book action goes back to its default, or stays unassigned
    when the default is taken too.
    """
    capture, book = merged[CAPTURE], merged[BOOK]
    taken = [QKeySequence(capture[name]) for name in CAPTURE_IN_BOOK if capture[name]]
    for action, key_string in book.items():
        if not key_string or QKeySequence(key_string) not in taken:
            continue
        default = DEFAULT_SHORTCUTS[BOOK][action]
        free = QKeySequence(default) not in taken and conflicting_action(book, default) is None
        book[action] = default if free else ""
        get_logger().warning(
            "Shortcut %r cannot use %r, already a capture key: now %r",
            action,
            key_string,
            book[action],
        )


def _drop_duplicate_overrides(context: str, actions: dict[str, str], explicit: set[str]) -> None:
    """Resolves key collisions inside one context.

    An *overridden* action (key different from its default) that collides with
    another one is reverted to its default: defence in depth against a
    hand-edited or imported `config.json`, the Preferences editor never lets a
    duplicate through (`conflicting_action`). Actions still at their default
    are claimed first, and defaults are pairwise collision-free, so a revert
    never has to touch one of them.

    Exception: a default that the configuration never mentioned (`explicit`
    does not hold it: an action added by a later version) steps aside, left
    unassigned, when an overridden action already uses its key. What the
    operator chose earlier wins over a default they never saw.
    """
    defaults = DEFAULT_SHORTCUTS[context]
    overridden = [action for action, key in actions.items() if key != defaults[action]]
    claimed = [
        QKeySequence(key)
        for action, key in actions.items()
        if action not in overridden and action in explicit
    ]
    unseen = [action for action in actions if action not in overridden and action not in explicit]
    for action in overridden:
        sequence = QKeySequence(actions[action])
        if any(sequence == other for other in claimed):
            actions[action] = defaults[action]
        else:
            for other_action in unseen:
                other_key = actions[other_action]
                if other_key and QKeySequence(other_key) == sequence:
                    actions[other_action] = ""
                    get_logger().warning(
                        "Shortcut %r left unassigned in context %r: its default key %r"
                        " is already used by %r",
                        other_action,
                        context,
                        other_key,
                        action,
                    )
        claimed.append(QKeySequence(actions[action]))
    claimed.extend(QKeySequence(actions[action]) for action in unseen)


def merge_with_defaults(configured: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Fills in any action missing from `configured` with its default.

    Keeps a `config.json` written by an older version usable after a new
    action is added, and tolerates a context/action typo in a hand-edited
    or imported file (falls back rather than crashing).
    """
    merged = default_shortcuts()
    explicit: dict[str, set[str]] = {context: set() for context in merged}
    for context, actions in configured.items():
        if context not in merged:
            continue
        for action, key_string in actions.items():
            if action in merged[context] and is_allowed_key(key_string, context=context):
                merged[context][action] = key_string
                explicit[context].add(action)
    for context, actions in merged.items():
        _drop_duplicate_overrides(context, actions, explicit[context])
    _yield_to_capture(merged)
    return merged
