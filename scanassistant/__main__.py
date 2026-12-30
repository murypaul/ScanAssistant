"""Entry point for `python -m scanassistant`.

Two headless subcommands drive a campaign without the GUI:

- `create-campaign`: creates a campaign from a CSV (minimal, wizard-free
  equivalent of the graphical flow).
- `capture`: opens a campaign and runs `core.session.CaptureSession`
  until the CSV is exhausted (or Ctrl+C), with the real export pipeline
  (`core.export_runner.MasterExportRunner`).
- `copy`: copies a campaign to a disk and verifies every file
  (`project.campaign_copy`).

Launching the GUI also goes through this entry point.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path

from scanassistant import __version__
from scanassistant.config import load_config, peek_language
from scanassistant.core.crash_recovery import perform_crash_recovery
from scanassistant.core.events import (
    CriticalError,
    ImageIngested,
    ImageRejected,
    ImageStateChanged,
    NameConflictDetected,
    StabilizationTimedOut,
)
from scanassistant.core.events import Warning as WarningEvent
from scanassistant.core.recenter import (
    RecenterRefused,
    check_can_recenter,
    recenter_campaign,
    store_coin_margin,
)
from scanassistant.core.session import SessionEvent
from scanassistant.core.session_factory import (
    SessionSettings,
    build_export_runner,
    build_session,
)
from scanassistant.i18n import (
    apply_language,
    copy_refusal,
    localize_size,
    localized,
    recenter_refusal,
    t,
)
from scanassistant.imaging.decoders import default_decoder
from scanassistant.journal import techlog
from scanassistant.journal.journal import Journal
from scanassistant.project.campaign import (
    Campaign,
    OpenedCampaign,
    create_campaign,
    open_campaign,
    resume_inventory,
)
from scanassistant.project.campaign_copy import (
    DEFAULT_GROUPS,
    GROUPS,
    CopyProgress,
    CopyRefused,
    format_duration,
    format_size,
    plan_copy,
    printable,
    run_copy,
)
from scanassistant.project.errors import InvalidCsvError, ScanAssistantError
from scanassistant.project.inventory import NAME_ALIASES
from scanassistant.project.layout import CampaignPaths
from scanassistant.project.lock import ProjectLock, acquire_lock, live_holder, log_foreign_lock
from scanassistant.utils import exitcode
from scanassistant.utils.atomic import atomic_write_bytes
from scanassistant.watcher.stability import poll_interval_s


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scanassistant", description=t("cli.description"))
    parser.add_argument("--version", action="store_true", help=t("cli.version_help"))
    parser.add_argument("--debug", action="store_true", help=t("cli.debug_help"))

    subparsers = parser.add_subparsers(dest="command")

    create = subparsers.add_parser("create-campaign", help=t("cli.create_campaign_help"))
    create.add_argument("--root", required=True, type=Path)
    create.add_argument("--name", required=True)
    create.add_argument("--csv", required=True, type=Path)
    create.add_argument("--watched-folder", required=True, type=Path)
    create.add_argument("--extensions", default=".nef", help="Comma-separated list, e.g. .nef,.cr2")
    create.add_argument("--no-verify-checksum", action="store_true")
    create.add_argument("--no-header", action="store_true", help=t("cli.no_header_help"))

    capture = subparsers.add_parser("capture", help=t("cli.capture_help"))
    capture.add_argument("--project", required=True, type=Path)
    capture.add_argument("--watched-folder", type=Path, default=None)
    capture.add_argument("--poll-interval", type=float, default=None)

    recenter = subparsers.add_parser("recenter", help=t("cli.recenter_help"))
    recenter.add_argument("--project", required=True, type=Path)
    recenter.add_argument(
        "--margin-pct",
        type=float,
        default=None,
        help=t("cli.recenter_margin_help"),
    )
    recenter.add_argument("--force", action="store_true", help=t("cli.recenter_force_help"))
    recenter.add_argument(
        "--include-corrected", action="store_true", help=t("cli.recenter_include_corrected_help")
    )

    copy = subparsers.add_parser("copy", help=t("cli.copy_help"))
    copy.add_argument("--project", required=True, type=Path)
    copy.add_argument("--dest", required=True, type=Path, help=t("cli.copy_dest_help"))
    copy.add_argument(
        "--only",
        default=None,
        help=t("cli.copy_only_help", groups=", ".join(GROUPS), default=",".join(DEFAULT_GROUPS)),
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    apply_language(peek_language())
    with contextlib.suppress(AttributeError, ValueError, OSError):
        # A console that cannot write an accent gets "?", never a crash.
        sys.stdout.reconfigure(errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.version:
        print(t("app.version_line", version=__version__))
        return 0

    log_path = techlog.setup_logging(debug=args.debug)
    techlog.enable_faulthandler(log_path.parent)
    techlog.install_excepthook()
    logger = techlog.get_logger()
    logger.info("SYSTEM/started version=%s", __version__)
    techlog.raise_open_files_limit()
    if args.command != "create-campaign":
        techlog.start_descriptor_monitor()

    if args.command == "create-campaign":
        return _run_create_campaign(args)
    if args.command == "capture":
        return _run_capture(args)
    if args.command == "recenter":
        return _run_recenter(args)
    if args.command == "copy":
        return _run_copy(args)

    from scanassistant.gui.app import run_gui

    return run_gui()


def _name_column_not_found(exc: ScanAssistantError) -> bool:
    """Whether a CSV was refused for lack of a name column, not for what its rows hold."""
    if not isinstance(exc, InvalidCsvError):
        return False
    problems = exc.details.get("problems", [])
    return any(getattr(p, "key", "") == "msg.csv.no_name_column" for p in problems)


def _run_create_campaign(args: argparse.Namespace) -> int:
    campaign = Campaign(name=args.name)
    campaign.capture.watched_folder = str(args.watched_folder)
    campaign.capture.extensions = [e.strip() for e in args.extensions.split(",") if e.strip()]
    campaign.capture.verify_checksum = not args.no_verify_checksum

    requested = campaign.naming.csv_column
    try:
        created = create_campaign(args.root, campaign, args.csv, has_header=not args.no_header)
    except ScanAssistantError as exc:
        print(t("cli.create_campaign_failed", error=str(exc)))
        if not args.no_header and _name_column_not_found(exc):
            print(t("cli.create_campaign_no_header_hint"))
        return 1

    print(t("cli.create_campaign_done", root=str(args.root)))
    # A lone column is taken as the names whatever its title: from a file without a title
    # line, its first name has just become that title. The command has no preview to show it.
    column = created.inventory.name_column
    if column.lower() not in (requested.lower(), *NAME_ALIASES):
        print(t("cli.create_campaign_title_taken", column=column))
    return 0


def _run_copy(args: argparse.Namespace) -> int:
    groups = DEFAULT_GROUPS
    if args.only is not None:
        groups = tuple(n.strip().lower() for n in args.only.split(",") if n.strip())
        unknown = [n for n in groups if n not in GROUPS]
        if unknown:
            _say(t("cli.copy_unknown_group", name=", ".join(unknown)))
            return 1

    interrupted = threading.Event()
    previous: dict[int, object] = {}
    # SIGHUP (closed terminal) does not exist on Windows; an ignored one (nohup) stays so.
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        number = getattr(signal, name, None)
        if number is not None and signal.getsignal(number) != signal.SIG_IGN:
            previous[number] = signal.signal(number, lambda *_: interrupted.set())
    try:
        return _locked_copy(args, groups, interrupted)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _say(text: str) -> None:
    """Prints unless standard output is gone: a closed terminal or pipe must not stop a copy."""
    try:
        print(printable(text), flush=True)
    except (OSError, ValueError):
        with contextlib.suppress(OSError, ValueError):
            # So that the final flush of the interpreter does not fail either.
            null = os.open(os.devnull, os.O_WRONLY)
            os.dup2(null, sys.stdout.fileno())
            os.close(null)


def _locked_copy(
    args: argparse.Namespace, groups: tuple[str, ...], interrupted: threading.Event
) -> int:
    paths = CampaignPaths(args.project.absolute())
    lock: ProjectLock | None = None
    stale: bytes | None = None
    if paths.campaign_json.is_file():
        holder = live_holder(paths.lock_file)
        if holder is not None:
            _say(t("cli.copy_in_use", pid=holder.pid))
            return 1
        try:
            if paths.lock_file.exists():
                stale = paths.lock_file.read_bytes()
            lock = acquire_lock(paths.lock_file)
        except ScanAssistantError as exc:
            _say(t("cli.capture_open_failed", error=str(exc)))
            return 1
        except (OSError, ValueError, KeyError, TypeError):
            # Read-only source or unreadable lock file: copy without touching it.
            techlog.get_logger().warning("copy: campaign lock not taken", exc_info=True)
    try:
        return _report_copy(args, paths, groups, interrupted, lock)
    finally:
        if lock is not None:
            try:
                if stale is None:
                    lock.release()
                else:
                    # A stale lock is what triggers crash recovery at the next
                    # opening, which a copy does not do: put it back.
                    atomic_write_bytes(paths.lock_file, stale)
            except OSError:
                techlog.get_logger().exception("copy: campaign lock not released")


def _report_copy(
    args: argparse.Namespace,
    paths: CampaignPaths,
    groups: tuple[str, ...],
    interrupted: threading.Event,
    lock: ProjectLock | None,
) -> int:
    last_line = time.monotonic()

    def _progress(progress: CopyProgress) -> None:
        nonlocal last_line
        if time.monotonic() - last_line < 5:
            return
        last_line = time.monotonic()
        speed = t("copy.speed_pending")
        if progress.bytes_per_s is not None and progress.eta_s is not None:
            speed = t(
                "copy.speed",
                rate=localize_size(format_size(progress.bytes_per_s)),
                eta=format_duration(progress.eta_s),
            )
        _say(
            t(
                "cli.copy_progress",
                done=progress.files_done,
                total=progress.files_total,
                bytes_done=localize_size(format_size(progress.bytes_done)),
                bytes_total=localize_size(format_size(progress.bytes_total)),
                speed=speed,
            )
        )

    try:
        plan = plan_copy(paths.root, args.dest.absolute(), groups)
        try:
            journal: Journal | None = Journal(paths.logs_dir)
            if lock is not None:
                log_foreign_lock(journal, lock)
        except OSError:
            journal = None
        report = run_copy(plan, journal=journal, progress=_progress, cancelled=interrupted.is_set)
    except CopyRefused as exc:
        details = {
            k: localize_size(format_size(v)) if isinstance(v, int) else v
            for k, v in exc.details.items()
        }
        _say(t("cli.copy_refused", reason=copy_refusal(exc.reason, details)))
        return 1

    _say(report.text())
    if report.report_path is not None:
        _say(t("copy.summary_report", path=report.report_path))
    else:
        _say(t("copy.summary_no_report", error=report.report_error))
    return report.exit_code


def _run_capture(args: argparse.Namespace) -> int:
    try:
        opened = open_campaign(args.project)
    except (ScanAssistantError, OSError) as exc:
        print(t("cli.capture_open_failed", error=str(exc)))
        return 1
    if opened.state_rebuilt:
        print(t("project.state_rebuilt", name=opened.state_rebuilt))

    try:
        lock = acquire_lock(opened.paths.lock_file)
    except ScanAssistantError as exc:
        print(t("cli.capture_open_failed", error=str(exc)))
        return 1

    try:
        return _drive_capture(args, opened, lock=lock)
    finally:
        lock.release()


def _restore_unwritten(opened: OpenedCampaign) -> None:
    restored = resume_inventory(opened.campaign, opened.inventory, opened.state, opened.paths)
    if restored.missing:
        print(t("project.unwritten_missing", names=", ".join(restored.missing)), file=sys.stderr)
    if restored.unconfirmed:
        names = ", ".join(restored.unconfirmed)
        print(t("project.unwritten_no_image", names=names), file=sys.stderr)
    if restored.not_saved:
        print(t("project.unwritten_not_saved"), file=sys.stderr)


def _drive_capture(args: argparse.Namespace, opened: OpenedCampaign, *, lock: ProjectLock) -> int:
    _restore_unwritten(opened)
    watched_folder = args.watched_folder or (
        Path(opened.campaign.capture.watched_folder)
        if opened.campaign.capture.watched_folder
        else None
    )
    if watched_folder is None:
        print(t("cli.capture_missing_watched_folder"))
        return 1

    journal = Journal(opened.paths.logs_dir)
    settings = SessionSettings.from_config(load_config())
    # Exports done in this thread.
    session = build_session(
        campaign=opened.campaign,
        state=opened.state,
        inventory=opened.inventory,
        paths=opened.paths,
        journal=journal,
        watched_folder=watched_folder,
        export_runner=build_export_runner(
            campaign=opened.campaign,
            paths=opened.paths,
            journal=journal,
            decoder=default_decoder(),
            exiftool_executable=settings.exiftool_executable,
        ),
        settings=settings,
    )
    log_foreign_lock(journal, lock)
    if lock.foreign_lock is not None:
        print(t("project.foreign_lock", host=lock.foreign_lock.host))
    if lock.was_stale:
        report = perform_crash_recovery(session)
        print(t("cli.capture_recovery_report"))
        for line in report.summary_lines():
            print(f"  - {localized(line)}")
        if report.failed_steps:
            print(t("capture.recovery_incomplete"), file=sys.stderr)
    for event in session.initial_scan():  # ignores pre-existing files by default
        _print_event(event)

    poll_interval = args.poll_interval or poll_interval_s(
        opened.campaign.capture.stabilization_delay_s
    )

    try:
        while True:
            for event in session.pump(time.monotonic()):
                _print_event(event)
            if session.is_idle:
                print(t("cli.capture_idle"))
                break
            time.sleep(poll_interval)
    except KeyboardInterrupt:
        print(t("cli.capture_interrupted"))
    finally:
        session.stop()

    return 0


def _run_recenter(args: argparse.Namespace) -> int:
    try:
        opened = open_campaign(args.project)
        lock = acquire_lock(opened.paths.lock_file)
    except (ScanAssistantError, OSError) as exc:
        print(t("cli.capture_open_failed", error=str(exc)))
        return 1
    try:
        _restore_unwritten(opened)
        journal = Journal(opened.paths.logs_dir)
        decoder = default_decoder()
        settings = SessionSettings.from_config(load_config())
        session = build_session(
            campaign=opened.campaign,
            state=opened.state,
            inventory=opened.inventory,
            paths=opened.paths,
            journal=journal,
            watched_folder=Path(opened.campaign.capture.watched_folder or opened.paths.root),
            export_runner=build_export_runner(
                campaign=opened.campaign,
                paths=opened.paths,
                journal=journal,
                decoder=decoder,
                exiftool_executable=settings.exiftool_executable,
            ),
            settings=settings,
        )
        try:
            check_can_recenter(session)
            if args.margin_pct is not None:
                try:
                    store_coin_margin(session, args.margin_pct)
                except ValueError as exc:
                    print(t("cli.recenter_margin_refused", error=localized(exc)))
                    return 1
            report = recenter_campaign(
                session,
                decoder,
                force=args.force,
                recenter_corrected=args.include_corrected,
                progress=lambda done, total, name: (
                    print(f"[{done}/{total}] {name}", flush=True) if name else None
                ),
            )
        except RecenterRefused as exc:
            print(t("cli.recenter_refused", reason=recenter_refusal(exc.reason)))
            return 1
        print(
            t(
                "cli.recenter_summary",
                changed=report.count("recentered") + report.count("resized"),
                total=report.total,
                unchanged=report.count("unchanged"),
                kept=report.count("kept"),
                corrected=report.count("corrected"),
                failed=report.count("failed"),
                assemblies=report.assemblies,
                seconds=round(report.seconds),
            )
        )
        for outcome in report.outcomes:
            if outcome.status in ("failed", "kept", "no_raw", "no_frame"):
                print(
                    t(
                        "cli.recenter_listed",
                        status=outcome.status,
                        name=outcome.name,
                        reason=localized(outcome.reason),
                    )
                )
        for idno in report.assembly_failures:
            print(
                t("cli.recenter_listed", status=t("cli.recenter_view_failed"), name=idno, reason="")
            )
        return 1 if report.count("failed") or report.assembly_failures else 0
    finally:
        lock.release()


def _print_event(event: SessionEvent) -> None:
    """Minimal display (the GUI has its own localized capture screen)."""
    if isinstance(event, ImageIngested):
        print(f"ingested: {event.name} (from {event.source_file})")
    elif isinstance(event, ImageStateChanged):
        print(f"{event.name}: {event.previous} -> {event.new}")
    elif isinstance(event, ImageRejected):
        print(f"rejected: {event.name}")
    elif isinstance(event, NameConflictDetected):
        print(f"conflict: {event.name} already exists ({event.existing_path})")
    elif isinstance(event, StabilizationTimedOut):
        print(f"warning: {event.path} never stabilized (E-03)")
    elif isinstance(event, WarningEvent):
        print(f"warning {event.code}: {event.details}")
    elif isinstance(event, CriticalError):
        print(f"critical {event.code}: {event.details}")


if __name__ == "__main__":
    sys.exit(exitcode.run(main))
