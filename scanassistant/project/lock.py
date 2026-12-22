"""Instance lock."""

from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from scanassistant.journal.journal import Journal
from scanassistant.project.errors import ProjectAlreadyOpenError
from scanassistant.utils.atomic import atomic_write_text


@dataclass
class LockInfo:
    pid: int
    host: str
    ts: str


@dataclass
class ProjectLock:
    """Lock held on a campaign; release via `release()` (or `with`)."""

    path: Path
    info: LockInfo
    was_stale: bool = False
    """True if a lock left by a dead PID was recovered: triggers crash
    recovery (`core.crash_recovery`)."""
    foreign_lock: LockInfo | None = None
    """The lock taken over from another host (it cannot be arbitrated locally:
    the other process may still be running), else None. Always with `was_stale`."""
    _released: bool = False

    def release(self) -> None:
        """Releases the lock (clean shutdown)."""
        if self._released:
            return
        self.path.unlink(missing_ok=True)
        self._released = True

    def __enter__(self) -> ProjectLock:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.release()


def acquire_lock(path: Path) -> ProjectLock:
    """Acquires a campaign's `.lock` file.

    Raises `ProjectAlreadyOpenError` (E-14) if a live PID on the same host
    already holds it. A lock with a dead PID is recovered silently, with
    `ProjectLock.was_stale = True`: this triggers full crash recovery
    (`core.crash_recovery`). A lock left by another host is recovered the same
    way, and also reported in `ProjectLock.foreign_lock` for the caller to warn.
    """
    path = Path(path)
    hostname = socket.gethostname()
    was_stale = False
    foreign_lock: LockInfo | None = None

    if path.exists():
        existing = _read_lock(path)
        if existing.host == hostname and _is_pid_alive(existing.pid):
            raise ProjectAlreadyOpenError(existing.host, existing.pid)
        was_stale = True
        if existing.host != hostname:
            foreign_lock = existing

    info = LockInfo(pid=os.getpid(), host=hostname, ts=datetime.now().isoformat(timespec="seconds"))
    atomic_write_text(path, json.dumps(info.__dict__, indent=2) + "\n")
    return ProjectLock(path=path, info=info, was_stale=was_stale, foreign_lock=foreign_lock)


def live_holder(path: Path) -> LockInfo | None:
    """The running process holding this `.lock` on this host, without taking it over."""
    try:
        existing = _read_lock(Path(path))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if existing.host == socket.gethostname() and _is_pid_alive(existing.pid):
        return existing
    return None


def _read_lock(path: Path) -> LockInfo:
    data = json.loads(path.read_text(encoding="utf-8"))
    return LockInfo(pid=data["pid"], host=data["host"], ts=data["ts"])


def _is_pid_alive(pid: int) -> bool:
    """Tests whether `pid` is a live process, on both POSIX and Windows."""
    if os.name == "nt":
        return _is_pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # alive, owned by another user
    return True


def _is_pid_alive_windows(pid: int) -> bool:  # pragma: no cover — requires Windows
    import ctypes

    process_query_limited_information = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(  # type: ignore[attr-defined]
        process_query_limited_information, False, pid
    )
    if handle == 0:
        return False
    ctypes.windll.kernel32.CloseHandle(handle)  # type: ignore[attr-defined]
    return True


def log_foreign_lock(journal: Journal, lock: ProjectLock) -> None:
    """Journals the takeover of a lock left by another host (no-op otherwise)."""
    foreign = lock.foreign_lock
    if foreign is None:
        return
    journal.log(
        "PROJECT",
        "foreign_lock_taken",
        level="warn",
        details={"host": foreign.host, "pid": foreign.pid, "lock_ts": foreign.ts},
    )
