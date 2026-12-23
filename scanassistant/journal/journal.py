"""JSONL business journal.

One object per line, daily file `LOGS/events_YYYY-MM-DD.jsonl`, UTF-8,
opened in append mode, flushed after every write. The journal is not
localized: it stores codes and raw values, never already-translated
strings — only their on-screen presentation goes through `t()`.

A power cut can leave a cut or zero-filled line behind: reading skips it,
writing starts a new line after it, and the content of a journal is never
rewritten.
"""

from __future__ import annotations

import functools
import json
import os
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Literal

from scanassistant.journal.techlog import get_logger

Level = Literal["info", "warn", "error"]
Result = Literal["ok", "error"]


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
        """Appends a line to today's journal."""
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

        line = json.dumps(entry, ensure_ascii=False)
        path = self._event_file_path(ts)
        with self._lock, path.open("a+b") as f:
            # An entry appended to a cut line would be lost with it.
            prefix = os.linesep if _ends_mid_line(f) else ""
            f.write(f"{prefix}{line}{os.linesep}".encode())
            f.flush()

    def _event_file_path(self, ts: datetime) -> Path:
        return self._logs_dir / f"events_{ts:%Y-%m-%d}.jsonl"
