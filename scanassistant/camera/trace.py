"""Record of what was recently asked of the camera, for the technical log.

Every command gets its own log line. The last operations, live view reads
and interface actions included, are also kept in memory and written out
when the camera link fails, so the log shows what led to the failure.
Nothing here may disturb the camera: a logging fault is swallowed.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from scanassistant.journal.techlog import get_logger

TRACE_CAPACITY = 20


@dataclass
class _Entry:
    text: str
    first_at: float
    last_at: float
    # Consecutive live view reads with the same outcome share one entry, so
    # that a second of frames does not push everything else out.
    frames: int = 0
    max_ms: float = 0.0


def outcome_of(exc: BaseException) -> str:
    """Short result text of a failed operation. Only library errors (which
    carry a code, directly or as their cause) keep their message: others may
    quote a path."""
    if any(getattr(e, "code", None) is not None for e in (exc, exc.__cause__)):
        return f"error {str(exc)[:80]}"
    return f"error {type(exc).__name__}"


class CameraTrace:
    """Thread safe: written by the camera thread and by the interface."""

    def __init__(
        self, *, capacity: int = TRACE_CAPACITY, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._entries: deque[_Entry] = deque(maxlen=capacity)
        self._clock = clock
        self._lock = threading.Lock()
        self._last_action_at: float | None = None

    def note(self, text: str) -> None:
        """One entry in memory only (interface action, event). `text` must not
        contain anything typed by the operator."""
        with contextlib.suppress(Exception):
            now = self._clock()
            with self._lock:
                self._entries.append(_Entry(text, now, now))

    def action(self, text: str) -> None:
        """Something done in the interface, in memory only."""
        with contextlib.suppress(Exception):
            self._last_action_at = self._clock()
            self.note(f"ui: {text}")

    def seconds_since_action(self) -> float | None:
        last = self._last_action_at
        return None if last is None else self._clock() - last

    def frame(self, duration_ms: float, outcome: str = "ok") -> None:
        """One live view read, in memory only."""
        with contextlib.suppress(Exception):
            now = self._clock()
            text = f"frame read, {outcome}"
            with self._lock:
                last = self._entries[-1] if self._entries else None
                if last is not None and last.frames and last.text == text:
                    last.frames += 1
                    last.last_at = now
                    last.max_ms = max(last.max_ms, duration_ms)
                else:
                    self._entries.append(_Entry(text, now, now, frames=1, max_ms=duration_ms))

    @contextlib.contextmanager
    def command(self, name: str) -> Iterator[None]:
        """Times one command sent to the camera and logs its result. The
        command's own exception goes through unchanged."""
        started = self._clock()
        try:
            yield
        except BaseException as exc:
            self._finish(name, started, outcome_of(exc))
            raise
        self._finish(name, started, "ok")

    def _finish(self, name: str, started: float, outcome: str) -> None:
        with contextlib.suppress(Exception):
            line = f"camera command {name}: {(self._clock() - started) * 1000:.0f} ms, {outcome}"
            self.note(line)
            get_logger().info(line)

    def lines(self) -> list[str]:
        """The entries in memory, oldest first, each with its age."""
        now = self._clock()
        with self._lock:
            entries = list(self._entries)
        lines = []
        for entry in entries:
            text = entry.text
            if entry.frames == 1:
                text = f"{text} ({entry.max_ms:.0f} ms)"
            elif entry.frames:
                text = (
                    f"{text} (x{entry.frames} over {entry.last_at - entry.first_at:.1f} s, "
                    f"max {entry.max_ms:.0f} ms)"
                )
            lines.append(f"-{now - entry.last_at:.2f} s  {text}")
        return lines

    def dump(self, reason: str) -> None:
        """Writes the entries in memory to the technical log."""
        with contextlib.suppress(Exception):
            lines = self.lines()
            get_logger().warning(
                "camera trace (%s), last %d operations:\n  %s",
                reason,
                len(lines),
                "\n  ".join(lines),
            )
