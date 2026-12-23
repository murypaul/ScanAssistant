"""Menu whose key column is drawn lighter than the entry names.

Qt draws what follows a tab in an entry's text in the shortcut column, without
binding any key: that is how the entries whose key is handled by a screen show
it. The entries with a real shortcut get the same column from Qt itself, so both
kinds are dimmed the same way here.
"""

from __future__ import annotations

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QKeySequence, QPainter, QPaintEvent, QPalette
from PySide6.QtWidgets import QApplication, QMenu, QStyle, QStyleOptionMenuItem

from scanassistant.i18n import display_key

_HINT_RIGHT_PADDING_PX = 14


def key_hint(key: str) -> str:
    """The key as the shortcut column writes it (`""` when unassigned)."""
    if not key:
        return ""
    # The portable spelling: Qt's own French wording calls Return "Retour".
    return display_key(QKeySequence(key).toString(QKeySequence.SequenceFormat.PortableText))


def text_with_hint(label: str, key: str) -> str:
    """Entry text showing `key` without binding it."""
    hint = key_hint(key)
    return f"{label}\t{hint}" if hint else label


class HintMenu(QMenu):
    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        palette = QApplication.palette()
        # The theme's secondary text colour and menu surface, brightness included.
        muted = palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text)
        surface = palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.Base)
        painter = QPainter(self)
        for action in self.actions():
            if not action.isVisible() or action.isSeparator():
                continue
            option = QStyleOptionMenuItem()
            self.initStyleOption(option, action)
            label, _, hint = option.text.partition("\t")
            rect: QRect = self.actionGeometry(action)
            if not hint or not event.region().intersects(rect):
                continue
            # The entry again without its key, then the key in the muted colour.
            option.rect = rect
            option.text = label
            painter.fillRect(rect, surface)
            self.style().drawControl(QStyle.ControlElement.CE_MenuItem, option, painter, self)
            # An unavailable entry is greyed as a whole, its key included.
            painter.setPen(muted if action.isEnabled() else muted.darker(150))
            painter.setFont(option.font)
            painter.drawText(
                rect.adjusted(0, 0, -_HINT_RIGHT_PADDING_PX, 0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                hint,
            )
