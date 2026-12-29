"""JSONL business journal.

One object per line, daily file `LOGS/events_YYYY-MM-DD.jsonl`, UTF-8,
opened in append mode, flushed after every write. The journal is not
localized: it stores codes and raw values, never already-translated
strings — only their on-screen presentation goes through `t()`.

A power cut can leave a cut or zero-filled line behind: reading skips it,
writing starts a new line after it, and the content of a journal is never
rewritten.

Writing never raises: a campaign disk unplugged in the middle of a capture must
not stop whatever was about to be shown or stored. Lines that cannot be written
are kept in memory, in order, and written when the folder answers again.
"""

from __future__ import annotations

import functools
import json
import os
import threading
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Literal

from scanassistant.journal.techlog import get_logger

Level = Literal["info", "warn", "error"]
Result = Literal["ok", "error"]

# Lines kept while the folder cannot be written; beyond, the oldest are counted as lost.
_MAX_PENDING_LINES = 10_000


def read_journal_file(
    path: Path, read_bytes: Callable[[Path], bytes] = Path.read_bytes
) -> list[dict]:
    """Entries of one journal file, leaving out whatever cannot be read."""
    try:
        data = read_bytes(path)
    except FileNotFoundError:
        return []
    except OSError as exc:
        _note_unreadable(str(path), f"file not read ({exc})")
        return []
    entries: list[dict] = []
    # Split on "\n" only: a value may hold another Unicode line separator.
    for number, raw in enumerate(data.split(b"\n"), start=1):
        raw = raw.strip()
        if not raw:
            continue
        try:
            entry = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            entry = None
        if isinstance(entry, dict):
            entries.append(entry)
        else:
            _note_unreadable(str(path), f"line {number} left out")
    return entries


@functools.lru_cache(maxsize=4096)
def _note_unreadable(path: str, what: str) -> None:
    """Technical log, once per problem and per run: journals are read often."""
    get_logger().warning("unreadable journal %s: %s", path, what)


def _ends_mid_line(f: BinaryIO) -> bool:
    try:
        if f.seek(0, os.SEEK_END) == 0:
            return False
        f.seek(-1, os.SEEK_END)
        return f.read(1) != b"\n"
    except OSError:
        return True  # unknown: a blank line is harmless


class Journal:
    """Writes business events to `LOGS/events_YYYY-MM-DD.jsonl`.

    Thread-safe (`threading.Lock`): with `core.queue.ThreadedExportExecutor`,
    the export worker thread logs (`METADATA`/`SYSTEM` entries) concurrently
    with the Qt thread — unsynchronized appends could otherwise interleave.
    """

    def __init__(self, logs_dir: Path, now: Callable[[], datetime] = datetime.now) -> None:
        self._logs_dir = Path(logs_dir)
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        self._now = now
        self._lock = threading.Lock()
        self._pending: deque[tuple[Path, str]] = deque()
        self._lost = 0
        self._failing = False

    @property
    def pending(self) -> int:
        """Lines still waiting for the folder to be writable."""
        return len(self._pending)

    def log(
        self,
        event_type: str,
        action: str,
        *,
        level: Level = "info",
        image: str | None = None,
        details: dict[str, object] | None = None,
        result: Result = "ok",
    ) -> None:
        """Appends a line to today's journal; never raises (see the module)."""
        ts = self._now()
        entry: dict[str, object] = {
            "ts": ts.isoformat(timespec="milliseconds"),
            "level": level,
            "type": event_type,
        }
        if image is not None:
            entry["image"] = image
        entry["action"] = action
        entry["details"] = details or {}
        entry["result"] = result

        line = json.dumps(entry, ensure_ascii=False, default=str)
        with self._lock:
            if len(self._pending) >= _MAX_PENDING_LINES:
                self._pending.popleft()
                self._lost += 1
            self._pending.append((self._event_file_path(ts), line))
            self._write_pending()

    def flush(self) -> bool:
        """Writes the lines that are waiting; True once none is left."""
        with self._lock:
            self._write_pending()
            return not self._pending

    def _write_pending(self) -> None:
        try:
            if self._lost and self._pending:
                self._append(self._pending[0][0], self._loss_line())
                self._lost = 0
            while self._pending:
                self._append(*self._pending[0])
                self._pending.popleft()
        except OSError as exc:
            if not self._failing:
                self._failing = True
                get_logger().warning("journal not written, lines kept in memory: %s", exc)
            return
        if self._failing:
            self._failing = False
            get_logger().warning("journal writable again: waiting lines written")

    def _loss_line(self) -> str:
        get_logger().error("%s journal lines lost while the folder was unwritable", self._lost)
        entry = {
            "ts": self._now().isoformat(timespec="milliseconds"),
            "level": "warn",
            "type": "SYSTEM",
            "action": "journal_lines_lost",
            "details": {"count": self._lost},
            "result": "error",
        }
        return json.dumps(entry)

    def _append(self, path: Path, line: str) -> None:
        with path.open("a+b") as f:
            # An entry appended to a cut line would be lost with it.
            prefix = os.linesep if _ends_mid_line(f) else ""
            f.write(f"{prefix}{line}{os.linesep}".encode(errors="backslashreplace"))
            f.flush()

    def _event_file_path(self, ts: datetime) -> Path:
        return self._logs_dir / f"events_{ts:%Y-%m-%d}.jsonl"
