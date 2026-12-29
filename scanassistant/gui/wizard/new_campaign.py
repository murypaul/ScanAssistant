"""New-campaign wizard, seven steps.

Everything stays editable afterward in the project screen: this wizard
only builds a `Campaign` in memory and calls
`project.campaign.create_campaign()` on the last step. Full validation
(`Campaign.validate()`) isn't duplicated here — only minimal checks drive
whether "Next" is enabled (non-empty name, folders chosen, valid CSV or naming settings);
any deeper error (invalid characters, numeric bounds) surfaces at
creation time and sends the operator back to the wizard rather than
closing the window.
"""

from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

from scanassistant.gui.errors import format_business_error
from scanassistant.gui.widgets.csv_table import CsvTableWidget
from scanassistant.gui.widgets.decimal_input import DecimalSpinBox
from scanassistant.gui.widgets.naming_settings import NamingSettingsWidget
from scanassistant.gui.wizard.folder_defaults import recent_projects, safe_folders
from scanassistant.i18n import localized, t
from scanassistant.imaging import framing as framing_module
from scanassistant.project.campaign import (
    BOOK_DIGITS,
    DEFAULT_CHART_TEMPLATE,
    MODE_BOOK,
    MODE_MASTER,
    MODE_NEGATIVE,
    MODE_SIMPLE,
    Campaign,
    CreatedCampaign,
    MasterConfig,
    NamingConfig,
    create_campaign,
    is_negative,
    load_campaign,
)
from scanassistant.project.errors import InvalidCampaignError, InvalidCsvError, ScanAssistantError
from scanassistant.project.inventory import MAX_NAME_LENGTH, ImportedInventory, import_csv
from scanassistant.project.layout import CampaignPaths


def _set_role(widget: QWidget, role: str) -> None:
    widget.setProperty("role", role)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


class IdentityPage(QWizardPage):
    """Step 1: identity."""

    template_loaded = Signal(object)  # Campaign
    mode_changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setTitle(t("wizard.step1.title"))
        self.setSubTitle(t("wizard.step1.subtitle"))

        self.name_edit = QLineEdit()
        self.name_edit.setMinimumWidth(420)
        self.name_edit.textChanged.connect(lambda _: self.completeChanged.emit())
        self.description_edit = QPlainTextEdit()
        self.description_edit.setFixedHeight(60)
        self.operator_edit = QLineEdit()
        self.institution_edit = QLineEdit()

        # Structural, locked once capture starts (like `media_type`) — decides
        # whether the Framing/Exports steps are even shown (`nextId()`).
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(t("wizard.step1.mode_negative"), MODE_NEGATIVE)
        self.mode_combo.addItem(t("wizard.step1.mode_master"), MODE_MASTER)
        self.mode_combo.addItem(t("wizard.step1.mode_simple"), MODE_SIMPLE)
        self.mode_combo.addItem(t("wizard.step1.mode_book"), MODE_BOOK)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.mode_hint = QLabel()
        self.mode_hint.setProperty("role", "secondary")
        self.mode_hint.setWordWrap(True)
        # The only naming choice of a book: it replaces the whole naming page.
        self.digits_combo = QComboBox()
        for digits in BOOK_DIGITS:
            self.digits_combo.addItem(str(digits), digits)

        # Clones every setting *except* identity (name/description must stay
        # unique per campaign) and folders/CSV (instance-specific): framing,
        # exports, metadata, naming column, equipment, capture options.
        clone_button = QPushButton(t("wizard.step1.clone_button"))
        clone_button.clicked.connect(self._clone_from_existing)
        self.clone_label = QLabel()
        self.clone_label.setProperty("role", "secondary")
        self.clone_label.setWordWrap(True)

        form = QFormLayout(self)
        form.addRow(t("wizard.step1.name"), self.name_edit)
        form.addRow(t("wizard.step1.description"), self.description_edit)
        form.addRow(t("wizard.step1.operator"), self.operator_edit)
        form.addRow(t("wizard.step1.institution"), self.institution_edit)
        form.addRow(t("wizard.step1.mode"), self.mode_combo)
        form.addRow("", self.mode_hint)
        form.addRow(t("naming.book_digits"), self.digits_combo)
        self._form = form
        form.addRow("", clone_button)
        form.addRow("", self.clone_label)
        self._on_mode_changed()

    def digits(self) -> int:
        return int(self.digits_combo.currentData())

    def _on_mode_changed(self, _index: int = 0) -> None:
        self.mode_hint.setText(t(f"wizard.step1.hint_{self.mode_combo.currentData()}"))
        if hasattr(self, "_form"):
            self._form.setRowVisible(
                self.digits_combo, self.mode_combo.currentData() == MODE_BOOK
            )
        self.mode_changed.emit()

    def isComplete(self) -> bool:
        return bool(self.name_edit.text().strip())

    def _clone_from_existing(self) -> None:
        path = QFileDialog.getExistingDirectory(self, t("wizard.step1.clone_browse_title"))
        if not path:
            return
        try:
            template = load_campaign(CampaignPaths(Path(path)).campaign_json)
        except (ScanAssistantError, OSError) as exc:
            message = (
                format_business_error(exc)
                if isinstance(exc, ScanAssistantError)
                else localized(exc)
            )
            QMessageBox.warning(self, t("wizard.step1.clone_failed_title"), message)
            return
        self.operator_edit.setText(template.operator)
        self.institution_edit.setText(template.institution)
        self.clone_label.setText(t("wizard.step1.clone_applied", name=template.name))
        self.template_loaded.emit(template)


class FoldersPage(QWizardPage):
    """Step 2: folders."""

    def __init__(self, identity_page: IdentityPage) -> None:
        super().__init__()
        self._identity_page = identity_page
        self.setTitle(t("wizard.step2.title"))
        self.setSubTitle(t("wizard.step2.subtitle"))

        self.parent_dir_edit = QLineEdit()
        self.parent_dir_edit.textChanged.connect(self._on_changed)
        parent_browse = QPushButton(t("wizard.browse"))
        parent_browse.clicked.connect(self._browse_parent)
        parent_row = QHBoxLayout()
        parent_row.addWidget(self.parent_dir_edit, 1)
        parent_row.addWidget(parent_browse)

        self.root_preview_label = QLabel()
        self.root_preview_label.setProperty("role", "secondary")

        self.watched_folder_edit = QLineEdit()
        self.watched_folder_edit.textChanged.connect(self._on_changed)
        watched_browse = QPushButton(t("wizard.browse"))
        watched_browse.clicked.connect(self._browse_watched)
        watched_row = QHBoxLayout()
        watched_row.addWidget(self.watched_folder_edit, 1)
        watched_row.addWidget(watched_browse)

        watched_help = QLabel(t("wizard.step2.watched_folder_help"))
        watched_help.setWordWrap(True)
        watched_help.setProperty("role", "secondary")

        form = QFormLayout()
        form.addRow(t("wizard.step2.location"), parent_row)
        form.addRow("", self.root_preview_label)
        form.addRow(t("wizard.step2.watched_folder"), watched_row)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(watched_help)
        self._proposed: tuple[str, str] = ("", "")

    def initializePage(self) -> None:
        self._propose_folders()
        self._on_changed()

    def _propose_folders(self) -> None:
        """Fills empty fields for a book; takes the proposal back for another mode."""
        edits = (self.parent_dir_edit, self.watched_folder_edit)
        if self._identity_page.mode_combo.currentData() != MODE_BOOK:
            for edit, proposed in zip(edits, self._proposed, strict=True):
                if proposed and edit.text() == proposed:
                    edit.clear()
            return
        self._proposed = safe_folders(recent_projects())
        for edit, proposed in zip(edits, self._proposed, strict=True):
            if proposed and not edit.text().strip():
                edit.setText(proposed)

    def _browse_parent(self) -> None:
        path = QFileDialog.getExistingDirectory(self, t("wizard.step2.location"))
        if path:
            self.parent_dir_edit.setText(path)

    def _browse_watched(self) -> None:
        path = QFileDialog.getExistingDirectory(self, t("wizard.step2.watched_folder"))
        if path:
            self.watched_folder_edit.setText(path)

    def _on_changed(self) -> None:
        parent = self.parent_dir_edit.text().strip()
        name = self._identity_page.name_edit.text().strip()
        if parent and name:
            self.root_preview_label.setText(
                t("wizard.step2.campaign_folder_preview", root=str(Path(parent) / name))
            )
        else:
            self.root_preview_label.setText("")
        self.completeChanged.emit()

    @property
    def root(self) -> Path:
        return (
            Path(self.parent_dir_edit.text().strip()) / self._identity_page.name_edit.text().strip()
        )

    def isComplete(self) -> bool:
        return bool(self.parent_dir_edit.text().strip()) and bool(
            self.watched_folder_edit.text().strip()
        )


class NamingPage(QWizardPage):
    """Step 3: where the names come from, a CSV list or the idno of each label."""

    PREVIEW_LIMIT = 20

    def __init__(self, *, max_name_length: int = MAX_NAME_LENGTH) -> None:
        super().__init__()
        self._max_name_length = max_name_length
        self.setTitle(t("wizard.step3.title"))
        self.setSubTitle(t("wizard.step3.subtitle"))

        self.source_combo = QComboBox()
        self.source_combo.addItem(t("naming.source_csv"), "csv")
        self.source_combo.addItem(t("naming.source_idno"), "idno")
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)

        self.csv_path_edit = QLineEdit()
        self.csv_path_edit.setReadOnly(True)
        browse = QPushButton(t("wizard.browse"))
        browse.clicked.connect(self._browse)
        path_row = QHBoxLayout()
        path_row.addWidget(self.csv_path_edit, 1)
        path_row.addWidget(browse)

        self.name_column_edit = QLineEdit("filename")
        self.name_column_edit.editingFinished.connect(self._revalidate)

        self.has_header_check = QCheckBox(t("wizard.step3.has_header"))
        self.has_header_check.setChecked(True)
        self.has_header_check.toggled.connect(self._revalidate)

        self.report_label = QLabel()
        self.report_label.setWordWrap(True)

        self.preview_table = CsvTableWidget()

        form = QFormLayout()
        form.addRow(t("wizard.step3.csv_path"), path_row)
        form.addRow(t("wizard.step3.name_column"), self.name_column_edit)
        form.addRow(self.has_header_check)

        csv_layout = QVBoxLayout()
        csv_layout.setContentsMargins(0, 0, 0, 0)
        csv_layout.addLayout(form)
        csv_layout.addWidget(self.report_label)
        csv_layout.addWidget(QLabel(t("wizard.step3.preview_label")))
        csv_layout.addWidget(self.preview_table, 1)
        self.csv_box = QWidget()
        self.csv_box.setLayout(csv_layout)

        self.idno_help_label = QLabel(t("naming.idno_help"))
        self.idno_help_label.setWordWrap(True)
        self.settings = NamingSettingsWidget(max_name_length=max_name_length)
        self.settings.load(NamingConfig(source="idno"))
        self.settings.changed.connect(self.completeChanged.emit)
        idno_layout = QVBoxLayout()
        idno_layout.setContentsMargins(0, 0, 0, 0)
        idno_layout.addWidget(self.idno_help_label)
        idno_layout.addWidget(self.settings)
        idno_layout.addStretch(1)
        self.idno_box = QWidget()
        self.idno_box.setLayout(idno_layout)
        self.idno_box.setVisible(False)

        source_form = QFormLayout()
        source_form.addRow(t("naming.source"), self.source_combo)
        self._source_form = source_form
        self._book = False
        self._source_before_book = "csv"
        layout = QVBoxLayout(self)
        layout.addLayout(source_form)
        layout.addWidget(self.csv_box, 1)
        layout.addWidget(self.idno_box, 1)

        self._imported: ImportedInventory | None = None

    @property
    def source(self) -> str:
        return str(self.source_combo.currentData())

    def set_book(self, book: bool) -> None:
        """A book campaign is named from the call number: no CSV list and no formula."""
        if book == self._book:
            return
        self._book = book
        if book:
            self._source_before_book = self.source
            self._select_source("idno")
        else:
            self._select_source(self._source_before_book)
        self._source_form.setRowVisible(self.source_combo, not book)
        self.setSubTitle(t("wizard.step3.book_subtitle" if book else "wizard.step3.subtitle"))
        self.idno_help_label.setText(t("naming.book_help" if book else "naming.idno_help"))
        self.settings.set_book(book)
        self.completeChanged.emit()

    def _select_source(self, source: str) -> None:
        self.source_combo.setCurrentIndex(self.source_combo.findData(source))

    def _on_source_changed(self, _index: int) -> None:
        by_idno = self.source == "idno"
        self.csv_box.setVisible(not by_idno)
        self.idno_box.setVisible(by_idno)
        self.completeChanged.emit()

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, t("wizard.step3.csv_browse"), "", "CSV (*.csv)")
        if path:
            self.csv_path_edit.setText(path)
            self._revalidate()

    def _revalidate(self) -> None:
        self._imported = None
        self.preview_table.setRowCount(0)
        path_text = self.csv_path_edit.text().strip()
        if not path_text:
            self.report_label.setText("")
            self.completeChanged.emit()
            return

        try:
            imported = import_csv(
                Path(path_text),
                self.name_column_edit.text().strip() or "filename",
                has_header=self.has_header_check.isChecked(),
                max_name_length=self._max_name_length,
            )
        except InvalidCsvError as exc:
            problems = exc.details.get("problems", [])
            assert isinstance(problems, list)
            lines = [t("wizard.step3.validation_errors", count=len(problems))]
            lines += [f"• {localized(p)}" for p in problems]
            self.report_label.setText("\n".join(lines))
            _set_role(self.report_label, "critical")
            self.completeChanged.emit()
            return

        self._imported = imported
        suffix = (
            t("wizard.step3.validation_warnings", count=len(imported.warnings))
            if imported.warnings
            else ""
        )
        self.report_label.setText(
            t("wizard.step3.validation_ok", rows=imported.rows_imported) + suffix
        )
        _set_role(self.report_label, "ok")
        self.preview_table.populate(
            fieldnames=imported.inventory.fieldnames,
            name_column=imported.inventory.name_column,
            rows=imported.inventory.rows,
            limit=self.PREVIEW_LIMIT,
        )
        self.completeChanged.emit()

    def isComplete(self) -> bool:
        if self.source == "idno":
            return self.settings.problem() is None
        return self._imported is not None

    def naming_config(self, base: NamingConfig) -> NamingConfig:
        """The naming section chosen on this page, on top of `base` (a cloned template's).

        A CSV choice drops any idno setting carried by the template.
        """
        if self.source == "idno":
            chosen = self.settings.naming()
            chosen.csv_column = base.csv_column
            if self._book:
                # Unused by a book: a cloned template's series settings are not kept.
                defaults = NamingConfig()
                chosen.template = defaults.template
                chosen.counter_start = defaults.counter_start
                chosen.chart_template = defaults.chart_template
            return chosen
        defaults = NamingConfig()
        base.source = "csv"
        base.csv_column = self.name_column
        base.template = defaults.template
        base.counter_start = defaults.counter_start
        base.transforms = defaults.transforms
        base.idno_pattern = defaults.idno_pattern
        base.chart_template = defaults.chart_template
        return base

    @property
    def csv_path(self) -> Path:
        return Path(self.csv_path_edit.text().strip())

    @property
    def name_column(self) -> str:
        assert self._imported is not None
        return self._imported.inventory.name_column

    @property
    def has_header(self) -> bool:
        return self.has_header_check.isChecked()

    def apply_template(self, template: Campaign) -> None:
        self.name_column_edit.setText(template.naming.csv_column)
        # Idno settings are cloned too (a CSV file never is).
        self.settings.load(template.naming)
        self._select_source(template.naming.source)


CsvPage = NamingPage  # former name of the page, kept for existing callers


class FramingPage(QWizardPage):
    """Step 4: capture and framing."""

    def __init__(self) -> None:
        super().__init__()
        self.setTitle(t("wizard.step4.title"))
        self.setSubTitle(t("wizard.step4.subtitle"))

        self.enabled_check = QCheckBox(t("wizard.step4.framing_enabled"))
        self.enabled_check.setChecked(True)

        self.orientation_combo = QComboBox()
        self.orientation_combo.addItem(t("common.horizontal"), "horizontal")
        self.orientation_combo.addItem(t("common.vertical"), "vertical")

        self.size_mode_combo = QComboBox()
        self.size_mode_combo.addItem(t("wizard.step4.size_mode_native"), "native")
        self.size_mode_combo.addItem(t("wizard.step4.size_mode_fixed"), "fixed")
        self.size_mode_combo.currentIndexChanged.connect(self._update_dimensions_enabled)

        self.width_spin = QSpinBox()
        self.width_spin.setRange(512, 20000)
        self.width_spin.setValue(6016)
        self.height_spin = QSpinBox()
        self.height_spin.setRange(512, 20000)
        self.height_spin.setValue(4016)

        self.margin_spin = DecimalSpinBox()
        self.margin_spin.setRange(0, 20)
        self.margin_spin.setSuffix(t("units.percent_suffix"))
        self.margin_spin.setValue(2.0)

        self.detection_budget_combo = QComboBox()
        for tier_s in sorted(framing_module.BUDGET_TIERS_S):
            self.detection_budget_combo.addItem(f"{tier_s:.0f} s", tier_s)
        self.detection_budget_combo.setCurrentIndex(
            self.detection_budget_combo.findData(framing_module.DEFAULT_BUDGET_S)
        )
        self.detection_budget_combo.setToolTip(t("wizard.step4.detection_budget_hint"))

        form = QFormLayout(self)
        form.addRow(self.enabled_check)
        form.addRow(t("wizard.step4.default_orientation"), self.orientation_combo)
        form.addRow(t("wizard.step4.size_mode"), self.size_mode_combo)
        form.addRow(t("wizard.step4.final_width"), self.width_spin)
        form.addRow(t("wizard.step4.final_height"), self.height_spin)
        form.addRow(t("wizard.step4.margin_pct"), self.margin_spin)
        form.addRow(t("wizard.step4.detection_budget"), self.detection_budget_combo)

        self._update_dimensions_enabled()

    def _update_dimensions_enabled(self) -> None:
        fixed = self.size_mode_combo.currentData() == "fixed"
        self.width_spin.setEnabled(fixed)
        self.height_spin.setEnabled(fixed)

    def apply_template(self, template: Campaign) -> None:
        framing = template.framing
        self.enabled_check.setChecked(framing.enabled)
        self.orientation_combo.setCurrentIndex(
            self.orientation_combo.findData(framing.default_orientation)
        )
        self.size_mode_combo.setCurrentIndex(self.size_mode_combo.findData(framing.size_mode))
        width, height = framing.final_dimensions_px
        self.width_spin.setValue(width)
        self.height_spin.setValue(height)
        self.margin_spin.setValue(framing.margin_pct)
        self.detection_budget_combo.setCurrentIndex(
            self.detection_budget_combo.findData(framing.detection_budget_s)
        )
        self._update_dimensions_enabled()


class MasterFramingPage(QWizardPage):
    """Step 4 of a `master` campaign: the square frame (replaces the framing page)."""

    def __init__(self) -> None:
        super().__init__()
        self.setTitle(t("wizard.master.title"))
        self.setSubTitle(t("wizard.master.subtitle"))
        self.square_side_spin = DecimalSpinBox()
        self.square_side_spin.setRange(20, 100)
        self.square_side_spin.setDecimals(1)
        self.square_side_spin.setSuffix(t("units.percent_suffix"))
        self.square_side_spin.setValue(MasterConfig().square_side_pct)
        self.assembly_check = QCheckBox(t("wizard.master.assembly"))
        self.assembly_check.setToolTip(t("wizard.master.assembly_tooltip"))
        self.blend_seam_check = QCheckBox(t("wizard.master.blend_seam"))
        self.blend_seam_check.setToolTip(t("wizard.master.blend_seam_tooltip"))
        self.blend_seam_check.setChecked(True)
        self.blend_seam_check.setEnabled(False)
        self.assembly_check.toggled.connect(self.blend_seam_check.setEnabled)
        form = QFormLayout(self)
        form.addRow(t("wizard.master.square_side"), self.square_side_spin)
        form.addRow("", self.assembly_check)
        form.addRow("", self.blend_seam_check)

    def initializePage(self) -> None:
        # The view is named from an idno: not offered with a CSV (the wizard comes from Qt,
        # not from an attribute, to avoid a reference cycle).
        owner = self.wizard()
        by_idno = not isinstance(owner, NewCampaignWizard) or owner.naming_page.source == "idno"
        self.assembly_check.setEnabled(by_idno)
        if not by_idno:
            self.assembly_check.setChecked(False)

    def apply_template(self, template: Campaign) -> None:
        if template.mode == MODE_MASTER:
            self.square_side_spin.setValue(template.master.square_side_pct)
            self.assembly_check.setChecked(template.master.assembly.enabled)
            self.blend_seam_check.setChecked(template.master.assembly.blend_seam)


class ExportsPage(QWizardPage):
    """Step 5: exports."""

    def __init__(self) -> None:
        super().__init__()
        self.setTitle(t("wizard.step5.title"))
        self.setSubTitle(t("wizard.step5.subtitle"))

        self.tiff_enabled = QCheckBox(t("wizard.step5.enabled"))
        self.tiff_enabled.setChecked(True)
        self.tiff_bits = QComboBox()
        self.tiff_bits.addItems(["8", "16"])
        self.tiff_bits.setCurrentText("16")
        self.tiff_compression = QComboBox()
        self.tiff_compression.addItem(t("wizard.step5.compression_none"), "none")
        self.tiff_compression.addItem(t("wizard.step5.compression_lzw"), "lzw")
        self.tiff_compression.setCurrentIndex(1)
        self.tiff_colorspace = QComboBox()
        self.tiff_colorspace.addItem(t("wizard.step5.colorspace_srgb"), "srgb")
        self.tiff_colorspace.addItem(t("wizard.step5.colorspace_gray"), "gray")

        tiff_form = QFormLayout()
        tiff_form.addRow(self.tiff_enabled)
        tiff_form.addRow(t("wizard.step5.bits"), self.tiff_bits)
        tiff_form.addRow(t("wizard.step5.compression"), self.tiff_compression)
        tiff_form.addRow(t("wizard.step5.colorspace"), self.tiff_colorspace)
        self.tiff_group = QGroupBox(t("wizard.step5.tiff_group"))
        self.tiff_group.setLayout(tiff_form)

        self.jpeg_master_enabled = QCheckBox(t("wizard.step5.enabled"))
        self.jpeg_master_enabled.setChecked(True)
        self.jpeg_master_quality = QSpinBox()
        self.jpeg_master_quality.setRange(1, 100)
        self.jpeg_master_quality.setValue(92)
        self.jpeg_master_long_edge = QSpinBox()
        self.jpeg_master_long_edge.setRange(0, 20000)
        self.jpeg_master_long_edge.setValue(0)
        self.jpeg_master_long_edge.setSpecialValueText(t("wizard.step5.long_edge_full"))

        jpeg_master_form = QFormLayout()
        jpeg_master_form.addRow(self.jpeg_master_enabled)
        jpeg_master_form.addRow(t("wizard.step5.quality"), self.jpeg_master_quality)
        jpeg_master_form.addRow(t("wizard.step5.long_edge"), self.jpeg_master_long_edge)
        self.jpeg_master_group = QGroupBox(t("wizard.step5.jpeg_master_group"))
        self.jpeg_master_group.setLayout(jpeg_master_form)

        self.jpeg_positive_enabled = QCheckBox(t("wizard.step5.enabled"))
        self.jpeg_positive_enabled.setChecked(True)
        self.jpeg_positive_quality = QSpinBox()
        self.jpeg_positive_quality.setRange(1, 100)
        self.jpeg_positive_quality.setValue(90)
        self.jpeg_positive_long_edge = QSpinBox()
        self.jpeg_positive_long_edge.setRange(0, 20000)
        self.jpeg_positive_long_edge.setValue(0)
        self.jpeg_positive_long_edge.setSpecialValueText(t("wizard.step5.long_edge_full"))
        self.jpeg_positive_flip = QCheckBox(t("wizard.step5.horizontal_flip"))
        self.jpeg_positive_flip.setChecked(True)

        jpeg_positive_form = QFormLayout()
        jpeg_positive_form.addRow(self.jpeg_positive_enabled)
        jpeg_positive_form.addRow(t("wizard.step5.quality"), self.jpeg_positive_quality)
        jpeg_positive_form.addRow(t("wizard.step5.long_edge"), self.jpeg_positive_long_edge)
        jpeg_positive_form.addRow(self.jpeg_positive_flip)
        self.jpeg_positive_group = QGroupBox(t("wizard.step5.jpeg_positive_group"))
        self.jpeg_positive_group.setLayout(jpeg_positive_form)

        layout = QVBoxLayout(self)
        layout.addWidget(self.tiff_group)
        layout.addWidget(self.jpeg_master_group)
        layout.addWidget(self.jpeg_positive_group)
        self._master_defaults = False

    def set_master(self, master: bool) -> None:
        """`master` mode: TIFF and JPEG master only, uncompressed TIFF, full-size JPEG."""
        self.jpeg_positive_group.setVisible(not master)
        self.tiff_enabled.setVisible(not master)
        self.jpeg_master_enabled.setVisible(not master)
        if master and not self._master_defaults:
            self._master_defaults = True
            self.tiff_compression.setCurrentIndex(self.tiff_compression.findData("none"))
            self.jpeg_master_long_edge.setValue(0)
        elif not master and self._master_defaults:
            self._master_defaults = False
            self.tiff_compression.setCurrentIndex(self.tiff_compression.findData("lzw"))

    def apply_template(self, template: Campaign) -> None:
        exports = template.exports
        self.tiff_enabled.setChecked(exports.tiff.enabled)
        self.tiff_bits.setCurrentText(str(exports.tiff.bits))
        self.tiff_compression.setCurrentIndex(
            self.tiff_compression.findData(exports.tiff.compression)
        )
        self.tiff_colorspace.setCurrentIndex(self.tiff_colorspace.findData(exports.tiff.colorspace))

        self.jpeg_master_enabled.setChecked(exports.jpeg_master.enabled)
        self.jpeg_master_quality.setValue(exports.jpeg_master.quality)
        self.jpeg_master_long_edge.setValue(exports.jpeg_master.long_edge_px)

        self.jpeg_positive_enabled.setChecked(exports.jpeg_positive.enabled)
        self.jpeg_positive_quality.setValue(exports.jpeg_positive.quality)
        self.jpeg_positive_long_edge.setValue(exports.jpeg_positive.long_edge_px)
        self.jpeg_positive_flip.setChecked(exports.jpeg_positive.horizontal_flip)


class MetadataPage(QWizardPage):
    """Step 6: IPTC metadata."""

    def __init__(self) -> None:
        super().__init__()
        self.setTitle(t("wizard.step6.title"))
        self.setSubTitle(t("wizard.step6.subtitle"))

        self.creator_edit = QLineEdit()
        self.institution_edit = QLineEdit()
        self.copyright_edit = QLineEdit()
        self.collection_edit = QLineEdit()
        self.keywords_edit = QLineEdit()
        self.keywords_edit.setPlaceholderText(t("wizard.step6.keywords_placeholder"))

        form = QFormLayout(self)
        form.addRow(t("wizard.step6.creator"), self.creator_edit)
        form.addRow(t("wizard.step6.institution"), self.institution_edit)
        form.addRow(t("wizard.step6.copyright"), self.copyright_edit)
        form.addRow(t("wizard.step6.collection"), self.collection_edit)
        form.addRow(t("wizard.step6.keywords"), self.keywords_edit)

    @property
    def keywords(self) -> list[str]:
        return [k.strip() for k in self.keywords_edit.text().split(",") if k.strip()]

    def apply_template(self, template: Campaign) -> None:
        iptc = template.iptc
        self.creator_edit.setText(iptc.creator)
        self.institution_edit.setText(iptc.institution)
        self.copyright_edit.setText(iptc.copyright)
        self.collection_edit.setText(iptc.collection)
        self.keywords_edit.setText(", ".join(iptc.keywords))


class SummaryPage(QWizardPage):
    """Step 7: summary → creation."""

    def __init__(self) -> None:
        super().__init__()
        self.setTitle(t("wizard.step7.title"))
        self.setSubTitle(t("wizard.step7.subtitle"))
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.summary_label)

    def _owner(self) -> NewCampaignWizard:
        """The wizard comes from Qt (`wizard()`): a Python attribute holding it would
        form a reference cycle that the garbage collector frees in a worker thread."""
        owner = self.wizard()
        assert isinstance(owner, NewCampaignWizard)
        return owner

    def initializePage(self) -> None:
        w = self._owner()
        mode_label = w.identity_page.mode_combo.currentText()
        lines = [
            f"{t('wizard.step1.name')}: {w.identity_page.name_edit.text()}",
            f"{t('wizard.step1.mode')}: {mode_label}",
            f"{t('wizard.step2.location')}: {w.folders_page.root}",
            f"{t('wizard.step2.watched_folder')}: {w.folders_page.watched_folder_edit.text()}",
        ]
        if w.mode == MODE_BOOK:
            lines.append(f"{t('naming.book_digits')}: {w.identity_page.digits()}")
        elif w.naming_page.source == "idno":
            lines.append(
                f"{t('naming.source')}: {t('naming.source_idno')}"
                f" ({w.naming_page.settings.template_edit.text().strip()})"
            )
        else:
            lines.append(f"{t('wizard.step3.csv_path')}: {w.naming_page.csv_path}")
        self.summary_label.setText("\n".join(lines))

    def validatePage(self) -> bool:
        return self._owner().create_campaign_now()


class NewCampaignWizard(QWizard):
    def __init__(
        self, parent: QWidget | None = None, *, max_name_length: int = MAX_NAME_LENGTH
    ) -> None:
        super().__init__(parent)
        self._max_name_length = max_name_length
        self.setWindowTitle(t("wizard.title"))
        self.setOption(QWizard.WizardOption.NoBackButtonOnLastPage, False)
        self.setButtonText(QWizard.WizardButton.FinishButton, t("wizard.step7.create_button"))
        self.setMinimumSize(720, 560)

        self.identity_page = IdentityPage()
        self.folders_page = FoldersPage(self.identity_page)
        self.naming_page = NamingPage(max_name_length=max_name_length)
        self.framing_page = FramingPage()
        self.master_page = MasterFramingPage()
        self.exports_page = ExportsPage()
        self.metadata_page = MetadataPage()

        self.addPage(self.identity_page)
        self._folders_page_id = self.addPage(self.folders_page)
        self._naming_page_id = self.addPage(self.naming_page)
        self._framing_page_id = self.addPage(self.framing_page)
        self._master_page_id = self.addPage(self.master_page)
        self._exports_page_id = self.addPage(self.exports_page)
        self._metadata_page_id = self.addPage(self.metadata_page)
        self._summary_page_id = self.addPage(SummaryPage())

        self.result_campaign: CreatedCampaign | None = None
        self._template: Campaign | None = None
        self.identity_page.template_loaded.connect(self._apply_template)
        self.identity_page.mode_changed.connect(self._on_mode_changed)
        self._on_mode_changed()
        # The window keeps its opening size when a page needs more room (idno settings),
        # which squeezes the page: grow it to what the current page asks for.
        self.currentIdChanged.connect(self._fit_to_page)
        self.naming_page.source_combo.currentIndexChanged.connect(self._fit_to_page)

    def _fit_to_page(self, *_args: object) -> None:
        QTimer.singleShot(0, self._grow_to_hint)

    def _grow_to_hint(self) -> None:
        self.resize(self.size().expandedTo(self.sizeHint()))

    @property
    def csv_page(self) -> NamingPage:
        """The naming page under its former name (it still holds the CSV controls)."""
        return self.naming_page

    @property
    def mode(self) -> str:
        return self.identity_page.mode_combo.currentData()

    def _on_mode_changed(self) -> None:
        self.exports_page.set_master(self.mode == MODE_MASTER)
        self.naming_page.set_book(self.mode == MODE_BOOK)

    def nextId(self) -> int:
        # Simple and book modes have no use for Framing/Exports (both stay
        # forced off, see `_build_campaign`): skipped outright rather than
        # shown disabled. Master mode swaps the framing page for the square-frame one.
        current = self.currentId()
        # A book has nothing to name (call numbers, at capture) and no export to
        # carry metadata: name and digits, folders, then the summary.
        if self.mode == MODE_BOOK and current == self._folders_page_id:
            return self._summary_page_id
        if current == self._naming_page_id:
            if self.mode == MODE_SIMPLE:
                return self._metadata_page_id
            if self.mode == MODE_MASTER:
                return self._master_page_id
        elif current in (self._framing_page_id, self._master_page_id):
            return self._exports_page_id
        return super().nextId()

    def _apply_template(self, template: Campaign) -> None:
        """ "Clone settings from…" (step 1): pre-fills every other page.

        Identity (name/description) and folders/CSV stay untouched — those
        are specific to this new campaign, never cloned.
        """
        self._template = template
        self.identity_page.mode_combo.setCurrentIndex(
            self.identity_page.mode_combo.findData(
                MODE_NEGATIVE if is_negative(template.mode) else template.mode
            )
        )
        self.naming_page.apply_template(template)
        if template.mode == MODE_BOOK:
            self.identity_page.digits_combo.setCurrentIndex(
                self.identity_page.digits_combo.findData(template.book.digits)
            )
        # A book has no framing or exports to hand over: the pages keep theirs.
        if template.mode != MODE_BOOK:
            self.framing_page.apply_template(template)
            self.exports_page.apply_template(template)
        self.master_page.apply_template(template)
        self.metadata_page.apply_template(template)

    def create_campaign_now(self) -> bool:
        campaign = self._build_campaign()
        by_idno = campaign.naming.source == "idno"
        try:
            self.result_campaign = create_campaign(
                self.folders_page.root,
                campaign,
                None if by_idno else self.naming_page.csv_path,
                has_header=self.naming_page.has_header,
                max_name_length=self._max_name_length,
            )
        except (InvalidCampaignError, InvalidCsvError) as exc:
            QMessageBox.critical(
                self, t("wizard.creation_failed_title"), format_business_error(exc)
            )
            return False
        except OSError as exc:
            message = (
                format_business_error(exc)
                if isinstance(exc, ScanAssistantError)
                else localized(exc)
            )
            QMessageBox.critical(self, t("wizard.creation_failed_title"), message)
            return False
        return True

    def _build_campaign(self) -> Campaign:
        # Starting from a deep copy of the cloned template (rather than
        # `Campaign()` defaults) also carries over fields the wizard has no
        # page for (equipment, capture options, media type…) — every field
        # a wizard page *does* cover is still overwritten below from its
        # widget, whether or not that widget was pre-filled from the
        # template, so what's on screen always wins.
        campaign = (
            copy.deepcopy(self._template) if self._template is not None else Campaign(name="")
        )
        campaign.name = self.identity_page.name_edit.text().strip()
        campaign.description = self.identity_page.description_edit.toPlainText().strip()
        campaign.operator = self.identity_page.operator_edit.text().strip()
        campaign.institution = self.identity_page.institution_edit.text().strip()

        campaign.capture.watched_folder = self.folders_page.watched_folder_edit.text().strip()

        campaign.naming = self.naming_page.naming_config(campaign.naming)

        campaign.framing.enabled = self.framing_page.enabled_check.isChecked()
        campaign.framing.default_orientation = self.framing_page.orientation_combo.currentData()
        campaign.framing.size_mode = self.framing_page.size_mode_combo.currentData()
        campaign.framing.final_dimensions_px = [
            self.framing_page.width_spin.value(),
            self.framing_page.height_spin.value(),
        ]
        campaign.framing.margin_pct = self.framing_page.margin_spin.value()
        campaign.framing.detection_budget_s = self.framing_page.detection_budget_combo.currentData()

        campaign.exports.tiff.enabled = self.exports_page.tiff_enabled.isChecked()
        campaign.exports.tiff.bits = int(self.exports_page.tiff_bits.currentText())
        campaign.exports.tiff.compression = self.exports_page.tiff_compression.currentData()
        campaign.exports.tiff.colorspace = self.exports_page.tiff_colorspace.currentData()

        campaign.exports.jpeg_master.enabled = self.exports_page.jpeg_master_enabled.isChecked()
        campaign.exports.jpeg_master.quality = self.exports_page.jpeg_master_quality.value()
        campaign.exports.jpeg_master.long_edge_px = self.exports_page.jpeg_master_long_edge.value()

        campaign.exports.jpeg_positive.enabled = self.exports_page.jpeg_positive_enabled.isChecked()
        campaign.exports.jpeg_positive.quality = self.exports_page.jpeg_positive_quality.value()
        campaign.exports.jpeg_positive.long_edge_px = (
            self.exports_page.jpeg_positive_long_edge.value()
        )
        campaign.exports.jpeg_positive.horizontal_flip = (
            self.exports_page.jpeg_positive_flip.isChecked()
        )

        campaign.iptc.creator = self.metadata_page.creator_edit.text().strip()
        campaign.iptc.institution = self.metadata_page.institution_edit.text().strip()
        campaign.iptc.copyright = self.metadata_page.copyright_edit.text().strip()
        campaign.iptc.collection = self.metadata_page.collection_edit.text().strip()
        campaign.iptc.keywords = self.metadata_page.keywords

        campaign.mode = self.mode
        if campaign.mode == MODE_BOOK:
            campaign.book.digits = self.identity_page.digits()
        if campaign.mode == MODE_MASTER:
            # Same single-source-of-truth rule as "simple" below, whatever the pages hold.
            campaign.framing.enabled = True
            campaign.framing.size_mode = "native"
            campaign.exports.tiff.enabled = True
            campaign.exports.jpeg_master.enabled = True
            campaign.exports.jpeg_positive.enabled = False
            campaign.master.square_side_pct = self.master_page.square_side_spin.value()
            campaign.master.assembly.enabled = (
                self.master_page.assembly_check.isEnabled()
                and self.master_page.assembly_check.isChecked()
            )
            campaign.master.assembly.blend_seam = self.master_page.blend_seam_check.isChecked()
            # `{idno}-000` is the assembled view's name: the chart takes another one.
            if (
                campaign.master.assembly.enabled
                and campaign.naming.chart_template == DEFAULT_CHART_TEMPLATE
            ):
                campaign.naming.chart_template = "{idno}-C"
        if campaign.mode in (MODE_SIMPLE, MODE_BOOK):
            # Forced regardless of what the (possibly skipped, possibly
            # template-inherited) Framing/Exports pages hold — `mode` is the
            # single source of truth `Campaign.validate()` checks against.
            campaign.framing.enabled = False
            campaign.exports.tiff.enabled = False
            campaign.exports.jpeg_master.enabled = False
            campaign.exports.jpeg_positive.enabled = False

        return campaign
