"""Recovery after an unclean shutdown.

Called once, right after constructing a `CaptureSession`, when
`project.lock.acquire_lock()` recovered a lock left by a dead PID
(`ProjectLock.was_stale`). Operates only through `CaptureSession`'s public
surface (state, export queue, journal) — no data of its own, everything
lives in `session.state` to stay consistent with the rest of the core.

A step, or an image, that fails is journaled and reported; the others still
run and capture starts anyway. Nothing here moves a RAW, and what a skipped
step leaves behind cannot make a later step overwrite one.
"""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

from scanassistant.core.completeness import missing_export_kinds
from scanassistant.core.ingest import INGEST_TEMP_PREFIX, KEPT_TEMP_SUFFIX
from scanassistant.core.recovery import read_journal_entries, rebuild_export_context
from scanassistant.core.session import CaptureSession
from scanassistant.i18n import msg
from scanassistant.journal.techlog import get_logger
from scanassistant.project.inventory import STATUS_COLUMN
from scanassistant.project.state import ExportQueueEntry, IgnoredFile

_T = TypeVar("_T")


@dataclass(frozen=True)
class RecoveryReport:
    """Recovery summary: 3-5 lines for the "Recovery" panel."""

    orphaned_temp_files: list[str] = field(default_factory=list)
    duplicate_leftovers: list[str] = field(default_factory=list)
    finalized_image: str | None = None
    requeued_for_regeneration: list[str] = field(default_factory=list)
    failed_steps: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (
            self.orphaned_temp_files
            or self.duplicate_leftovers
            or self.finalized_image
            or self.requeued_for_regeneration
        )

    def summary_lines(self) -> list[str]:
        """Short summary lines, e.g. "1 image to finalize, 2 exports to regen"."""
        lines: list[str] = []
        if self.finalized_image:
            lines.append(msg("msg.recovery.finalized", name=self.finalized_image))
        if self.requeued_for_regeneration:
            lines.append(msg("msg.recovery.regenerate", count=len(self.requeued_for_regeneration)))
        if self.duplicate_leftovers:
            lines.append(msg("msg.recovery.duplicates", count=len(self.duplicate_leftovers)))
        if self.orphaned_temp_files:
            lines.append(msg("msg.recovery.temp_files", count=len(self.orphaned_temp_files)))
        if not lines and not self.failed_steps:
            lines.append(msg("msg.recovery.nothing"))
        return lines


def perform_crash_recovery(session: CaptureSession) -> RecoveryReport:
    """Diagnoses and cleans up after recovering a lock left by a dead PID.

    Never raises: see `RecoveryReport.failed_steps`.
    """
    if session.book is not None:  # first: every name below must be the final one
        session.book.resume_renaming()
    failed: list[str] = []
    orphaned = _attempt(
        session, failed, "temp_files", lambda: _clean_orphaned_temp_files(session), []
    )
    _attempt(session, failed, "interrupted_ingest", session.finish_interrupted_ingest, None)
    duplicates = _attempt(
        session, failed, "duplicates", lambda: _detect_duplicate_leftovers(session), []
    )
    finalized = _attempt(
        session, failed, "image_in_review", lambda: _finalize_in_review_image(session), None
    )
    # `finalized` was just queued with an already-known context (read
    # directly from `CurrentImageState`, not from the journal): exclude it
    # from the reconstruction below, which would otherwise overwrite it
    # with a context it can't find if no FRAMING event has been logged yet
    # for this image (the normal case right after ingestion).
    already_handled = {finalized} if finalized else set()
    already_handled |= {e.assigned_name for e in session.state.held_exports}
    journal_entries = _attempt(
        session, failed, "journal", lambda: read_journal_entries(session.paths, session.fs), []
    )
    requeued = _attempt(
        session,
        failed,
        "export_queue",
        lambda: _rebuild_pending_export_queue(
            session, journal_entries, exclude=already_handled, failed=failed
        ),
        [],
    )
    already_handled |= set(requeued)
    requeued += _attempt(
        session,
        failed,
        "missing_exports",
        lambda: _requeue_incomplete_done_rows(
            session, journal_entries, exclude=already_handled, failed=failed
        ),
        [],
    )

    report = RecoveryReport(
        orphaned_temp_files=orphaned,
        duplicate_leftovers=duplicates,
        finalized_image=finalized,
        requeued_for_regeneration=requeued,
        failed_steps=failed,
    )
    details: dict[str, object] = {"report": report.summary_lines()}
    if failed:
        details["failed"] = list(failed)
    _attempt(
        session,
        failed,
        "report",
        lambda: session.journal.log("SYSTEM", "crash_recovery", details=details),
        None,
    )
    _attempt(session, failed, "state", session.persist_state, None)
    return report


def _attempt(
    session: CaptureSession,
    failed: list[str],
    step: str,
    action: Callable[[], _T],
    fallback: _T,
    *,
    image: str | None = None,
) -> _T:
    """Runs one recovery action; on failure, records it and returns `fallback`."""
    try:
        return action()
    except Exception as exc:
        if step not in failed:
            failed.append(step)
        get_logger().exception("crash recovery: %s failed (image: %s)", step, image)
        # The journal itself may be what fails (disk full): the technical log above stands.
        with contextlib.suppress(Exception):
            session.journal.log(
                "SYSTEM",
                "error",
                level="error",
                image=image,
                details={
                    "code": "E-09",
                    "action": f"crash_recovery:{step}",
                    "error": f"{type(exc).__name__}: {exc}",
                },
                result="error",
            )
        return fallback


def _clean_orphaned_temp_files(session: CaptureSession) -> list[str]:
    """Deals with the orphaned `RAW/.ingest_*` files (unverified cross-volume copy).

    Removed only while their original is there, else kept aside; the names cleared.
    """

    def temps() -> list[str]:
        return [
            p.name
            for p in session.fs.list_dir(session.paths.raw_dir)
            if p.name.startswith(INGEST_TEMP_PREFIX)
        ]

    before = temps()
    session.clear_unfinished_copies()
    kept = {
        name
        for name in before
        if session.fs.exists(
            session.paths.raw_dir / f"{name[len(INGEST_TEMP_PREFIX) :]}{KEPT_TEMP_SUFFIX}"
        )
    }
    return [name for name in before if name not in temps() and name not in kept]


def _detect_duplicate_leftovers(session: CaptureSession) -> list[str]:
    """Move completed but source not removed — crash happened in between."""
    watched = session.monitor.folder
    if not session.fs.exists(watched):
        return []
    ingested = [
        e.get("details", {})
        for e in read_journal_entries(session.paths, session.fs)
        if e.get("type") == "FILE" and e.get("action") == "ingested"
    ]
    known_ignored = {f.name for f in session.state.ignored_files}
    duplicates: list[str] = []
    for path in session.fs.list_dir(watched):
        if not path.is_file() or path.name in known_ignored:
            continue
        try:
            stat = session.fs.stat(path)
        except OSError:
            continue
        matched = any(
            details.get("from") == path.name
            and details.get("size") == stat.size
            and details.get("mtime") == stat.mtime
            for details in ingested
        )
        if not matched:
            continue
        session.state.ignored_files.append(
            IgnoredFile(name=path.name, size=stat.size, mtime=stat.mtime, reason="leftover")
        )
        session.journal.log(
            "CAPTURE", "ignored", level="warn", details={"reason": "leftover", "path": str(path)}
        )
        duplicates.append(path.name)
    return duplicates


def _finalize_in_review_image(session: CaptureSession) -> str | None:
    """IN_REVIEW at crash time, RAW present, `todo` row → validated by default.

    `validate_current()` itself now queues the export straight from
    `current.framing`/`.rotation_deg` — no positive-review override can
    exist for this image yet, since it was still `IN_REVIEW` (never
    exported once, let alone manually reviewed) when the crash happened, so
    there is nothing left for this function to build itself."""
    current = session.state.current_image
    if current is None or current.state != "IN_REVIEW":
        return None
    name = current.assigned_name
    raw_path = session.paths.raw_dir / f"{name}{current.extension}"
    if not session.fs.exists(raw_path):
        return None  # should never happen (verified ingestion); assert nothing, just be safe

    session.validate_current()
    return name


def _rebuild_pending_export_queue(
    session: CaptureSession, journal_entries: list[dict], *, exclude: set[str], failed: list[str]
) -> list[str]:
    """Non-empty `export_queue` (tasks without context) → context rebuilt and re-queued.

    `exclude`: names already re-queued with a known context by another
    recovery step (`_finalize_in_review_image`) — left untouched, otherwise
    they'd be overwritten by a journal-based reconstruction that can fail
    (journal damaged).
    """
    stale_entries = [e for e in session.export_queue.to_state_entries() if e.name not in exclude]
    rebuilt: list[str] = []
    for entry in stale_entries:
        rebuild = functools.partial(_rebuild_queued_entry, session, entry, journal_entries)
        if _attempt(session, failed, "export_queue", rebuild, False, image=entry.name):
            rebuilt.append(entry.name)
    return rebuilt


def _rebuild_queued_entry(
    session: CaptureSession, entry: ExportQueueEntry, journal_entries: list[dict]
) -> bool:
    """Re-queues `entry` with its rebuilt context; False if there is nothing to rebuild."""
    context = rebuild_export_context(
        entry.name,
        session.paths,
        session.fs,
        session.campaign.capture.extensions,
        entries=journal_entries,
        whole_if_unframed=True,
    )
    # Cancelled only once rebuilt: a failure above leaves the task queued.
    session.export_queue.cancel(entry.name)
    if context is None:
        # Nothing to rebuild: task lost, but no corruption either.
        session.journal.log(
            "METADATA",
            "missing",
            image=entry.name,
            level="warn",
            details={
                "reason": "no_export_context",
                "kinds": list(entry.tasks),
                "stage": "crash_recovery",
            },
            result="error",
        )
        return False
    session.enqueue_export_context(entry.name, entry.tasks, context)
    return True


def _requeue_incomplete_done_rows(
    session: CaptureSession, journal_entries: list[dict], *, exclude: set[str], failed: list[str]
) -> list[str]:
    """`done` row with incomplete exports → queued for regeneration."""
    current_name = (
        session.state.current_image.assigned_name if session.state.current_image else None
    )
    already_queued = {t.name for t in session.export_queue.to_state_entries()} | exclude
    requeued: list[str] = []
    for row in session.inventory.rows:
        name = row[session.inventory.name_column]
        if row.get(STATUS_COLUMN) != "done" or name == current_name or name in already_queued:
            continue
        requeue = functools.partial(_requeue_row, session, name, journal_entries)
        if _attempt(session, failed, "missing_exports", requeue, False, image=name):
            requeued.append(name)
    return requeued


def _requeue_row(session: CaptureSession, name: str, journal_entries: list[dict]) -> bool:
    """Queues the exports missing for `name`, when its context can be rebuilt."""
    missing = missing_export_kinds(session, name)
    if not missing:
        return False
    context = rebuild_export_context(
        name,
        session.paths,
        session.fs,
        session.campaign.capture.extensions,
        entries=journal_entries,
    )
    if context is None:
        return False
    session.enqueue_export_context(name, missing, context)
    return True
