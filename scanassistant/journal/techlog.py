"""Technical log.

Standard `logging` → `debug.log`, rotating at 5 × 2 MB, INFO level by
default, DEBUG via `--debug`. Before a campaign is open, the file lives
in the user log directory (`platformdirs`); once a campaign opens,
`setup_logging` is called again with `<campaign>/LOGS` to switch output
(no campaign exists yet at startup).
"""

from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import os
import sys
import threading
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

import platformdirs

from scanassistant.config import APP_NAME

LOGGER_NAME = "scanassistant"
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 5

_logger = logging.getLogger(LOGGER_NAME)
_handler: logging.Handler | None = None


def default_log_dir() -> Path:
    """Location of technical logs outside of any open campaign."""
    return Path(platformdirs.user_log_dir(APP_NAME))


def setup_logging(log_dir: Path | None = None, debug: bool = False) -> Path:
    """(Re)configures the technical log to `<log_dir>/debug.log`."""
    global _handler
    log_dir = log_dir or default_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "debug.log"

    if _handler is not None:
        _logger.removeHandler(_handler)
        _handler.close()

    handler = logging.handlers.RotatingFileHandler(
        log_path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-8s %(name)s: %(message)s"))
    _logger.addHandler(handler)
    _logger.setLevel(logging.DEBUG if debug else logging.INFO)
    _logger.propagate = False
    _handler = handler
    return log_path


def get_logger(name: str = LOGGER_NAME) -> logging.Logger:
    return logging.getLogger(name)


def install_excepthook() -> None:
    """Routes any otherwise-uncaught exception — main thread, a background
    thread, or one escaping a PySide6 slot (Qt calls `sys.excepthook` for
    those too) — into `debug.log` instead of stderr.

    Without this, an exception here has nowhere else to go: a desktop
    launcher commonly starts the app with stdout/stderr closed or piped to
    `/dev/null`, so the default `sys.excepthook` output is simply lost, and
    the operator is left looking at a screen that stopped updating with no
    error, no log line, and no way to tell what happened or that a restart
    would fix it.
    """

    def _log_main_thread(exc_type: type[BaseException], exc_value: BaseException, exc_tb) -> None:
        get_logger().critical("unhandled exception", exc_info=(exc_type, exc_value, exc_tb))

    def _log_thread(args: threading.ExceptHookArgs) -> None:
        name = args.thread.name if args.thread is not None else "?"
        get_logger().critical(
            "unhandled exception in thread %s",
            name,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _log_main_thread
    threading.excepthook = _log_thread


FAULTHANDLER_FILE = "faulthandler.log"
_faulthandler_file: TextIO | None = None


def enable_faulthandler(log_dir: Path | None = None) -> Path | None:
    """Dumps the Python stack of every thread to `<log_dir>/faulthandler.log` on a
    native crash (SIGSEGV, SIGABRT, SIGBUS, SIGFPE, SIGILL), which `debug.log`
    cannot record. The file stays open for the whole process: the handler writes
    to its descriptor from the signal handler. Returns the path, or `None` when
    the file cannot be opened (logged, never raised).
    """
    global _faulthandler_file
    log_dir = log_dir or default_log_dir()
    path = log_dir / FAULTHANDLER_FILE
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a", buffering=1, encoding="utf-8")  # noqa: SIM115 - kept open on purpose
        faulthandler.enable(file=handle, all_threads=True)
    except (OSError, RuntimeError, ValueError):
        get_logger().warning("could not enable faulthandler", exc_info=True)
        return None
    previous, _faulthandler_file = _faulthandler_file, handle
    if previous is not None:
        previous.close()
    return path


# --- open file descriptors ----------------------------------------------------

FD_SAMPLE_INTERVAL_S = 60.0
FD_WARN_THRESHOLD = 700
# Soft limit requested at startup when the hard limit allows it: the usual
# default of 1024 is reached by a slow descriptor leak within a long session.
FD_SOFT_LIMIT_CAP = 65536
_FD_WARN_STEP = 100


def raise_open_files_limit(cap: int = FD_SOFT_LIMIT_CAP) -> tuple[int, int] | None:
    """Raises the soft `RLIMIT_NOFILE` towards the hard limit (at most `cap`).

    Returns `(old_soft, new_soft)`, or `None` when nothing changed: a
    platform without `resource` (Windows), a soft limit already high
    enough, or a refusal from the system. Never raises.
    """
    try:
        import resource
    except ImportError:
        return None
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        target = cap if hard == resource.RLIM_INFINITY else min(hard, cap)
        if soft == resource.RLIM_INFINITY or soft >= target:
            return None
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except (ValueError, OSError):
        get_logger().warning("could not raise the open-files limit", exc_info=True)
        return None
    get_logger().info("open-files limit raised from %d to %d", soft, target)
    return soft, target


def _descriptor_kind(target: str) -> str:
    """Coarse category of a `/proc/self/fd` link target."""
    if target.startswith("socket:"):
        return "socket"
    if target.startswith("pipe:"):
        return "pipe"
    if target.startswith("anon_inode:"):
        return target.removesuffix("]").replace("[", ":", 1)
    if target.startswith("/dev/bus/usb"):
        return "usb"
    if target.startswith("/dev/"):
        return "device"
    if target.startswith("/"):
        return "file"
    return "other"


def read_open_descriptors() -> Counter[str] | None:
    """Open descriptors of this process by kind, or `None` without `/proc/self/fd`."""
    fd_dir = "/proc/self/fd"
    try:
        names = os.listdir(fd_dir)
    except OSError:
        return None
    kinds: Counter[str] = Counter()
    for name in names:
        try:
            kinds[_descriptor_kind(os.readlink(f"{fd_dir}/{name}"))] += 1
        except OSError:
            continue  # closed since the listing (including the listing's own fd)
    return kinds


class DescriptorMonitor:
    """Samples the process's open descriptors and warns above a threshold.

    A warning is repeated only when the count grew by `_FD_WARN_STEP` since
    the previous one (or on a new crossing), so a stable high count does not
    flood `debug.log`.
    """

    def __init__(
        self,
        *,
        reader: Callable[[], Counter[str] | None] = read_open_descriptors,
        threshold: int = FD_WARN_THRESHOLD,
    ) -> None:
        self._reader = reader
        self._threshold = threshold
        self._last_warned: int | None = None

    def sample(self) -> int | None:
        """One sample; returns the descriptor count, `None` when unavailable."""
        kinds = self._reader()
        if kinds is None:
            return None
        total = sum(kinds.values())
        if total <= self._threshold:
            self._last_warned = None
            get_logger().debug("open descriptors: %d", total)
            return total
        if self._last_warned is None or total >= self._last_warned + _FD_WARN_STEP:
            self._last_warned = total
            breakdown = ", ".join(f"{k}={n}" for k, n in kinds.most_common())
            get_logger().warning(
                "open descriptors: %d (threshold %d) - %s", total, self._threshold, breakdown
            )
        return total


def start_descriptor_monitor(
    interval_s: float = FD_SAMPLE_INTERVAL_S, monitor: DescriptorMonitor | None = None
) -> threading.Event | None:
    """Starts a daemon thread sampling descriptors every `interval_s` seconds.

    Runs off the capture and Qt threads. Returns the stop event, or `None`
    when the platform cannot be sampled (no `/proc/self/fd`). To be called
    once per process.
    """
    monitor = monitor or DescriptorMonitor()
    if monitor.sample() is None:
        return None
    stop = threading.Event()

    def _loop() -> None:
        while not stop.wait(interval_s):
            try:
                monitor.sample()
            except Exception:  # noqa: BLE001 - sampling must never take the app down
                get_logger().exception("descriptor sampling failed")

    threading.Thread(target=_loop, name="fd-monitor", daemon=True).start()
    return stop
