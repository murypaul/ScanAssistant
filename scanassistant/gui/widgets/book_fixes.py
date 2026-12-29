"""Mode Livre : corriger des noms. Une bande dans l'écran, jamais une fenêtre.

Aucune touche n'ouvre ni ne valide une correction : tout passe par un bouton nommé.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget

from scanassistant.gui.widgets.book_views import KeyButton, Palette
from scanassistant.i18n import t


class _CoteEdit(QLineEdit):
    dismissed = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.dismissed.emit()
            return
        super().keyPressEvent(event)


class FixBar(QFrame):
    """Deux états : les corrections possibles sur la page choisie, ou la phrase qui dit
    ce qui va changer, avec ses deux boutons."""

    insert_requested = Signal(int)  # page
    close_requested = Signal(int)  # page
    cote_typed = Signal(str)
    confirmed = Signal()
    cancelled = Signal()

    def __init__(self, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._insert_page = self._close_page = 0
        self.setObjectName("bookFixes")
        self.setStyleSheet(
            f"QFrame#bookFixes {{ background: {palette.panel};"
            f" border-top: 1px solid {palette.border}; }}"
        )
        self.insert_button = KeyButton(palette)
        self.close_button = KeyButton(palette)
        self.insert_button.clicked.connect(lambda: self.insert_requested.emit(self._insert_page))
        self.close_button.clicked.connect(lambda: self.close_requested.emit(self._close_page))

        self.sentence = QLabel()
        self.sentence.setWordWrap(True)
        self.sentence.setStyleSheet(f"color: {palette.next}; font-weight: bold;")
        self.cote_edit = _CoteEdit()
        self.cote_edit.setMaximumWidth(260)
        self.cote_edit.setPlaceholderText(t("book.fix_cote_placeholder"))
        self.cote_edit.returnPressed.connect(lambda: self.cote_typed.emit(self.cote_edit.text()))
        self.cote_edit.textEdited.connect(self._cote_edited)
        self.cote_edit.dismissed.connect(self.cancelled)
        self.confirm_button = KeyButton(palette, t("book.fix_confirm"), primary=True)
        self.cancel_button = KeyButton(palette, t("book.fix_cancel"))
        self.confirm_button.clicked.connect(self.confirmed)
        self.cancel_button.clicked.connect(self.cancelled)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 6, 14, 6)
        layout.setSpacing(4)
        self._offers = QWidget()
        offers = QHBoxLayout(self._offers)
        offers.setContentsMargins(0, 0, 0, 0)
        offers.addWidget(self.insert_button)
        offers.addWidget(self.close_button)
        offers.addStretch(1)
        layout.addWidget(self._offers)
        self._question = QWidget()
        question = QHBoxLayout(self._question)
        question.setContentsMargins(0, 0, 0, 0)
        question.addWidget(self.cote_edit)
        question.addWidget(self.sentence, 1)
        question.addWidget(self.confirm_button)
        question.addWidget(self.cancel_button)
        layout.addWidget(self._question)
        self._question.hide()
        self.hide()

    @property
    def asking(self) -> bool:
        """Vrai tant qu'une correction attend d'être validée ou annulée."""
        return not self._question.isHidden()

    def set_offers(self, insert: int = 0, close: int = 0) -> None:
        """Pages visées (0 : non proposé). Sans effet pendant une question."""
        self._insert_page, self._close_page = insert, close
        self.insert_button.setVisible(bool(insert))
        self.close_button.setVisible(bool(close))
        if insert:
            self.insert_button.set_state(text=t("book.fix_insert", page=f"{insert:03d}"))
        if close:
            self.close_button.set_state(text=t("book.fix_close", page=f"{close:03d}"))
        if not self.asking:
            self.setVisible(bool(insert or close))

    def ask(self, sentence: str, *, cote: bool = False) -> None:
        """La phrase à valider ; `cote` : avec le champ de la bonne cote."""
        self.sentence.setText(sentence)
        self.cote_edit.setVisible(cote)
        self.confirm_button.setVisible(not cote)
        self._offers.hide()
        self._question.show()
        self.show()
        if cote:
            self.cote_edit.clear()
            self.cote_edit.setFocus()

    def answer(self, sentence: str, *, confirm: bool) -> None:
        """La suite d'une cote tapée : ce qui changera, ou pourquoi c'est refusé."""
        self.sentence.setText(sentence)
        self.confirm_button.setVisible(confirm)

    def dismiss(self) -> None:
        self._question.hide()
        self._offers.show()
        self.cote_edit.clear()
        self.setVisible(bool(self._insert_page or self._close_page))

    def _cote_edited(self, _text: str) -> None:
        # La phrase affichée ne vaut plus pour le texte tapé.
        self.answer(t("book.fix_cote_hint"), confirm=False)
