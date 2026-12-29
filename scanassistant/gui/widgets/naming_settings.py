"""Naming settings of an idno campaign: formula, replacements, counter, pattern, chart.

Shared by the new-campaign wizard and the Project screen. The widget edits a copy of a
`NamingConfig`; the caller decides when to keep it (`naming()`), after `problem()` is `None`.
Replacement rules that need more than a plain "old to new" (regular expression, scope,
field list) are kept as they are from the loaded settings and only counted on screen.

A book campaign numbers pages itself (`set_book`): formula, counter and chart give way
to the number of digits, and the preview shows the names of a page and of its insert.
"""

from __future__ import annotations

import copy
from contextlib import ExitStack
from typing import Any

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from scanassistant.core.book_names import build_name
from scanassistant.core.naming import (
    NameRules,
    NameValidationError,
    NamingError,
    chart_name,
    check_name,
    first_free_name,
)
from scanassistant.core.naming.series import name_base
from scanassistant.gui.errors import format_business_error
from scanassistant.i18n import localized, t
from scanassistant.project.campaign import BOOK_DIGITS, Campaign, NamingConfig
from scanassistant.project.errors import InvalidCampaignError
from scanassistant.project.inventory import MAX_NAME_LENGTH

EXAMPLE_IDNO = "2024.5.4"
EXAMPLE_COTE = "5 MI 12"
_PLAIN_KEYS = {"old", "new"}
_COUNTER_MAX = 999999
_EXAMPLE_PAGE = 45


def is_plain_transform(item: dict[str, Any]) -> bool:
    """True for a replacement the table can show: no regex, field scope, no field list."""
    return (
        not item.get("regex", False)
        and item.get("scope", "field") == "field"
        and not item.get("fields")
        and set(item) <= _PLAIN_KEYS | {"regex", "scope", "fields"}
    )


def naming_problem(naming: NamingConfig) -> str | None:
    """Why these idno settings are refused (readable text), or `None`."""
    candidate = copy.deepcopy(naming)
    candidate.source = "idno"
    try:
        Campaign(name="check", naming=candidate).validate()
    except InvalidCampaignError as exc:
        return format_business_error(exc)
    return None


def preview_names(
    naming: NamingConfig, idno: str, *, max_name_length: int = MAX_NAME_LENGTH
) -> tuple[str | None, str | None, str | None]:
    """First name of the series and chart name for `idno`, or the reason they cannot be built.

    Returns `(name, chart, problem)`: `problem` is set when the series name fails
    (the chart name is then still tried), `chart` is `None` when it fails.
    """
    rules = NameRules(max_name_length=max_name_length)
    problem: str | None = None
    name: str | None = None
    chart: str | None = None
    try:
        transforms = naming.build_transforms()
        name = first_free_name(naming.build_template(), transforms, rules, idno, ())
        chart = chart_name(naming.build_chart_template(), transforms, rules, idno, ())
    except NameValidationError as exc:
        problem = "; ".join(localized(p.message) for p in exc.problems)
    except (NamingError, InvalidCampaignError) as exc:
        problem = (
            format_business_error(exc)
            if isinstance(exc, InvalidCampaignError)
            else localized(getattr(exc, "reason", None) or exc)
        )
    return name, chart, problem


def preview_book_names(
    naming: NamingConfig, idno: str, digits: int, *, max_name_length: int = MAX_NAME_LENGTH
) -> tuple[str | None, str | None, str | None]:
    """Page 45 and its first insert for the call number `idno`, or why no name can be built.

    Returns `(page, insert, problem)`. The longest name of the register is checked.
    """
    book = copy.copy(naming)
    book.cote_names = True  # les noms montrés sont ceux des fichiers
    try:
        base = name_base(idno, book.build_transforms())
        top = 10**digits - 1
        longest = build_name(base, top, 99, top, digits)
        problems = check_name(longest, NameRules(max_name_length=max_name_length))
        if problems:
            return None, None, "; ".join(localized(p.message) for p in problems)
    except (NamingError, InvalidCampaignError) as exc:
        problem = (
            format_business_error(exc)
            if isinstance(exc, InvalidCampaignError)
            else localized(getattr(exc, "reason", None) or exc)
        )
        return None, None, problem
    page = build_name(base, _EXAMPLE_PAGE, digits=digits)
    return page, build_name(base, _EXAMPLE_PAGE, 1, digits=digits), None


class NamingSettingsWidget(QWidget):
    """Form for `NamingConfig` (idno keys), with a live preview on an example idno."""

    changed = Signal()  # any edit, immediately (preview, validity)
    committed = Signal()  # a field was left or a row added or removed (apply now)

    def __init__(
        self, parent: QWidget | None = None, *, max_name_length: int = MAX_NAME_LENGTH
    ) -> None:
        super().__init__(parent)
        self._max_name_length = max_name_length
        self._base = NamingConfig(source="idno")
        self._advanced: list[dict[str, Any]] = []
        self._book = False
        self._locked = False
        self._names_fixed = False

        self.template_edit = QLineEdit()
        self.template_edit.setToolTip(t("naming.template_tooltip"))
        self.counter_start_spin = QSpinBox()
        self.counter_start_spin.setRange(1, _COUNTER_MAX)

        self.transforms_table = QTableWidget(0, 2)
        self.transforms_table.setHorizontalHeaderLabels(
            [t("naming.transform_old"), t("naming.transform_new")]
        )
        self.transforms_table.horizontalHeader().setStretchLastSection(True)
        self.transforms_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.transforms_table.verticalHeader().setVisible(False)
        self.transforms_table.setMinimumHeight(130)
        self.transforms_table.setMaximumHeight(160)
        self.add_transform_button = QPushButton(t("naming.transform_add"))
        self.remove_transform_button = QPushButton(t("naming.transform_remove"))
        self.advanced_label = QLabel()
        self.advanced_label.setProperty("role", "secondary")
        self.advanced_label.setWordWrap(True)
        buttons = QHBoxLayout()
        buttons.addWidget(self.add_transform_button)
        buttons.addWidget(self.remove_transform_button)
        buttons.addStretch(1)
        transforms_box = QVBoxLayout()
        transforms_box.setContentsMargins(0, 0, 0, 0)
        transforms_box.addWidget(self.transforms_table)
        transforms_box.addLayout(buttons)
        transforms_box.addWidget(self.advanced_label)
        transforms_widget = QWidget()
        transforms_widget.setLayout(transforms_box)

        self.idno_pattern_edit = QLineEdit()
        self.idno_pattern_edit.setToolTip(t("naming.idno_pattern_tooltip"))
        self.chart_template_edit = QLineEdit()
        self.chart_template_edit.setToolTip(t("naming.chart_template_tooltip"))
        self.digits_combo = QComboBox()
        for digits in BOOK_DIGITS:
            self.digits_combo.addItem(str(digits), digits)
        self.example_edit = QLineEdit(EXAMPLE_IDNO)
        self.preview_label = QLabel()
        self.preview_label.setWordWrap(True)
        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setProperty("role", "critical")

        form = QFormLayout()
        self._form = form
        form.addRow(t("naming.book_digits"), self.digits_combo)
        form.addRow(t("naming.template"), self.template_edit)
        form.addRow(t("naming.counter_start"), self.counter_start_spin)
        form.addRow(t("naming.transforms"), transforms_widget)
        form.addRow(t("naming.idno_pattern"), self.idno_pattern_edit)
        form.addRow(t("naming.chart_template"), self.chart_template_edit)
        form.addRow(t("naming.example_idno"), self.example_edit)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(form)
        layout.addWidget(self.preview_label)
        layout.addWidget(self.error_label)
        form.setRowVisible(self.digits_combo, False)

        for edit in (self.template_edit, self.idno_pattern_edit, self.chart_template_edit):
            edit.textChanged.connect(self._on_edited)
            edit.editingFinished.connect(self.committed.emit)
        self.example_edit.textChanged.connect(self._refresh_preview)
        self.digits_combo.currentIndexChanged.connect(self._on_digits_changed)
        self.counter_start_spin.valueChanged.connect(self._on_edited)
        self.counter_start_spin.editingFinished.connect(self.committed.emit)
        self.transforms_table.itemChanged.connect(self._on_transform_edited)
        self.add_transform_button.clicked.connect(self._add_transform_row)
        self.remove_transform_button.clicked.connect(self._remove_transform_rows)

    # --- book campaign ----------------------------------------------------------

    def set_book(self, book: bool) -> None:
        """Shows the settings of a book campaign (page numbers) instead of a series."""
        if book == self._book:
            return
        self._book = book
        self._form.setRowVisible(self.digits_combo, book)
        for widget in (self.template_edit, self.counter_start_spin, self.chart_template_edit):
            self._form.setRowVisible(widget, not book)
        for widget, label, tooltip in (
            (self.idno_pattern_edit, "idno_pattern", "idno_pattern_tooltip"),
            (self.example_edit, "example_idno", ""),
        ):
            prefix = "naming.book_" if book else "naming."
            self._form.labelForField(widget).setText(t(prefix + label))
            if tooltip:
                widget.setToolTip(t(prefix + tooltip))
        examples = (EXAMPLE_IDNO, EXAMPLE_COTE)
        if self.example_edit.text() in examples:
            self.example_edit.setText(examples[book])
        self._refresh_preview()

    def digits(self) -> int:
        return int(self.digits_combo.currentData())

    def set_digits(self, digits: int) -> None:
        """Shows the number of digits of a page number; emits nothing."""
        with QSignalBlocker(self.digits_combo):
            self.digits_combo.setCurrentIndex(max(0, self.digits_combo.findData(digits)))
        self._refresh_preview()

    def set_names_fixed(self, fixed: bool) -> None:
        """Photos exist under these names: digits and replacements stay as they are."""
        self._names_fixed = fixed
        self.set_locked(self._locked)

    # --- load / read ------------------------------------------------------------

    def load(self, naming: NamingConfig) -> None:
        """Shows `naming` (a copy is kept); emits nothing."""
        self._base = copy.deepcopy(naming)
        self._advanced = [dict(i) for i in naming.transforms if not is_plain_transform(i)]
        widgets = (
            self.template_edit,
            self.counter_start_spin,
            self.idno_pattern_edit,
            self.chart_template_edit,
            self.transforms_table,
        )
        with ExitStack() as stack:
            for widget in widgets:
                stack.enter_context(QSignalBlocker(widget))
            self.template_edit.setText(naming.template)
            self.counter_start_spin.setValue(
                max(1, min(_COUNTER_MAX, naming.counter_start))
                if isinstance(naming.counter_start, int)
                else 1
            )
            self.idno_pattern_edit.setText(naming.idno_pattern)
            self.chart_template_edit.setText(naming.chart_template)
            self.transforms_table.setRowCount(0)
            for item in naming.transforms:
                if is_plain_transform(item):
                    self._append_row(str(item.get("old", "")), str(item.get("new", "")))
        self._refresh_advanced_label()
        self._refresh_preview()

    def naming(self) -> NamingConfig:
        """The edited settings (source `idno`), on top of the loaded copy."""
        result = copy.deepcopy(self._base)
        result.source = "idno"
        result.template = self.template_edit.text().strip()
        result.counter_start = self.counter_start_spin.value()
        result.idno_pattern = self.idno_pattern_edit.text()
        result.chart_template = self.chart_template_edit.text().strip()
        result.transforms = self._plain_transforms() + [dict(i) for i in self._advanced]
        return result

    def problem(self) -> str | None:
        """Why the current values are refused, or `None`."""
        return naming_problem(self.naming())

    def set_locked(self, locked: bool) -> None:
        self._locked = locked
        for widget in (
            self.template_edit,
            self.counter_start_spin,
            self.idno_pattern_edit,
            self.chart_template_edit,
        ):
            widget.setEnabled(not locked)
        for widget in (
            self.digits_combo,
            self.transforms_table,
            self.add_transform_button,
            self.remove_transform_button,
        ):
            widget.setEnabled(not (locked or self._names_fixed))

    # --- transforms table ---------------------------------------------------------

    def _plain_transforms(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for row in range(self.transforms_table.rowCount()):
            old_item = self.transforms_table.item(row, 0)
            new_item = self.transforms_table.item(row, 1)
            old = old_item.text() if old_item else ""
            if old:
                items.append({"old": old, "new": new_item.text() if new_item else ""})
        return items

    def _append_row(self, old: str, new: str) -> None:
        row = self.transforms_table.rowCount()
        self.transforms_table.insertRow(row)
        self.transforms_table.setItem(row, 0, QTableWidgetItem(old))
        self.transforms_table.setItem(row, 1, QTableWidgetItem(new))

    def _add_transform_row(self) -> None:
        with QSignalBlocker(self.transforms_table):
            self._append_row("", "")
        row = self.transforms_table.rowCount() - 1
        self.transforms_table.setCurrentCell(row, 0)
        self.transforms_table.editItem(self.transforms_table.item(row, 0))

    def _remove_transform_rows(self) -> None:
        rows = sorted({i.row() for i in self.transforms_table.selectedIndexes()}, reverse=True)
        if not rows and self.transforms_table.currentRow() >= 0:
            rows = [self.transforms_table.currentRow()]
        for row in rows:
            self.transforms_table.removeRow(row)
        if rows:
            self._on_edited()
            self.committed.emit()

    def _on_transform_edited(self, _item: QTableWidgetItem) -> None:
        self._on_edited()
        self.committed.emit()

    def _refresh_advanced_label(self) -> None:
        count = len(self._advanced)
        self.advanced_label.setText(t("naming.advanced_kept", count=count) if count else "")
        self.advanced_label.setVisible(bool(count))

    # --- preview ----------------------------------------------------------------

    def _on_digits_changed(self, _index: int) -> None:
        self._on_edited()
        self.committed.emit()

    def _on_edited(self, *_args: object) -> None:
        self._refresh_preview()
        self.changed.emit()

    def _refresh_preview(self, *_args: object) -> None:
        naming = self.naming()
        problem = naming_problem(naming)
        self.error_label.setText(problem or "")
        self.error_label.setVisible(problem is not None)
        idno = self.example_edit.text().strip()
        if problem is not None or not idno:
            self.preview_label.setText("")
            return
        if self._book:
            page, insert, failure = preview_book_names(
                naming, idno, self.digits(), max_name_length=self._max_name_length
            )
            self.preview_label.setText(
                t("naming.preview_problem", problem=failure)
                if failure is not None
                else t("naming.book_preview", page=page, insert=insert)
            )
            return
        name, chart, failure = preview_names(naming, idno, max_name_length=self._max_name_length)
        if failure is not None:
            self.preview_label.setText(t("naming.preview_problem", problem=failure))
        else:
            self.preview_label.setText(t("naming.preview", name=name, chart=chart))
