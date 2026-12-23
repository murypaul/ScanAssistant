"""Statistics and completeness screen.

Standalone window (like the shortcuts help, `main_window.py`) rather than
another screen in the home/project/capture stack: "Statistics" is an
auxiliary view usable alongside the rest of the app (also accessible
outside of capture), not one of its main modes.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from scanassistant.core.completeness import (
    CompletenessGap,
    check_completeness,
    regenerate_selection,
)
from scanassistant.core.recenter import RecenterReport, store_coin_margin
from scanassistant.core.recovery import read_journal_entries
from scanassistant.core.session import CaptureSession
from scanassistant.gui.exclusions import Request
from scanassistant.gui.recenter_worker import RecenterWorker
from scanassistant.gui.widgets.decimal_input import DecimalSpinBox
from scanassistant.gui.widgets.pin_checkbox import make_pin_checkbox
from scanassistant.i18n import export_kind_label, localized, recenter_refusal, t
from scanassistant.imaging.decoders import default_decoder
from scanassistant.project.campaign import MODE_MASTER
from scanassistant.project.inventory import STATUS_COLUMN

_NAME_COLUMN = 1
_MISSING_COLUMN = 2
# Regeneration submits to a background executor (`_build_offline_session`)
# and returns immediately — this polls until the submitted backlog has
# actually drained, so the list/status can reflect real progress instead
# of refreshing once, instantly, against work that hasn't run yet.
_REGEN_POLL_INTERVAL_MS = 500


def _failed_names(report: RecenterReport, limit: int = 4) -> str:
    """` (A, B, C; see the journal)` for the images that failed, empty when none."""
    names = [o.name for o in report.outcomes if o.status == "failed"]
    if not names:
        return ""
    shown = ", ".join(names[:limit])
    if len(names) > limit:
        shown += t("statistics.recenter_more", count=len(names) - limit)
    return t("statistics.recenter_failed_list", names=shown)


class StatisticsScreen(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("statistics.title"))
        self.resize(640, 420)

        self._session: CaptureSession | None = None
        self._gaps: list[CompletenessGap] = []
        self._regenerating_names: set[str] = set()
        self._regen_total = 0
        self._regen_timer = QTimer(self)
        self._regen_timer.setInterval(_REGEN_POLL_INTERVAL_MS)
        self._regen_timer.timeout.connect(self._poll_regeneration)

        self.explanation_label = QLabel(t("statistics.explanation"))
        self.explanation_label.setProperty("role", "secondary")
        self.explanation_label.setWordWrap(True)

        self.total_label = QLabel()
        self.done_label = QLabel()
        self.remaining_label = QLabel()
        self.rejected_label = QLabel()
        self.errors_label = QLabel()
        counters_row = QHBoxLayout()
        for label in (
            self.total_label,
            self.done_label,
            self.remaining_label,
            self.rejected_label,
            self.errors_label,
        ):
            counters_row.addWidget(label)
        counters_row.addStretch(1)

        self.check_button = QPushButton(t("statistics.completeness_check"))
        self.check_button.clicked.connect(self._on_check_completeness)
        self.regenerate_button = QPushButton(t("statistics.regenerate_selection"))
        self.regenerate_button.clicked.connect(self._on_regenerate_selection)
        self.regenerate_button.setEnabled(False)
        actions_row = QHBoxLayout()
        actions_row.addWidget(self.check_button)
        actions_row.addWidget(self.regenerate_button)
        actions_row.addStretch(1)

        # `master` only: recenter every frame on its coin, then regenerate the exports.
        self._recenter_worker: RecenterWorker | None = None
        self.recenter_margin_spin = DecimalSpinBox()
        self.recenter_margin_spin.setRange(0.0, 50.0)
        self.recenter_margin_spin.setDecimals(1)
        self.recenter_margin_spin.setSingleStep(1.0)
        self.recenter_button = QPushButton(t("statistics.recenter_button"))
        self.recenter_button.clicked.connect(self._on_recenter)
        self.recenter_cancel_button = QPushButton(t("statistics.recenter_cancel"))
        self.recenter_cancel_button.clicked.connect(self._on_recenter_cancel)
        self.recenter_cancel_button.setEnabled(False)
        self.recenter_corrected_checkbox = QCheckBox(t("statistics.recenter_include_corrected"))
        # Set by the main window: why a request may not start now, `""` when it may.
        self.busy_reason: Callable[[Request], str] = lambda _request: ""
        self._recenter_widgets = [
            QLabel(t("statistics.recenter_margin")),
            self.recenter_margin_spin,
            self.recenter_corrected_checkbox,
            self.recenter_button,
            self.recenter_cancel_button,
        ]
        recenter_row = QHBoxLayout()
        for widget in self._recenter_widgets:
            recenter_row.addWidget(widget)
        recenter_row.addStretch(1)

        self.gaps_table = QTableWidget()
        self.gaps_table.setColumnCount(3)
        self.gaps_table.setHorizontalHeaderLabels(
            ["", t("statistics.column_name"), t("statistics.column_missing")]
        )
        self.gaps_table.verticalHeader().setVisible(False)
        self.gaps_table.horizontalHeader().setSectionResizeMode(
            _MISSING_COLUMN, QHeaderView.ResizeMode.Stretch
        )

        self.status_label = QLabel()
        self.status_label.setProperty("role", "secondary")
        self.status_label.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.addWidget(make_pin_checkbox(self))
        layout.addWidget(self.explanation_label)
        layout.addLayout(counters_row)
        layout.addLayout(actions_row)
        layout.addLayout(recenter_row)
        layout.addWidget(self.gaps_table, 1)
        layout.addWidget(self.status_label)

    def load(self, session: CaptureSession) -> None:
        """Reloads counters for a campaign (safe to call again on every open)."""
        self._regen_timer.stop()
        self._regenerating_names = set()
        self._session = session
        self._gaps = []
        self.gaps_table.setRowCount(0)
        self.check_button.setEnabled(True)
        self.regenerate_button.setEnabled(False)
        self.status_label.setText("")
        master = session.campaign.mode == MODE_MASTER
        for widget in self._recenter_widgets:
            widget.setVisible(master)
        self.recenter_margin_spin.setValue(session.campaign.master.coin_margin_pct)
        self.recenter_corrected_checkbox.setChecked(False)
        self._refresh_counters()

    def _refresh_counters(self) -> None:
        session = self._session
        if session is None:
            return
        rows = session.inventory.rows
        total = len(rows)
        done = sum(1 for row in rows if row.get(STATUS_COLUMN) == "done")
        remaining = total - done
        rejected = sum(
            1
            for entry in read_journal_entries(session.paths, session.fs)
            if entry.get("type") == "REJECT" and entry.get("action") == "rejected"
        )
        errors = len(session.state.error_images)

        self.total_label.setText(t("statistics.total", count=total))
        self.done_label.setText(t("statistics.done", count=done))
        self.remaining_label.setText(t("statistics.remaining", count=remaining))
        self.rejected_label.setText(t("statistics.rejected", count=rejected))
        self.errors_label.setText(t("statistics.errors", count=errors))

    def _on_check_completeness(self) -> None:
        session = self._session
        if session is None:
            self.status_label.setText(t("statistics.unavailable"))
            return
        self._refresh_counters()
        self._gaps = check_completeness(session)
        self._populate_gaps()

    def _populate_gaps(self) -> None:
        self._populate_gaps_table()
        self.regenerate_button.setEnabled(any(not gap.raw_missing for gap in self._gaps))
        self.status_label.setText("" if self._gaps else t("statistics.no_gaps"))

    def _populate_gaps_table(self) -> None:
        """Fills the table from `self._gaps` only — never touches
        `status_label`/`regenerate_button`, which `_poll_regeneration` is
        driving to a different message while a regeneration is running."""
        self.gaps_table.setRowCount(len(self._gaps))
        for row, gap in enumerate(self._gaps):
            checkbox = QCheckBox()
            checkbox.setChecked(not gap.raw_missing)  # nothing to regenerate without a RAW
            checkbox.setEnabled(not gap.raw_missing)
            self.gaps_table.setCellWidget(row, 0, checkbox)
            self.gaps_table.setItem(row, _NAME_COLUMN, QTableWidgetItem(gap.name))
            missing_text = (
                t("statistics.raw_missing")
                if gap.raw_missing
                else ", ".join(export_kind_label(k) for k in gap.missing_kinds)
            )
            self.gaps_table.setItem(row, _MISSING_COLUMN, QTableWidgetItem(missing_text))

    def _on_regenerate_selection(self) -> None:
        session = self._session
        if session is None:
            return
        selected = [
            gap.name
            for row, gap in enumerate(self._gaps)
            if not gap.raw_missing and self._is_row_checked(row)
        ]
        if not selected:
            return
        if reason := self.busy_reason(Request.REGENERATE):
            self.status_label.setText(reason)
            return
        # `regenerate_selection` only *submits* to the background executor
        # (`_build_offline_session`) and returns immediately — the actual
        # renders can take anywhere from a few seconds to over a minute
        # each. Without polling, re-checking completeness right away would
        # just show the exact same gaps, with nothing on screen to tell the
        # operator anything had even started.
        regenerate_selection(session, selected)
        self._regenerating_names = set(selected)
        self._regen_total = len(selected)
        self.check_button.setEnabled(False)
        self.regenerate_button.setEnabled(False)
        self.status_label.setText(
            t("statistics.regenerating", remaining=self._regen_total, total=self._regen_total)
        )
        self._regen_timer.start()

    def _poll_regeneration(self) -> None:
        session = self._session
        if session is None:
            self._regen_timer.stop()
            return
        session.collect_export_progress()
        self._gaps = check_completeness(session)
        self._populate_gaps_table()
        self._refresh_counters()
        remaining = sum(1 for gap in self._gaps if gap.name in self._regenerating_names)
        queue_drained = len(session.export_queue) == 0
        if remaining == 0 or queue_drained:
            self._regen_timer.stop()
            self._regenerating_names = set()
            self.check_button.setEnabled(True)
            self.regenerate_button.setEnabled(any(not gap.raw_missing for gap in self._gaps))
            if remaining == 0:
                self.status_label.setText(t("statistics.regeneration_complete"))
            else:
                self.status_label.setText(
                    t(
                        "statistics.regeneration_stopped_with_gaps_left",
                        remaining=remaining,
                        total=self._regen_total,
                    )
                )
            return
        self.status_label.setText(
            t("statistics.regenerating", remaining=remaining, total=self._regen_total)
        )

    # --- recentering (master) ----------------------------------------------------

    def is_recentering(self) -> bool:
        """True while a recentering runs: a capture must not start meanwhile."""
        return self._recenter_worker is not None

    def stop_recentering(self) -> None:
        """Ends the run after the image under way (quitting)."""
        self._on_recenter_cancel()

    def _on_recenter(self) -> None:
        session = self._session
        if session is None or self._recenter_worker is not None:
            return
        if reason := self.busy_reason(Request.RECENTER):
            self.status_label.setText(reason)
            return
        margin = self.recenter_margin_spin.value()
        try:
            store_coin_margin(session, margin)
        except OSError as exc:
            self.status_label.setText(t("statistics.recenter_failed", error=localized(exc)))
            return
        worker = RecenterWorker(
            session,
            default_decoder(),
            margin,
            recenter_corrected=self.recenter_corrected_checkbox.isChecked(),
        )
        worker.progressed.connect(self._on_recenter_progress)
        worker.completed.connect(self._on_recenter_done)
        worker.refused.connect(self._on_recenter_refused)
        worker.failed.connect(self._on_recenter_failed)
        worker.finished.connect(self._on_recenter_finished)
        self._recenter_worker = worker
        self._set_recenter_running(True)
        self.status_label.setText(t("statistics.recenter_running", done=0, total="?", name=""))
        worker.start()

    def _set_recenter_running(self, running: bool) -> None:
        self.recenter_button.setEnabled(not running)
        self.recenter_margin_spin.setEnabled(not running)
        self.recenter_corrected_checkbox.setEnabled(not running)
        self.recenter_cancel_button.setEnabled(running)
        self.check_button.setEnabled(not running)
        self.regenerate_button.setEnabled(
            not running and any(not g.raw_missing for g in self._gaps)
        )

    def _on_recenter_cancel(self) -> None:
        if self._recenter_worker is not None:
            self._recenter_worker.cancel()
            self.recenter_cancel_button.setEnabled(False)

    def _on_recenter_progress(self, done: int, total: int, name: str) -> None:
        self.status_label.setText(
            t("statistics.recenter_running", done=done, total=total, name=name)
        )

    def _on_recenter_done(self, report: RecenterReport) -> None:
        if report.cancelled:
            self.status_label.setText(
                t(
                    "statistics.recenter_cancelled",
                    done=len(report.outcomes),
                    total=report.total,
                )
            )
        else:
            self.status_label.setText(
                t(
                    "statistics.recenter_done",
                    changed=report.count("recentered") + report.count("resized"),
                    total=report.total,
                    assemblies=report.assemblies,
                    seconds=round(report.seconds),
                    kept=report.count("kept"),
                    corrected=report.count("corrected"),
                    failed=report.count("failed"),
                    names=_failed_names(report),
                )
            )

    def _on_recenter_refused(self, reason: str) -> None:
        self.status_label.setText(recenter_refusal(reason))

    def _on_recenter_failed(self, error: str) -> None:
        self.status_label.setText(t("statistics.recenter_failed", error=error))

    def _on_recenter_finished(self) -> None:
        self._recenter_worker = None
        self._set_recenter_running(False)
        self._refresh_counters()

    def _is_row_checked(self, row: int) -> bool:
        checkbox = self.gaps_table.cellWidget(row, 0)
        return isinstance(checkbox, QCheckBox) and checkbox.isChecked()
