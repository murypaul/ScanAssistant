"""Window of "Export results…": destination, folders, progress and outcome."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from scanassistant.gui.campaign_copy_worker import (
    CampaignCopyWorker,
    CopyPreview,
    CopyPreviewWorker,
)
from scanassistant.gui.widgets.pin_checkbox import make_pin_checkbox
from scanassistant.i18n import copy_refusal, localize_size, t
from scanassistant.journal.journal import Journal
from scanassistant.project.campaign_copy import (
    GROUPS,
    RESULT_GROUPS,
    CopyPlan,
    CopyProgress,
    CopyReport,
    format_duration,
    format_size,
    printable,
)

_BAR_STEPS = 1000
_STATUS_ROLES = {
    "complete": "ok",
    "source_empty": "warning",
    "cancelled": "warning",
    "incomplete": "critical",
}


def _set_role(label: QLabel, role: str) -> None:
    label.setProperty("role", role)
    label.style().unpolish(label)
    label.style().polish(label)


class CampaignCopyScreen(QWidget):
    settings_changed = Signal(str, list)  # destination, ticked groups

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("copy.title"))
        self.resize(760, 720)

        self._source: Path | None = None
        self._journal: Journal | None = None
        self._blocked_reason: Callable[[], str | None] = lambda: None
        self._worker: CampaignCopyWorker | None = None
        self._preview_number = 0  # only the latest preflight is shown
        self._scanning = False

        self.campaign_label = QLabel()

        self.destination_edit = QLineEdit()
        self.destination_edit.textChanged.connect(lambda _text: self._update_start_button())
        self.destination_edit.editingFinished.connect(self._refresh_preview)
        self.browse_button = QPushButton(t("copy.browse"))
        self.browse_button.clicked.connect(self._on_browse)
        destination_row = QHBoxLayout()
        destination_row.addWidget(self.destination_edit, 1)
        destination_row.addWidget(self.browse_button)

        self.group_checks: dict[str, QCheckBox] = {}
        for group in GROUPS:
            check = QCheckBox(t(f"copy.group.{group}"))
            check.toggled.connect(lambda _checked: self._refresh_preview())
            self.group_checks[group] = check

        self.target_label = QLabel()
        self.target_label.setProperty("role", "secondary")
        self.space_label = QLabel()
        self.warning_label = QLabel()
        self.warning_label.setProperty("role", "warning")

        self.start_button = QPushButton(t("copy.start"))
        self.start_button.setProperty("role", "primary-action")
        self.start_button.clicked.connect(self._on_start)
        self.cancel_button = QPushButton(t("copy.cancel"))
        self.cancel_button.clicked.connect(self._on_cancel)
        self.cancel_button.setEnabled(False)
        buttons_row = QHBoxLayout()
        buttons_row.addWidget(self.start_button)
        buttons_row.addWidget(self.cancel_button)
        buttons_row.addStretch(1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, _BAR_STEPS)
        self.progress_label = QLabel()
        self.speed_label = QLabel()
        self.current_label = QLabel()
        self.current_label.setProperty("role", "secondary")

        self.status_label = QLabel()
        self.summary_label = QLabel()
        self.report_view = QPlainTextEdit()
        self.report_view.setReadOnly(True)

        for label in (
            self.campaign_label,
            self.target_label,
            self.space_label,
            self.warning_label,
            self.current_label,
            self.status_label,
            self.summary_label,
        ):
            label.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.addWidget(make_pin_checkbox(self))
        layout.addWidget(self.campaign_label)
        layout.addWidget(QLabel(t("copy.destination")))
        layout.addLayout(destination_row)
        for section, groups in (
            ("results", RESULT_GROUPS),
            ("backup", [g for g in GROUPS if g not in RESULT_GROUPS]),
        ):
            layout.addWidget(QLabel(t(f"copy.section_{section}")))
            for group in groups:
                layout.addWidget(self.group_checks[group])
        layout.addWidget(self.target_label)
        layout.addWidget(self.space_label)
        layout.addWidget(self.warning_label)
        layout.addLayout(buttons_row)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.progress_label)
        layout.addWidget(self.speed_label)
        layout.addWidget(self.current_label)
        layout.addWidget(self.status_label)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.report_view, 1)
        layout.addStretch(0)
        self._show_outcome(False)
        self._show_progress(False)

    # --- state ---------------------------------------------------------------

    def is_copying(self) -> bool:
        return self._worker is not None

    def selected_groups(self) -> list[str]:
        return [g for g, check in self.group_checks.items() if check.isChecked()]

    def load(
        self,
        source: Path,
        journal: Journal | None,
        destination: str,
        groups: Sequence[str],
        blocked_reason: Callable[[], str | None],
    ) -> None:
        """Shows the panel for a campaign. A running copy is left on screen as it is."""
        self._blocked_reason = blocked_reason
        if self.is_copying():
            return
        self._source = source
        self._journal = journal
        self.campaign_label.setText(t("copy.campaign", name=printable(source.name)))
        ticked = set(groups) & set(GROUPS) or set(RESULT_GROUPS)
        for group, check in self.group_checks.items():
            check.blockSignals(True)
            check.setChecked(group in ticked)
            check.blockSignals(False)
            check.setText(t(f"copy.group.{group}"))
        self.destination_edit.setText(destination)
        self._show_outcome(False)
        self._show_progress(False)
        self._refresh_preview(with_sizes=True)

    # --- preflight -------------------------------------------------------------

    def is_scanning(self) -> bool:
        return self._scanning

    def _update_start_button(self) -> None:
        self.start_button.setEnabled(
            not self.is_copying()
            and bool(self.destination_edit.text().strip())
            and bool(self.selected_groups())
        )

    def _refresh_preview(self, *, with_sizes: bool = False) -> None:
        self._update_start_button()
        if self._source is None or self.is_copying():
            return
        self._preview_number += 1
        self.target_label.setText("")
        self.space_label.setText("")
        self.warning_label.setText("")
        destination = self.destination_edit.text().strip()
        if not destination:
            self.warning_label.setText(t("copy.choose_destination"))
        self._scanning = bool(destination) or with_sizes
        if not self._scanning:
            return
        self.space_label.setText(t("copy.preparing"))
        worker = CopyPreviewWorker(
            self._preview_number, self._source, destination, self.selected_groups(), with_sizes
        )
        worker.completed.connect(self._on_preview)
        worker.start()

    def _on_preview(self, number: int, preview: CopyPreview) -> None:
        if preview.source != self._source:
            return
        for group, (count, size) in preview.sizes.items():
            self.group_checks[group].setText(
                t(
                    "copy.group_size",
                    label=t(f"copy.group.{group}"),
                    count=count,
                    size=localize_size(format_size(size)),
                )
            )
        if number != self._preview_number or self.is_copying():
            return  # answered too late: the selection or the destination has changed
        self._scanning = False
        self.space_label.setText("")
        if preview.refusal is not None:
            self.warning_label.setText(self._refusal_text(*preview.refusal))
        elif preview.error:
            self.warning_label.setText(
                t("copy.refused.dest_not_writable", error=printable(preview.error))
            )
        elif preview.plan is not None:
            self._show_plan(preview.plan)

    def _show_plan(self, plan: CopyPlan) -> None:
        self.target_label.setText(t("copy.target", path=printable(str(plan.dest))))
        self.space_label.setText(
            t(
                "copy.space",
                needed=localize_size(format_size(plan.needed_bytes)),
                free=localize_size(format_size(plan.free_bytes)),
            )
        )
        warnings = []
        if not plan.has_enough_space:
            warnings.append(
                self._refusal_text(
                    "no_space", {"needed": plan.needed_bytes, "free": plan.free_bytes}
                )
            )
            self.start_button.setEnabled(False)
        for key, issues in (
            ("copy.not_allowed", plan.not_allowed),
            ("copy.unreadable", plan.unreadable),
        ):
            if issues:
                warnings.append(t(key, count=len(issues), first=printable(issues[0].rel)))
        self.warning_label.setText("\n".join(warnings))

    @staticmethod
    def _refusal_text(reason: str, details: dict[str, object]) -> str:
        sized = {
            k: localize_size(format_size(v)) if isinstance(v, int) else v
            for k, v in details.items()
        }
        return copy_refusal(reason, sized)

    def _on_browse(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, t("copy.destination"), self.destination_edit.text()
        )
        if path:
            self.destination_edit.setText(path)
            self._refresh_preview()

    # --- copy ------------------------------------------------------------------

    def _on_start(self) -> None:
        if self._source is None or self.is_copying():
            return
        blocked = self._blocked_reason()
        if blocked:
            self.warning_label.setText(blocked)
            return
        destination = self.destination_edit.text().strip()
        groups = self.selected_groups()
        if not destination or not groups:
            return
        self.settings_changed.emit(destination, groups)
        self.warning_label.setText("")
        if self._scanning:  # the copy lists the files itself: drop the pending preflight
            self._preview_number += 1
            self._scanning = False
            self.space_label.setText("")
        worker = CampaignCopyWorker(
            self._source, Path(destination), groups, self._journal, parent=None
        )
        worker.progressed.connect(self._on_progress)
        worker.completed.connect(self._on_completed)
        worker.refused.connect(self._on_refused)
        worker.failed.connect(self._on_failed)
        self._worker = worker
        self._set_running(True)
        self._show_outcome(False)
        self._show_progress(True)
        self.progress_bar.setValue(0)
        self.progress_label.setText(t("copy.preparing"))
        self.speed_label.setText("")
        self.current_label.setText("")
        worker.start()

    def _on_cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self.cancel_button.setEnabled(False)
            self.speed_label.setText(t("copy.cancelling"))

    def _set_running(self, running: bool) -> None:
        for widget in (self.destination_edit, self.browse_button, *self.group_checks.values()):
            widget.setEnabled(not running)
        self.cancel_button.setEnabled(running)
        self._update_start_button()

    def _show_progress(self, visible: bool) -> None:
        for widget in (
            self.progress_bar,
            self.progress_label,
            self.speed_label,
            self.current_label,
        ):
            widget.setVisible(visible)

    def _show_outcome(self, visible: bool) -> None:
        for widget in (self.status_label, self.summary_label, self.report_view):
            widget.setVisible(visible)

    def _on_progress(self, progress: CopyProgress) -> None:
        if self._worker is None:
            return
        if progress.bytes_total:
            self.progress_bar.setValue(_BAR_STEPS * progress.bytes_done // progress.bytes_total)
        self.progress_label.setText(
            t(
                "copy.progress",
                done=progress.files_done,
                total=progress.files_total,
                bytes_done=localize_size(format_size(progress.bytes_done)),
                bytes_total=localize_size(format_size(progress.bytes_total)),
            )
        )
        if self.cancel_button.isEnabled():
            if progress.bytes_per_s is None or progress.eta_s is None:
                self.speed_label.setText(t("copy.speed_pending"))
            else:
                self.speed_label.setText(
                    t(
                        "copy.speed",
                        rate=localize_size(format_size(progress.bytes_per_s)),
                        eta=format_duration(progress.eta_s),
                    )
                )
        self.current_label.setText(progress.current)

    def _on_completed(self, report: CopyReport) -> None:
        self._worker = None
        self._set_running(False)
        if not report.cancelled:
            self.progress_bar.setValue(_BAR_STEPS)
        self.speed_label.setVisible(False)
        self.current_label.setVisible(False)
        self.status_label.setText(t(f"copy.status.{report.status}"))
        _set_role(self.status_label, _STATUS_ROLES[report.status])
        summary = [t("copy.summary", verified=report.verified, total=report.files_total)]
        if report.report_path is not None:
            summary.append(t("copy.summary_report", path=printable(str(report.report_path))))
        else:
            summary.append(t("copy.summary_no_report", error=report.report_error))
        if "raw" not in report.groups:
            summary.append(t("copy.summary_no_raw"))
        if report.status in ("cancelled", "incomplete"):
            summary.append(t("copy.summary_resume"))
        self.summary_label.setText("\n".join(summary))
        self.report_view.setPlainText(report.text())
        self._show_outcome(True)

    def _end_without_report(self, message: str) -> None:
        self._worker = None
        self._set_running(False)
        self._show_progress(False)
        self.warning_label.setText(message)

    def _on_refused(self, reason: str, details: object) -> None:
        self._end_without_report(self._refusal_text(reason, dict(details)))  # type: ignore[call-overload]

    def _on_failed(self, error: str) -> None:
        self._end_without_report(t("copy.failed", error=printable(error)))
