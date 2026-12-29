"""Project screen, preparation mode.

Tabs: Summary, Folders, Capture, Framing, Exports, Metadata, CSV, Export
queue, Log. Every setting change applies immediately (no global Save
button): each field self-validates on focus loss/toggle, writes
`campaign.json` (atomically), and logs `PROJECT/setting_changed {key,
before, after}`.
"""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from scanassistant.core.bulk_export import export_derivatives
from scanassistant.core.campaign_reset import reset_campaign
from scanassistant.core.fs import RealFileSystem
from scanassistant.gui.errors import format_business_error
from scanassistant.gui.screens.project_book import format_book_summary
from scanassistant.gui.widgets.csv_table import CsvTableWidget, ordered_columns
from scanassistant.gui.widgets.decimal_input import DecimalSpinBox
from scanassistant.gui.widgets.export_queue_panel import ExportQueuePanel
from scanassistant.gui.widgets.log_table import LogTableWidget
from scanassistant.gui.widgets.naming_settings import NamingSettingsWidget
from scanassistant.i18n import localized, t
from scanassistant.imaging import framing
from scanassistant.journal.journal import Journal
from scanassistant.journal.techlog import get_logger
from scanassistant.project.book_summary import page_order, read_book_summary
from scanassistant.project.campaign import (
    MODE_BOOK,
    MODE_MASTER,
    Campaign,
    NamingConfig,
    Restored,
    adopt_name_column,
    reload_inventory,
    save_campaign,
)
from scanassistant.project.errors import InvalidCampaignError, InvalidCsvError
from scanassistant.project.inventory import (
    STATUS_COLUMN,
    Inventory,
    export_inventory,
    has_been_modified_externally,
    load_inventory,
)
from scanassistant.project.layout import CampaignPaths
from scanassistant.project.state import ProjectState


def _naming_summary(naming: NamingConfig) -> dict[str, Any]:
    """The idno naming keys, for the journal."""
    return {
        "template": naming.template,
        "counter_start": naming.counter_start,
        "transforms": naming.transforms,
        "idno_pattern": naming.idno_pattern,
        "chart_template": naming.chart_template,
    }


_PROBLEMS_SHOWN = 3  # rows named in a refused reload, the rest counted


def restored_notices(restored: Restored) -> list[str]:
    """What putting the unwritten progress back on `inventory.csv` could not do."""
    notices = []
    if restored.missing:
        notices.append(t("project.unwritten_missing", names=", ".join(restored.missing)))
    if restored.unconfirmed:
        notices.append(t("project.unwritten_no_image", names=", ".join(restored.unconfirmed)))
    if restored.not_saved:
        notices.append(t("project.unwritten_not_saved"))
    return notices


def _scrollable(page: QWidget) -> QScrollArea:
    """`page` in a frameless scroll area: a tab taller than the screen scrolls, and
    the tabs and the buttons under them stay in sight."""
    area = QScrollArea()
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setWidgetResizable(True)
    area.setWidget(page)
    area.viewport().setAutoFillBackground(False)
    page.setAutoFillBackground(False)  # `setWidget` turns it on
    return area


class ProjectScreen(QWidget):
    cursor_change_requested = Signal(str)  # « Set cursor here »
    redo_requested = Signal(str)  # « Redo this image » on a `done` row
    start_capture_requested = Signal()  # button at the bottom of the screen —
    # `MainWindow` already validates entry conditions (`_on_start_capture`)
    # the same way as the menu action/shortcut; this is just a faster,
    # more discoverable way to trigger the exact same thing.

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.campaign: Campaign | None = None
        self.state: ProjectState | None = None
        self.inventory: Inventory | None = None
        self.paths: CampaignPaths | None = None
        self.journal: Journal | None = None
        self._naming_locked = False  # capture or pause running: naming settings are read-only

        self.start_capture_button = QPushButton(t("menu.capture_start"))
        self.start_capture_button.setProperty("role", "primary-action")
        self.start_capture_button.clicked.connect(self.start_capture_requested.emit)

        self.notice_label = QLabel()
        self.notice_label.setProperty("role", "warning")
        self.notice_label.setWordWrap(True)
        self.notice_label.setTextFormat(Qt.TextFormat.PlainText)  # quotes file contents
        self.notice_label.setVisible(False)

        # What the last action on this screen could not do, until it is done again.
        self.action_notice_label = QLabel()
        self.action_notice_label.setProperty("role", "warning")
        self.action_notice_label.setWordWrap(True)
        self.action_notice_label.setTextFormat(Qt.TextFormat.PlainText)
        self.action_notice_label.setVisible(False)
        self._notice_source = ""

        self._tabs = QTabWidget()
        layout = QVBoxLayout(self)
        layout.addWidget(self.notice_label)
        layout.addWidget(self.action_notice_label)
        layout.addWidget(self._tabs)
        layout.addWidget(self.start_capture_button)

        self._tabs.addTab(_scrollable(self._build_summary_tab()), t("project.tab_summary"))
        self._tabs.addTab(_scrollable(self._build_folders_tab()), t("project.tab_folders"))
        self._tabs.addTab(_scrollable(self._build_capture_tab()), t("project.tab_capture"))
        framing_tab = _scrollable(self._build_framing_tab())
        exports_tab = _scrollable(self._build_exports_tab())
        self._tabs.addTab(framing_tab, t("project.tab_framing"))
        self._tabs.addTab(exports_tab, t("project.tab_exports"))
        self._tabs.addTab(_scrollable(self._build_metadata_tab()), t("project.tab_metadata"))
        self._csv_tab_widget = _scrollable(self._build_csv_tab())
        self._tabs.addTab(self._csv_tab_widget, t("project.tab_csv"))
        queue_tab = _scrollable(self._build_export_queue_tab())
        self._tabs.addTab(queue_tab, t("project.tab_export_queue"))
        self._log_tab_widget = _scrollable(self._build_log_tab())
        self._tabs.addTab(self._log_tab_widget, t("project.tab_log"))
        # The wheel scrolls the page and never changes a value passed over.
        for field in [*self.findChildren(QAbstractSpinBox), *self.findChildren(QComboBox)]:
            field.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            field.installEventFilter(self)
        # Without object for a book campaign, which keeps the RAW only.
        self._derivative_tabs = (framing_tab, exports_tab, queue_tab)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel and isinstance(watched, QAbstractSpinBox | QComboBox):
            event.ignore()  # handed on to the scroll area
            return True
        return super().eventFilter(watched, event)

    # --- chargement ---------------------------------------------------------

    def load(
        self,
        *,
        campaign: Campaign,
        state: ProjectState,
        inventory: Inventory,
        paths: CampaignPaths,
        journal: Journal,
        notice: str = "",
    ) -> None:
        self.campaign = campaign
        self.state = state
        self.inventory = inventory
        self.paths = paths
        self.journal = journal
        self.notice_label.setText(notice)
        self.notice_label.setVisible(bool(notice))
        self._show_action_notice("")
        self._refresh_all()

    def refresh(self) -> None:
        """Resynchronise l'affichage (ex. retour du mode capture, M4)."""
        self._refresh_all()

    def _refresh_all(self) -> None:
        self._refresh_mode()
        self._refresh_summary()
        self._refresh_folders()
        self._refresh_capture()
        self._refresh_framing()
        self._refresh_exports()
        self._refresh_metadata()
        self._refresh_csv()
        self._refresh_naming()
        self._refresh_log()

    def _refresh_mode(self) -> None:
        """Masks what a book campaign has no use for (frame, derivatives, negative)."""
        book = self.campaign is not None and self.campaign.mode == MODE_BOOK
        for tab in self._derivative_tabs:
            self._tabs.setTabVisible(self._tabs.indexOf(tab), not book)
        self._export_group.setVisible(not book)
        self._identity_form.setRowVisible(self.negative_format_edit, not book)

    # --- immediate persistence ------------------------------------------------

    def _commit(self, key: str, before: object, after: object) -> None:
        assert self.campaign is not None
        assert self.paths is not None
        assert self.journal is not None
        try:
            save_campaign(self.campaign, self.paths.campaign_json)
        except InvalidCampaignError as exc:
            QMessageBox.warning(
                self, t("project.invalid_setting_title"), format_business_error(exc)
            )
            return
        self.journal.log(
            "PROJECT", "setting_changed", details={"key": key, "before": before, "after": after}
        )

    # --- Summary (+ identity, "Campaign settings…") -----------------------

    def _build_summary_tab(self) -> QWidget:
        self._summary_name_label = QLabel()
        self._summary_counts_label = QLabel()
        # Book campaigns: what is missing, call number by call number.
        self._book_summary_label = QLabel()
        self._book_summary_label.setWordWrap(True)
        self._book_summary_label.setTextFormat(Qt.TextFormat.PlainText)  # quotes alert texts
        self._book_summary_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._summary_paths_label = QLabel()
        self._summary_paths_label.setWordWrap(True)
        self._summary_paths_label.setProperty("role", "secondary")

        self.description_edit = QLineEdit()
        self.description_edit.editingFinished.connect(
            lambda: self._commit_identity_field("description", self.description_edit.text().strip())
        )
        self.operator_edit = QLineEdit()
        self.operator_edit.editingFinished.connect(
            lambda: self._commit_identity_field("operator", self.operator_edit.text().strip())
        )
        self.institution_edit = QLineEdit()
        self.institution_edit.editingFinished.connect(
            lambda: self._commit_identity_field("institution", self.institution_edit.text().strip())
        )
        self.negative_format_edit = QLineEdit()
        self.negative_format_edit.editingFinished.connect(
            lambda: self._commit_identity_field(
                "negative_format", self.negative_format_edit.text().strip()
            )
        )
        identity_form = self._identity_form = QFormLayout()
        identity_form.addRow(t("wizard.step1.description"), self.description_edit)
        identity_form.addRow(t("wizard.step1.operator"), self.operator_edit)
        identity_form.addRow(t("wizard.step1.institution"), self.institution_edit)
        identity_form.addRow(t("wizard.step1.negative_format"), self.negative_format_edit)

        # Small and at the top: far from the button that starts capture.
        self.reset_button = QPushButton(t("project.reset_campaign_button"))
        self.reset_button.setFlat(True)
        self.reset_button.setProperty("role", "secondary")
        self.reset_button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.reset_button.clicked.connect(self._reset_campaign)

        title_row = QHBoxLayout()
        title_row.addWidget(self._summary_name_label, 1)
        title_row.addWidget(self.reset_button)

        layout = QVBoxLayout()
        layout.addLayout(title_row)
        layout.addWidget(self._summary_counts_label)
        layout.addWidget(self._book_summary_label)
        layout.addWidget(self._summary_paths_label)
        layout.addSpacing(16)
        layout.addLayout(identity_form)
        layout.addStretch(1)
        widget = QWidget()
        widget.setLayout(layout)
        return widget

    def _refresh_summary(self) -> None:
        if self.campaign is None or self.inventory is None or self.paths is None:
            return
        self._summary_name_label.setText(self.campaign.name)
        self._summary_name_label.setStyleSheet("font-size: 16pt; font-weight: bold;")
        book = self.campaign.mode == MODE_BOOK
        self._summary_counts_label.setVisible(not book)
        self._book_summary_label.setVisible(book)
        if book:
            self._book_summary_label.setText(self._book_summary_text())
        else:
            total = len(self.inventory.rows)
            done = sum(1 for row in self.inventory.rows if row[STATUS_COLUMN] == "done")
            self._summary_counts_label.setText(
                t("project.summary_counts", done=done, total=total, remaining=total - done)
            )
        self._summary_paths_label.setText(t("project.summary_root", root=str(self.paths.root)))

        widgets = (
            self.description_edit,
            self.operator_edit,
            self.institution_edit,
            self.negative_format_edit,
        )
        with ExitStack() as stack:
            for w in widgets:
                stack.enter_context(QSignalBlocker(w))
            self.description_edit.setText(self.campaign.description)
            self.operator_edit.setText(self.campaign.operator)
            self.institution_edit.setText(self.campaign.institution)
            self.negative_format_edit.setText(self.campaign.negative_format)

    def _book_summary_text(self) -> str:
        campaign = self.campaign
        assert campaign is not None and self.inventory is not None and self.paths is not None
        try:
            return format_book_summary(
                read_book_summary(
                    self.paths.root,
                    self.paths.raw_dir,
                    self.inventory.rows,
                    self.inventory.name_column,
                    extensions=campaign.capture.extensions,
                    digits=campaign.book.digits,
                    transforms=campaign.naming.build_transforms(),
                ),
                campaign.book.digits,
            )
        except Exception:  # raised in a Qt slot, it would be lost and the screen half filled
            get_logger().exception("book summary not shown")
            return t("project.book_unreadable")

    def show_settings_tab(self) -> None:
        """Project ▸ Campaign settings…"""
        self._tabs.setCurrentIndex(0)
        self.description_edit.setFocus()

    def _reset_campaign(self) -> None:
        """Wipes all progress on the campaign back to a just-created state.

        Never deletes a captured negative: RAW/REJECTED are archived into a
        timestamped BACKUP/ subfolder, never removed outright — only the
        fully regenerable TIFF/JPEG_MASTER/JPEG_POSITIVE exports are.
        Campaign settings are untouched. Preparation mode only: there is no
        running capture session to coordinate with here.
        """
        if self.campaign is None or self.paths is None or self.journal is None:
            return
        if self.inventory is None or self.state is None:
            return
        book = self.campaign is not None and self.campaign.mode == MODE_BOOK
        answer = QMessageBox.question(
            self,
            t("project.reset_campaign_title"),
            t("project.reset_campaign_confirm_book" if book else "project.reset_campaign_confirm"),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self._inventory_changed_outside():
            # The reset rewrites the file from the list in memory.
            self._log("PROJECT", "reset_refused", level="warn", result="error")
            self._show_action_notice(t("project.reset_refused_csv_changed"), "reset")
            return
        self._show_action_notice("")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            reset_campaign(self.paths, self.inventory, self.state, self.journal, RealFileSystem())
        finally:
            QApplication.restoreOverrideCursor()
        self._refresh_all()

    def _commit_identity_field(self, attr: str, after: str) -> None:
        if self.campaign is None:
            return
        before = getattr(self.campaign, attr)
        if after == before:
            return
        setattr(self.campaign, attr, after)
        self._commit(attr, before, after)

    # --- Folders --------------------------------------------------------

    def _build_folders_tab(self) -> QWidget:
        self.watched_folder_edit = QLineEdit()
        self.watched_folder_edit.editingFinished.connect(self._on_watched_folder_changed)
        browse = QPushButton(t("wizard.browse"))
        browse.clicked.connect(self._browse_watched_folder)
        open_watched_button = QPushButton(t("project.open_watched_folder"))
        open_watched_button.clicked.connect(self._open_watched_folder)
        watched_row = QHBoxLayout()
        watched_row.addWidget(self.watched_folder_edit, 1)
        watched_row.addWidget(browse)
        watched_row.addWidget(open_watched_button)

        open_folder_button = QPushButton(t("project.open_campaign_folder"))
        open_folder_button.clicked.connect(self._open_campaign_folder)

        form = QFormLayout()
        form.addRow(t("wizard.step2.watched_folder"), watched_row)

        self.export_destination_edit = QLineEdit()
        export_browse = QPushButton(t("wizard.browse"))
        export_browse.clicked.connect(self._browse_export_destination)
        export_destination_row = QHBoxLayout()
        export_destination_row.addWidget(self.export_destination_edit, 1)
        export_destination_row.addWidget(export_browse)

        self.export_layout_combo = QComboBox()
        self.export_layout_combo.addItem(t("project.export_layout_flat"), "flat")
        self.export_layout_combo.addItem(t("project.export_layout_by_type"), "by_type")

        export_button = QPushButton(t("project.export_button"))
        export_button.clicked.connect(self._export_derivatives_now)

        export_form = QFormLayout()
        export_form.addRow(t("project.export_destination"), export_destination_row)
        export_form.addRow(t("project.export_layout"), self.export_layout_combo)
        export_group = self._export_group = QGroupBox(t("project.export_group"))
        export_layout = QVBoxLayout()
        export_layout.addLayout(export_form)
        export_layout.addWidget(export_button)
        export_group.setLayout(export_layout)

        layout = QVBoxLayout()
        layout.addLayout(form)
        layout.addWidget(open_folder_button)
        layout.addSpacing(16)
        layout.addWidget(export_group)
        layout.addStretch(1)
        widget = QWidget()
        widget.setLayout(layout)
        return widget

    def _refresh_folders(self) -> None:
        if self.campaign is None:
            return
        with QSignalBlocker(self.watched_folder_edit):
            self.watched_folder_edit.setText(self.campaign.capture.watched_folder)

    def _browse_watched_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, t("wizard.step2.watched_folder"))
        if path:
            self.watched_folder_edit.setText(path)
            self._on_watched_folder_changed()

    def _on_watched_folder_changed(self) -> None:
        if self.campaign is None:
            return
        before = self.campaign.capture.watched_folder
        after = self.watched_folder_edit.text().strip()
        if after == before:
            return
        self.campaign.capture.watched_folder = after
        self._commit("capture.watched_folder", before, after)

    def _open_campaign_folder(self) -> None:
        if self.paths is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.paths.root)))

    def _open_watched_folder(self) -> None:
        path = self.watched_folder_edit.text().strip()
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _browse_export_destination(self) -> None:
        path = QFileDialog.getExistingDirectory(self, t("project.export_destination"))
        if path:
            self.export_destination_edit.setText(path)

    def _export_derivatives_now(self) -> None:
        """Copies every produced TIFF/JPEG file out of the campaign to an
        external destination — never touches RAW/ or the campaign folder
        itself, copy only (rules 1/2)."""
        if self.paths is None or self.journal is None:
            return
        destination_text = self.export_destination_edit.text().strip()
        if not destination_text:
            QMessageBox.warning(
                self, t("project.export_no_destination_title"), t("project.export_no_destination")
            )
            return
        destination = Path(destination_text)
        layout = self.export_layout_combo.currentData()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = export_derivatives(self.paths, destination, layout=layout)
        except Exception as exc:  # noqa: BLE001 — raised in a Qt slot, it would be lost
            self._report_failure(
                "PROJECT", "bulk_export_failed", "project.export_failed", exc, "copies"
            )
            return
        finally:
            QApplication.restoreOverrideCursor()
        if self._notice_source == "copies":
            self._show_action_notice("")
        self.journal.log(
            "PROJECT",
            "bulk_export",
            details={
                "destination": str(destination),
                "layout": layout,
                "copied": result.copied,
                "skipped_existing": result.skipped_existing,
            },
        )
        QMessageBox.information(
            self,
            t("project.export_done_title"),
            t("project.export_done", copied=result.copied, skipped=result.skipped_existing),
        )

    # --- Capture --------------------------------------------------------

    def _build_capture_tab(self) -> QWidget:
        self.extensions_edit = QLineEdit()
        self.extensions_edit.editingFinished.connect(self._on_extensions_changed)

        self.watch_mode_combo = QComboBox()
        self.watch_mode_combo.addItem(t("project.watch_mode_auto"), "auto")
        self.watch_mode_combo.addItem(t("project.watch_mode_native"), "native")
        self.watch_mode_combo.addItem(t("project.watch_mode_polling"), "polling")
        self.watch_mode_combo.currentIndexChanged.connect(self._on_watch_mode_changed)

        self.stabilization_delay_spin = DecimalSpinBox()
        self.stabilization_delay_spin.setRange(0.5, 30)
        self.stabilization_delay_spin.setSuffix(" s")
        self.stabilization_delay_spin.editingFinished.connect(self._on_stabilization_delay_changed)

        self.stabilization_timeout_spin = QSpinBox()
        self.stabilization_timeout_spin.setRange(10, 3600)
        self.stabilization_timeout_spin.setSuffix(" s")
        self.stabilization_timeout_spin.editingFinished.connect(
            self._on_stabilization_timeout_changed
        )

        self.verify_checksum_check = QCheckBox(t("project.verify_checksum"))
        self.verify_checksum_check.toggled.connect(self._on_verify_checksum_changed)

        self.extra_ignored_suffixes_edit = QLineEdit()
        self.extra_ignored_suffixes_edit.setToolTip(t("project.extra_ignored_suffixes_tooltip"))
        self.extra_ignored_suffixes_edit.editingFinished.connect(
            self._on_extra_ignored_suffixes_changed
        )

        form = QFormLayout()
        form.addRow(t("project.extensions"), self.extensions_edit)
        form.addRow(t("project.watch_mode"), self.watch_mode_combo)
        form.addRow(t("project.stabilization_delay"), self.stabilization_delay_spin)
        form.addRow(t("project.stabilization_timeout"), self.stabilization_timeout_spin)
        form.addRow(self.verify_checksum_check)
        form.addRow(t("project.extra_ignored_suffixes"), self.extra_ignored_suffixes_edit)

        # Naming by idno (shown for such a campaign only).
        self.naming_settings = NamingSettingsWidget()
        self.naming_settings.committed.connect(self._on_naming_changed)
        self.naming_locked_label = QLabel(t("project.naming_locked"))
        self.naming_locked_label.setProperty("role", "secondary")
        self.naming_locked_label.setVisible(False)
        self.naming_status_label = QLabel()
        self.naming_status_label.setProperty("role", "critical")
        self.naming_status_label.setWordWrap(True)
        self.naming_status_label.setVisible(False)
        naming_layout = QVBoxLayout()
        self.naming_fixed_label = QLabel(t("project.naming_fixed_book"))
        self.naming_fixed_label.setProperty("role", "secondary")
        self.naming_fixed_label.setWordWrap(True)
        self.naming_fixed_label.setVisible(False)
        naming_layout.addWidget(self.naming_locked_label)
        naming_layout.addWidget(self.naming_fixed_label)
        naming_layout.addWidget(self.naming_settings)
        naming_layout.addWidget(self.naming_status_label)
        self.naming_group = QGroupBox(t("project.naming_group"))
        self.naming_group.setLayout(naming_layout)
        self.naming_group.setVisible(False)

        layout = QVBoxLayout()
        layout.addLayout(form)
        layout.addWidget(self.naming_group)
        layout.addStretch(1)
        widget = QWidget()
        widget.setLayout(layout)
        return widget

    def set_naming_locked(self, locked: bool) -> None:
        """Naming settings are read-only while a capture runs (capture and pause)."""
        self._naming_locked = locked
        self.naming_settings.set_locked(locked)
        self.naming_locked_label.setVisible(locked)

    def _refresh_naming(self) -> None:
        by_idno = self.campaign is not None and self.campaign.naming.source == "idno"
        book = self.campaign is not None and self.campaign.mode == MODE_BOOK
        self.naming_group.setVisible(by_idno)
        self.naming_group.setTitle(
            t("project.naming_group_book" if book else "project.naming_group")
        )
        self.naming_status_label.setVisible(False)
        names_fixed = book and self._photos_taken()
        self.naming_fixed_label.setVisible(names_fixed)
        if by_idno and self.campaign is not None:
            self.naming_settings.set_book(book)
            self.naming_settings.set_digits(self.campaign.book.digits)
            self.naming_settings.load(self.campaign.naming)
            self.naming_settings.set_names_fixed(names_fixed)
            self.naming_settings.set_locked(self._naming_locked)
        self._tabs.setTabText(
            self._tabs.indexOf(self._csv_tab_widget),
            t("project.tab_images") if by_idno else t("project.tab_csv"),
        )
        self.csv_table_hint.setVisible(by_idno and not book)

    def _photos_taken(self) -> bool:
        """A photo is in the inventory or in RAW/ (which counts if the list was lost)."""
        if self.inventory is not None and self.inventory.rows:
            return True
        if self.paths is None:
            return False
        try:
            return any(self.paths.raw_dir.iterdir())
        except OSError:
            return False  # unreadable folder: the campaign stays adjustable

    def _on_naming_changed(self) -> None:
        """Applies the naming settings once a field is left, if they are valid."""
        campaign = self.campaign
        if campaign is None or campaign.naming.source != "idno" or self._naming_locked:
            return
        problem = self.naming_settings.problem()
        if problem is not None:
            self.naming_status_label.setText(t("project.naming_invalid", problem=problem))
            self.naming_status_label.setVisible(True)
            return
        self.naming_status_label.setVisible(False)
        if campaign.mode == MODE_BOOK and self.naming_settings.digits() != campaign.book.digits:
            digits = campaign.book.digits
            campaign.book.digits = self.naming_settings.digits()
            self._commit("book.digits", digits, campaign.book.digits)
        before = campaign.naming
        after = self.naming_settings.naming()
        if after == before:
            return
        campaign.naming = after
        self._commit("naming", _naming_summary(before), _naming_summary(after))

    def _refresh_capture(self) -> None:
        if self.campaign is None:
            return
        c = self.campaign.capture
        with ExitStack() as stack:
            for w in (
                self.extensions_edit,
                self.watch_mode_combo,
                self.stabilization_delay_spin,
                self.stabilization_timeout_spin,
                self.verify_checksum_check,
                self.extra_ignored_suffixes_edit,
            ):
                stack.enter_context(QSignalBlocker(w))
            self.extensions_edit.setText(", ".join(c.extensions))
            self.watch_mode_combo.setCurrentIndex(self.watch_mode_combo.findData(c.watch_mode))
            self.stabilization_delay_spin.setValue(c.stabilization_delay_s)
            self.stabilization_timeout_spin.setValue(c.stabilization_timeout_s)
            self.verify_checksum_check.setChecked(c.verify_checksum)
            self.extra_ignored_suffixes_edit.setText(", ".join(c.extra_ignored_suffixes))

    def _on_extensions_changed(self) -> None:
        if self.campaign is None:
            return
        before = self.campaign.capture.extensions
        after = [e.strip() for e in self.extensions_edit.text().split(",") if e.strip()]
        if after == before:
            return
        self.campaign.capture.extensions = after
        self._commit("capture.extensions", before, after)

    def _on_watch_mode_changed(self, _index: int) -> None:
        if self.campaign is None:
            return
        before = self.campaign.capture.watch_mode
        after = self.watch_mode_combo.currentData()
        if after == before:
            return
        self.campaign.capture.watch_mode = after
        self._commit("capture.watch_mode", before, after)

    def _on_stabilization_delay_changed(self) -> None:
        if self.campaign is None:
            return
        before = self.campaign.capture.stabilization_delay_s
        after = self.stabilization_delay_spin.value()
        if after == before:
            return
        self.campaign.capture.stabilization_delay_s = after
        self._commit("capture.stabilization_delay_s", before, after)

    def _on_stabilization_timeout_changed(self) -> None:
        if self.campaign is None:
            return
        before = self.campaign.capture.stabilization_timeout_s
        after = self.stabilization_timeout_spin.value()
        if after == before:
            return
        self.campaign.capture.stabilization_timeout_s = after
        self._commit("capture.stabilization_timeout_s", before, after)

    def _on_verify_checksum_changed(self, checked: bool) -> None:
        if self.campaign is None:
            return
        before = self.campaign.capture.verify_checksum
        after = bool(checked)
        if after == before:
            return
        self.campaign.capture.verify_checksum = after
        self._commit("capture.verify_checksum", before, after)

    def _on_extra_ignored_suffixes_changed(self) -> None:
        if self.campaign is None:
            return
        before = self.campaign.capture.extra_ignored_suffixes
        after = [s.strip() for s in self.extra_ignored_suffixes_edit.text().split(",") if s.strip()]
        if after == before:
            return
        self.campaign.capture.extra_ignored_suffixes = after
        self._commit("capture.extra_ignored_suffixes", before, after)

    # --- Framing --------------------------------------------------------

    def _build_framing_tab(self) -> QWidget:
        self.framing_enabled_check = QCheckBox(t("wizard.step4.framing_enabled"))
        self.framing_enabled_check.toggled.connect(self._on_framing_enabled_changed)

        self.orientation_combo = QComboBox()
        self.orientation_combo.addItem(t("common.horizontal"), "horizontal")
        self.orientation_combo.addItem(t("common.vertical"), "vertical")
        self.orientation_combo.currentIndexChanged.connect(self._on_orientation_changed)

        self.size_mode_combo = QComboBox()
        self.size_mode_combo.addItem(t("wizard.step4.size_mode_native"), "native")
        self.size_mode_combo.addItem(t("wizard.step4.size_mode_fixed"), "fixed")
        self.size_mode_combo.currentIndexChanged.connect(self._on_size_mode_changed)

        self.width_spin = QSpinBox()
        self.width_spin.setRange(512, 20000)
        self.width_spin.editingFinished.connect(self._on_dimensions_changed)
        self.height_spin = QSpinBox()
        self.height_spin.setRange(512, 20000)
        self.height_spin.editingFinished.connect(self._on_dimensions_changed)

        self.margin_spin = DecimalSpinBox()
        self.margin_spin.setRange(0, 20)
        self.margin_spin.setSuffix(t("units.percent_suffix"))
        self.margin_spin.editingFinished.connect(self._on_margin_changed)

        self.detection_budget_combo = QComboBox()
        for tier_s in sorted(framing.BUDGET_TIERS_S):
            self.detection_budget_combo.addItem(f"{tier_s:.0f} s", tier_s)
        self.detection_budget_combo.setToolTip(t("wizard.step4.detection_budget_hint"))
        self.detection_budget_combo.currentIndexChanged.connect(self._on_detection_budget_changed)

        form = QFormLayout()
        form.addRow(self.framing_enabled_check)
        form.addRow(t("wizard.step4.default_orientation"), self.orientation_combo)
        form.addRow(t("wizard.step4.size_mode"), self.size_mode_combo)
        form.addRow(t("wizard.step4.final_width"), self.width_spin)
        form.addRow(t("wizard.step4.final_height"), self.height_spin)
        form.addRow(t("wizard.step4.margin_pct"), self.margin_spin)
        form.addRow(t("wizard.step4.detection_budget"), self.detection_budget_combo)

        widget = QWidget()
        widget.setLayout(form)
        return widget

    def _refresh_framing(self) -> None:
        if self.campaign is None:
            return
        f = self.campaign.framing
        with ExitStack() as stack:
            for w in (
                self.framing_enabled_check,
                self.orientation_combo,
                self.size_mode_combo,
                self.width_spin,
                self.height_spin,
                self.margin_spin,
                self.detection_budget_combo,
            ):
                stack.enter_context(QSignalBlocker(w))
            self.framing_enabled_check.setChecked(f.enabled)
            self.orientation_combo.setCurrentIndex(
                self.orientation_combo.findData(f.default_orientation)
            )
            self.size_mode_combo.setCurrentIndex(self.size_mode_combo.findData(f.size_mode))
            self.width_spin.setValue(f.final_dimensions_px[0])
            self.height_spin.setValue(f.final_dimensions_px[1])
            self.margin_spin.setValue(f.margin_pct)
            self.detection_budget_combo.setCurrentIndex(
                self.detection_budget_combo.findData(f.detection_budget_s)
            )
        self.width_spin.setEnabled(f.size_mode == "fixed")
        self.height_spin.setEnabled(f.size_mode == "fixed")
        # `master` needs its framing as is (square frame, native size).
        master = self.campaign.mode == MODE_MASTER
        self.framing_enabled_check.setEnabled(not master)
        self.size_mode_combo.setEnabled(not master)

    def _on_framing_enabled_changed(self, checked: bool) -> None:
        if self.campaign is None:
            return
        before = self.campaign.framing.enabled
        after = bool(checked)
        if after == before:
            return
        self.campaign.framing.enabled = after
        self._commit("framing.enabled", before, after)

    def _on_orientation_changed(self, _index: int) -> None:
        if self.campaign is None:
            return
        before = self.campaign.framing.default_orientation
        after = self.orientation_combo.currentData()
        if after == before:
            return
        self.campaign.framing.default_orientation = after
        self._commit("framing.default_orientation", before, after)

    def _on_size_mode_changed(self, _index: int) -> None:
        if self.campaign is None:
            return
        before = self.campaign.framing.size_mode
        after = self.size_mode_combo.currentData()
        self.width_spin.setEnabled(after == "fixed")
        self.height_spin.setEnabled(after == "fixed")
        if after == before:
            return
        self.campaign.framing.size_mode = after
        self._commit("framing.size_mode", before, after)

    def _on_dimensions_changed(self) -> None:
        if self.campaign is None:
            return
        before = list(self.campaign.framing.final_dimensions_px)
        after = [self.width_spin.value(), self.height_spin.value()]
        if after == before:
            return
        self.campaign.framing.final_dimensions_px = after
        self._commit("framing.final_dimensions_px", before, after)

    def _on_margin_changed(self) -> None:
        if self.campaign is None:
            return
        before = self.campaign.framing.margin_pct
        after = self.margin_spin.value()
        if after == before:
            return
        self.campaign.framing.margin_pct = after
        self._commit("framing.margin_pct", before, after)

    def _on_detection_budget_changed(self, _index: int) -> None:
        if self.campaign is None:
            return
        before = self.campaign.framing.detection_budget_s
        after = self.detection_budget_combo.currentData()
        if after == before:
            return
        self.campaign.framing.detection_budget_s = after
        self._commit("framing.detection_budget_s", before, after)

    # --- Exports --------------------------------------------------------

    def _build_exports_tab(self) -> QWidget:
        self.tiff_enabled_check = QCheckBox(t("wizard.step5.enabled"))
        self.tiff_enabled_check.toggled.connect(self._on_tiff_enabled_changed)
        self.tiff_bits_combo = QComboBox()
        self.tiff_bits_combo.addItems(["8", "16"])
        self.tiff_bits_combo.currentIndexChanged.connect(self._on_tiff_bits_changed)
        self.tiff_compression_combo = QComboBox()
        self.tiff_compression_combo.addItem(t("wizard.step5.compression_none"), "none")
        self.tiff_compression_combo.addItem(t("wizard.step5.compression_lzw"), "lzw")
        self.tiff_compression_combo.currentIndexChanged.connect(self._on_tiff_compression_changed)
        self.tiff_colorspace_combo = QComboBox()
        self.tiff_colorspace_combo.addItem(t("wizard.step5.colorspace_srgb"), "srgb")
        self.tiff_colorspace_combo.addItem(t("wizard.step5.colorspace_gray"), "gray")
        self.tiff_colorspace_combo.currentIndexChanged.connect(self._on_tiff_colorspace_changed)
        tiff_form = QFormLayout()
        tiff_form.addRow(self.tiff_enabled_check)
        tiff_form.addRow(t("wizard.step5.bits"), self.tiff_bits_combo)
        tiff_form.addRow(t("wizard.step5.compression"), self.tiff_compression_combo)
        tiff_form.addRow(t("wizard.step5.colorspace"), self.tiff_colorspace_combo)
        tiff_group = QGroupBox(t("wizard.step5.tiff_group"))
        tiff_group.setLayout(tiff_form)

        self.jpeg_master_enabled_check = QCheckBox(t("wizard.step5.enabled"))
        self.jpeg_master_enabled_check.toggled.connect(self._on_jpeg_master_enabled_changed)
        self.jpeg_master_quality_spin = QSpinBox()
        self.jpeg_master_quality_spin.setRange(1, 100)
        self.jpeg_master_quality_spin.editingFinished.connect(self._on_jpeg_master_quality_changed)
        self.jpeg_master_long_edge_spin = QSpinBox()
        self.jpeg_master_long_edge_spin.setRange(0, 20000)
        self.jpeg_master_long_edge_spin.setSpecialValueText(t("wizard.step5.long_edge_full"))
        self.jpeg_master_long_edge_spin.editingFinished.connect(
            self._on_jpeg_master_long_edge_changed
        )
        jpeg_master_form = QFormLayout()
        jpeg_master_form.addRow(self.jpeg_master_enabled_check)
        jpeg_master_form.addRow(t("wizard.step5.quality"), self.jpeg_master_quality_spin)
        jpeg_master_form.addRow(t("wizard.step5.long_edge"), self.jpeg_master_long_edge_spin)
        jpeg_master_group = QGroupBox(t("wizard.step5.jpeg_master_group"))
        jpeg_master_group.setLayout(jpeg_master_form)

        self.jpeg_positive_enabled_check = QCheckBox(t("wizard.step5.enabled"))
        self.jpeg_positive_enabled_check.toggled.connect(self._on_jpeg_positive_enabled_changed)
        self.jpeg_positive_quality_spin = QSpinBox()
        self.jpeg_positive_quality_spin.setRange(1, 100)
        self.jpeg_positive_quality_spin.editingFinished.connect(
            self._on_jpeg_positive_quality_changed
        )
        self.jpeg_positive_long_edge_spin = QSpinBox()
        self.jpeg_positive_long_edge_spin.setRange(0, 20000)
        self.jpeg_positive_long_edge_spin.setSpecialValueText(t("wizard.step5.long_edge_full"))
        self.jpeg_positive_long_edge_spin.editingFinished.connect(
            self._on_jpeg_positive_long_edge_changed
        )
        self.jpeg_positive_flip_check = QCheckBox(t("wizard.step5.horizontal_flip"))
        self.jpeg_positive_flip_check.toggled.connect(self._on_jpeg_positive_flip_changed)

        self.jpeg_positive_suffix_edit = QLineEdit()
        self.jpeg_positive_suffix_edit.editingFinished.connect(
            self._on_jpeg_positive_suffix_changed
        )

        jpeg_positive_form = QFormLayout()
        jpeg_positive_form.addRow(self.jpeg_positive_enabled_check)
        jpeg_positive_form.addRow(t("wizard.step5.quality"), self.jpeg_positive_quality_spin)
        jpeg_positive_form.addRow(t("wizard.step5.long_edge"), self.jpeg_positive_long_edge_spin)
        jpeg_positive_form.addRow(self.jpeg_positive_flip_check)
        jpeg_positive_form.addRow(t("wizard.step5.suffix"), self.jpeg_positive_suffix_edit)
        jpeg_positive_group = QGroupBox(t("wizard.step5.jpeg_positive_group"))
        jpeg_positive_group.setLayout(jpeg_positive_form)

        layout = QVBoxLayout()
        layout.addWidget(tiff_group)
        layout.addWidget(jpeg_master_group)
        layout.addWidget(jpeg_positive_group)
        layout.addStretch(1)
        widget = QWidget()
        widget.setLayout(layout)
        return widget

    def _refresh_exports(self) -> None:
        if self.campaign is None:
            return
        e = self.campaign.exports
        widgets = (
            self.tiff_enabled_check,
            self.tiff_bits_combo,
            self.tiff_compression_combo,
            self.tiff_colorspace_combo,
            self.jpeg_master_enabled_check,
            self.jpeg_master_quality_spin,
            self.jpeg_master_long_edge_spin,
            self.jpeg_positive_enabled_check,
            self.jpeg_positive_quality_spin,
            self.jpeg_positive_long_edge_spin,
            self.jpeg_positive_flip_check,
            self.jpeg_positive_suffix_edit,
        )
        with ExitStack() as stack:
            for w in widgets:
                stack.enter_context(QSignalBlocker(w))
            self.tiff_enabled_check.setChecked(e.tiff.enabled)
            self.tiff_bits_combo.setCurrentText(str(e.tiff.bits))
            self.tiff_compression_combo.setCurrentIndex(
                self.tiff_compression_combo.findData(e.tiff.compression)
            )
            self.tiff_colorspace_combo.setCurrentIndex(
                self.tiff_colorspace_combo.findData(e.tiff.colorspace)
            )
            self.jpeg_master_enabled_check.setChecked(e.jpeg_master.enabled)
            self.jpeg_master_quality_spin.setValue(e.jpeg_master.quality)
            self.jpeg_master_long_edge_spin.setValue(e.jpeg_master.long_edge_px)
            self.jpeg_positive_enabled_check.setChecked(e.jpeg_positive.enabled)
            self.jpeg_positive_quality_spin.setValue(e.jpeg_positive.quality)
            self.jpeg_positive_long_edge_spin.setValue(e.jpeg_positive.long_edge_px)
            self.jpeg_positive_flip_check.setChecked(e.jpeg_positive.horizontal_flip)
            self.jpeg_positive_suffix_edit.setText(e.jpeg_positive.suffix)
        # `master`: the two masters stay on and there is no positive.
        master = self.campaign.mode == MODE_MASTER
        for w in (
            self.tiff_enabled_check,
            self.jpeg_master_enabled_check,
            self.jpeg_positive_enabled_check,
        ):
            w.setEnabled(not master)

    def _on_tiff_enabled_changed(self, checked: bool) -> None:
        self._commit_export_field("tiff.enabled", "tiff", "enabled", bool(checked))

    def _on_tiff_bits_changed(self, _index: int) -> None:
        self._commit_export_field(
            "tiff.bits", "tiff", "bits", int(self.tiff_bits_combo.currentText())
        )

    def _on_tiff_compression_changed(self, _index: int) -> None:
        self._commit_export_field(
            "tiff.compression", "tiff", "compression", self.tiff_compression_combo.currentData()
        )

    def _on_tiff_colorspace_changed(self, _index: int) -> None:
        self._commit_export_field(
            "tiff.colorspace", "tiff", "colorspace", self.tiff_colorspace_combo.currentData()
        )

    def _on_jpeg_master_enabled_changed(self, checked: bool) -> None:
        self._commit_export_field("jpeg_master.enabled", "jpeg_master", "enabled", bool(checked))

    def _on_jpeg_master_quality_changed(self) -> None:
        self._commit_export_field(
            "jpeg_master.quality", "jpeg_master", "quality", self.jpeg_master_quality_spin.value()
        )

    def _on_jpeg_master_long_edge_changed(self) -> None:
        self._commit_export_field(
            "jpeg_master.long_edge_px",
            "jpeg_master",
            "long_edge_px",
            self.jpeg_master_long_edge_spin.value(),
        )

    def _on_jpeg_positive_enabled_changed(self, checked: bool) -> None:
        self._commit_export_field(
            "jpeg_positive.enabled", "jpeg_positive", "enabled", bool(checked)
        )

    def _on_jpeg_positive_quality_changed(self) -> None:
        self._commit_export_field(
            "jpeg_positive.quality",
            "jpeg_positive",
            "quality",
            self.jpeg_positive_quality_spin.value(),
        )

    def _on_jpeg_positive_long_edge_changed(self) -> None:
        self._commit_export_field(
            "jpeg_positive.long_edge_px",
            "jpeg_positive",
            "long_edge_px",
            self.jpeg_positive_long_edge_spin.value(),
        )

    def _on_jpeg_positive_flip_changed(self, checked: bool) -> None:
        self._commit_export_field(
            "jpeg_positive.horizontal_flip", "jpeg_positive", "horizontal_flip", bool(checked)
        )

    def _on_jpeg_positive_suffix_changed(self) -> None:
        self._commit_export_field(
            "jpeg_positive.suffix", "jpeg_positive", "suffix", self.jpeg_positive_suffix_edit.text()
        )

    def _commit_export_field(self, key: str, section: str, attr: str, after: Any) -> None:
        if self.campaign is None:
            return
        target = getattr(self.campaign.exports, section)
        before = getattr(target, attr)
        if after == before:
            return
        setattr(target, attr, after)
        self._commit(f"exports.{key}", before, after)

    # --- Metadata (IPTC) --------------------------------------------------

    def _build_metadata_tab(self) -> QWidget:
        self.creator_edit = QLineEdit()
        self.creator_edit.editingFinished.connect(
            lambda: self._commit_iptc_field("creator", self.creator_edit.text().strip())
        )
        self.institution_iptc_edit = QLineEdit()
        self.institution_iptc_edit.editingFinished.connect(
            lambda: self._commit_iptc_field(
                "institution", self.institution_iptc_edit.text().strip()
            )
        )
        self.copyright_edit = QLineEdit()
        self.copyright_edit.editingFinished.connect(
            lambda: self._commit_iptc_field("copyright", self.copyright_edit.text().strip())
        )
        self.collection_edit = QLineEdit()
        self.collection_edit.editingFinished.connect(
            lambda: self._commit_iptc_field("collection", self.collection_edit.text().strip())
        )
        self.keywords_edit = QLineEdit()
        self.keywords_edit.editingFinished.connect(self._on_keywords_changed)

        form = QFormLayout()
        form.addRow(t("wizard.step6.creator"), self.creator_edit)
        form.addRow(t("wizard.step6.institution"), self.institution_iptc_edit)
        form.addRow(t("wizard.step6.copyright"), self.copyright_edit)
        form.addRow(t("wizard.step6.collection"), self.collection_edit)
        form.addRow(t("wizard.step6.keywords"), self.keywords_edit)
        widget = QWidget()
        widget.setLayout(form)
        return widget

    def _refresh_metadata(self) -> None:
        if self.campaign is None:
            return
        i = self.campaign.iptc
        widgets = (
            self.creator_edit,
            self.institution_iptc_edit,
            self.copyright_edit,
            self.collection_edit,
            self.keywords_edit,
        )
        with ExitStack() as stack:
            for w in widgets:
                stack.enter_context(QSignalBlocker(w))
            self.creator_edit.setText(i.creator)
            self.institution_iptc_edit.setText(i.institution)
            self.copyright_edit.setText(i.copyright)
            self.collection_edit.setText(i.collection)
            self.keywords_edit.setText(", ".join(i.keywords))

    def _commit_iptc_field(self, attr: str, after: str) -> None:
        if self.campaign is None:
            return
        before = getattr(self.campaign.iptc, attr)
        if after == before:
            return
        setattr(self.campaign.iptc, attr, after)
        self._commit(f"iptc.{attr}", before, after)

    def _on_keywords_changed(self) -> None:
        if self.campaign is None:
            return
        before = self.campaign.iptc.keywords
        after = [k.strip() for k in self.keywords_edit.text().split(",") if k.strip()]
        if after == before:
            return
        self.campaign.iptc.keywords = after
        self._commit("iptc.keywords", before, after)

    # --- CSV ----------------------------------------------------------------

    def _build_csv_tab(self) -> QWidget:
        self.csv_search_edit = QLineEdit()
        self.csv_search_edit.setPlaceholderText(t("project.csv_search_placeholder"))
        self.csv_search_edit.textChanged.connect(self._apply_csv_filter)

        self.csv_status_filter = QComboBox()
        self.csv_status_filter.addItem(t("project.csv_filter_all"), "")
        self.csv_status_filter.addItem(t("project.csv_filter_todo"), "todo")
        self.csv_status_filter.addItem(t("project.csv_filter_done"), "done")
        self.csv_status_filter.currentIndexChanged.connect(self._apply_csv_filter)

        toolbar = QHBoxLayout()
        toolbar.addWidget(self.csv_search_edit, 1)
        toolbar.addWidget(self.csv_status_filter)

        self.csv_table = CsvTableWidget()
        self.csv_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.csv_table.customContextMenuRequested.connect(self._show_csv_context_menu)
        self.csv_table_hint = QLabel(t("project.idno_table_hint"))
        self.csv_table_hint.setProperty("role", "secondary")
        self.csv_table_hint.setVisible(False)

        layout = QVBoxLayout()
        layout.addWidget(self.csv_table_hint)
        layout.addLayout(toolbar)
        layout.addWidget(self.csv_table, 1)
        widget = QWidget()
        widget.setLayout(layout)
        return widget

    def _refresh_csv(self, *, filter_text: str = "", filter_status: str = "") -> None:
        if self.inventory is None:
            return
        rows = self.inventory.rows
        book = self.campaign is not None and self.campaign.mode == MODE_BOOK
        if filter_status and not book:  # the filter is hidden for a book
            rows = [r for r in rows if r[STATUS_COLUMN] == filter_status]
        if filter_text:
            needle = filter_text.lower()
            searched = [self.inventory.name_column, *(["idno"] if book else [])]
            rows = [r for r in rows if any(needle in r.get(c, "").lower() for c in searched)]
        if book:
            rows = self._in_page_order(rows)
        # An idno campaign has no list to follow, hence no cursor to show.
        by_idno = self.campaign is not None and self.campaign.naming.source == "idno"
        cursor = (
            self.inventory.current_index()
            if not filter_text and not filter_status and not by_idno
            else None
        )
        self.csv_table.populate(
            fieldnames=self.inventory.fieldnames,
            name_column=self.inventory.name_column,
            rows=rows,
            cursor=cursor,
        )
        self._show_columns(book, rows)

    def _in_page_order(self, rows: list[dict[str, str]]) -> list[dict[str, str]]:
        """Book images by call number then page; the list itself keeps its order."""
        assert self.campaign is not None and self.inventory is not None
        name_column = self.inventory.name_column
        digits = self.campaign.book.digits
        try:
            transforms = self.campaign.naming.build_transforms()
            return sorted(
                rows,
                key=lambda r: page_order(
                    r.get(name_column, ""), r.get("idno", ""), digits, transforms
                ),
            )
        except Exception:
            get_logger().exception("book images not sorted")
            return rows

    def _show_columns(self, book: bool, rows: list[dict[str, str]]) -> None:
        """A book shows the name and the call number (the status only if one is not done)."""
        self.csv_status_filter.setVisible(not book)
        self.csv_search_edit.setPlaceholderText(
            t("project.book_search_placeholder" if book else "project.csv_search_placeholder")
        )
        assert self.inventory is not None
        columns = ordered_columns(self.inventory.fieldnames, self.inventory.name_column)
        useful = {self.inventory.name_column, "idno"}
        if any(r.get(STATUS_COLUMN) != "done" for r in rows):
            useful.add(STATUS_COLUMN)
        for index, column in enumerate(["", *columns]):  # column 0: line number
            self.csv_table.setColumnHidden(index, book and column not in useful)
            if book and column == "idno":
                self.csv_table.horizontalHeaderItem(index).setText(t("project.column_cote"))

    def refresh_csv_view(self) -> None:
        """Re-applies the current filter (e.g. after an external cursor change)."""
        self._apply_csv_filter()

    def _apply_csv_filter(self) -> None:
        self._refresh_csv(
            filter_text=self.csv_search_edit.text().strip(),
            filter_status=self.csv_status_filter.currentData() or "",
        )

    def focus_csv_search(self) -> None:
        """Ctrl+F; also used by Project ▸ CSV ▸ View."""
        self._tabs.setCurrentIndex(self._tabs.indexOf(self._csv_tab_widget))
        self.csv_search_edit.setFocus()
        self.csv_search_edit.selectAll()

    def reload_csv(self) -> None:
        """Project ▸ CSV ▸ Reload (E-13). A file that cannot be read leaves the list
        as it was, and says why."""
        if self.campaign is None or self.paths is None or self.journal is None:
            return
        if self.inventory is None or self.state is None:
            return
        try:
            inventory = load_inventory(self.paths.inventory_csv, self.campaign.naming.csv_column)
        except Exception as exc:  # noqa: BLE001 — raised in a Qt slot, it would be lost
            self._report_failure("CSV", "reload_failed", "project.csv_reload_failed", exc, "reload")
            return
        # In place: the sessions built on this list must not keep the old one.
        restored = reload_inventory(
            self.campaign, self.inventory, inventory, self.state, self.paths
        )
        column = adopt_name_column(self.campaign, self.inventory, self.paths)
        notices = []
        if column is not None:
            notices.append(t("project.name_column_fallback", column=column))
        notices.extend(restored_notices(restored))
        if notices:
            self._show_action_notice("\n".join(notices), "reload")
        elif self._notice_source != "copies":
            self._show_action_notice("")
        self._refresh_csv()
        self._log("CSV", "external_reload")

    def export_csv(self, destination: Path) -> None:
        """Project ▸ CSV ▸ Export to…"""
        if self.paths is None or self.journal is None:
            return
        try:
            export_inventory(self.paths.inventory_csv, destination)
        except Exception as exc:  # noqa: BLE001 — raised in a Qt slot, it would be lost
            self._report_failure(
                "CSV", "export_failed", "project.csv_export_failed", exc, "csv_export"
            )
            return
        if self._notice_source == "csv_export":  # a notice left by a reload stays
            self._show_action_notice("")
        self._log("CSV", "exported", details={"to": str(destination)})

    def _inventory_changed_outside(self) -> bool:
        known = self.inventory.file_mtime
        try:
            return known is not None and has_been_modified_externally(
                self.paths.inventory_csv, known
            )
        except OSError:
            return False  # no file left to overwrite

    def show_capture_notice(self, text: str) -> None:
        """What leaving capture has to say; another notice is not erased by an empty one."""
        if text or self._notice_source == "capture":
            self._show_action_notice(text, "capture")

    def add_capture_notice(self, text: str) -> None:
        """Heard after the stop: added to what leaving capture already said."""
        if self._notice_source == "capture":
            text = f"{self.action_notice_label.text()}\n{text}"
        self._show_action_notice(text, "capture")

    def _show_action_notice(self, text: str, source: str = "") -> None:
        self._notice_source = source if text else ""
        self.action_notice_label.setText(text)
        self.action_notice_label.setVisible(bool(text))

    def _report_failure(
        self, event_type: str, action: str, key: str, exc: Exception, source: str
    ) -> None:
        get_logger().warning("%s: %s", event_type, action, exc_info=exc)
        self._log(
            event_type,
            action,
            level="warn",
            details={"error": f"{type(exc).__name__}: {exc}"},
            result="error",
        )
        problem = str(exc) if source == "copies" else self._csv_problem(exc)
        self._show_action_notice(t(key, problem=problem), source)

    def _csv_problem(self, exc: Exception) -> str:
        if isinstance(exc, InvalidCsvError):
            problems = list(exc.details.get("problems", []))
            shown = "; ".join(localized(p) for p in problems[:_PROBLEMS_SHOWN])
            more = len(problems) - _PROBLEMS_SHOWN
            return f"{shown} (+{more})" if more > 0 else shown
        if isinstance(exc, FileNotFoundError) and not self.paths.inventory_csv.exists():
            return t("project.csv_file_missing")
        return str(exc)

    def _log(self, event_type: str, action: str, **entry: Any) -> None:
        try:
            self.journal.log(event_type, action, **entry)
        except OSError:
            get_logger().warning("%s: %s not written to the journal", event_type, action)

    def _show_csv_context_menu(self, pos: QPoint) -> None:
        row = self.csv_table.currentRow()
        if row < 0 or self.inventory is None:
            return
        if self.campaign is not None and self.campaign.naming.source == "idno":
            return  # neither a cursor to move nor a row to redo
        name_item = self.csv_table.item(row, 1)
        if name_item is None:
            return
        name = name_item.text()
        row_data = self.inventory.row(name)
        if row_data is None:
            return

        menu = QMenu(self)
        if row_data[STATUS_COLUMN] == "done":
            action = menu.addAction(t("project.csv_redo_image"))
            action.triggered.connect(lambda: self.redo_requested.emit(name))
        else:
            action = menu.addAction(t("project.csv_set_cursor_here"))
            action.triggered.connect(lambda: self.cursor_change_requested.emit(name))
        menu.exec(self.csv_table.viewport().mapToGlobal(pos))

    # --- Log -----------------------------------------------------------------

    def _build_export_queue_tab(self) -> QWidget:
        """Same widget/data as the "Export queue" dock (`MainWindow.
        export_queue_panel`, shown during capture) — a second, always-
        reachable place to see it without having to be in the middle of a
        capture session, e.g. while a background regenerate (Statistics
        screen) is still draining. `MainWindow` refreshes both from the
        same `pending_tasks()` call; this screen has no session of its
        own to read it from directly."""
        self.export_queue_panel = ExportQueuePanel()
        layout = QVBoxLayout()
        layout.addWidget(self.export_queue_panel, 1)
        tab = QWidget()
        tab.setLayout(layout)
        return tab

    def _build_log_tab(self) -> QWidget:
        self.log_type_filter = QComboBox()
        self.log_type_filter.addItem(t("project.log_filter_all_types"), "")
        for event_type in (
            "PROJECT",
            "CSV",
            "CAPTURE",
            "FILE",
            "NAMING",
            "FRAMING",
            "EXPORT",
            "REJECT",
            "METADATA",
            "SYSTEM",
        ):
            self.log_type_filter.addItem(event_type, event_type)
        self.log_type_filter.currentIndexChanged.connect(self._refresh_log)

        self.log_level_filter = QComboBox()
        self.log_level_filter.addItem(t("project.log_filter_all_levels"), "")
        for level in ("info", "warn", "error"):
            self.log_level_filter.addItem(level, level)
        self.log_level_filter.currentIndexChanged.connect(self._refresh_log)

        open_logs_button = QPushButton(t("project.open_logs_folder"))
        open_logs_button.clicked.connect(self._open_logs_folder)

        toolbar = QHBoxLayout()
        toolbar.addWidget(self.log_type_filter)
        toolbar.addWidget(self.log_level_filter)
        toolbar.addStretch(1)
        toolbar.addWidget(open_logs_button)

        self.log_table = LogTableWidget()

        layout = QVBoxLayout()
        layout.addLayout(toolbar)
        layout.addWidget(self.log_table, 1)
        widget = QWidget()
        widget.setLayout(layout)
        return widget

    def _refresh_log(self, *_args: object) -> None:
        if self.paths is None:
            return
        self.log_table.load_today(
            self.paths.logs_dir,
            type_filter=self.log_type_filter.currentData() or "",
            level_filter=self.log_level_filter.currentData() or "",
        )

    def show_log_tab(self) -> None:
        """Project ▸ Today's log."""
        self._tabs.setCurrentIndex(self._tabs.indexOf(self._log_tab_widget))

    def _open_logs_folder(self) -> None:
        if self.paths is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.paths.logs_dir)))

    def open_campaign_folder(self) -> None:
        """Project ▸ Open campaign folder."""
        self._open_campaign_folder()
