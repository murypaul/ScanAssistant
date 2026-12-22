"""Periodic live view statistics for the technical log.

One summary line every `SUMMARY_INTERVAL_S` while live view runs, never one
line per frame: enough to tell afterwards whether a frozen picture came from
unreadable payloads, repeated identical JPEGs or a read that stopped
returning, without flooding `debug.log`.
"""

from __future__ import annotations

import statistics

SUMMARY_INTERVAL_S = 30.0


class LiveViewStats:
    """Accumulates one window of live view reads. Not thread safe: used
    from the camera thread only."""

    def __init__(self) -> None:
        self._window_start: float | None = None
        self._reset_counters()
        self._last_frame_at: float | None = None
        self._last_crc: int | None = None
        self._identical_run = 1

    def _reset_counters(self) -> None:
        self._reads = 0
        self._frames = 0
        self._unreadable = 0
        self._failed = 0
        self._max_gap = 0.0
        self._max_read = 0.0
        self._sizes: list[int] = []
        self._max_identical_run = 1

    def start(self, now: float) -> None:
        """Begins a new live view run: the gap clock and the identical-JPEG
        run do not carry over from a previous one."""
        self._window_start = now
        self._reset_counters()
        self._last_frame_at = None
        self._last_crc = None
        self._identical_run = 1

    def record_frame(self, now: float, *, size: int, crc: int) -> None:
        self._reads += 1
        self._frames += 1
        if self._last_frame_at is not None:
            self._max_gap = max(self._max_gap, now - self._last_frame_at)
        self._last_frame_at = now
        if size:
            self._sizes.append(size)
        if size and self._last_crc is not None and crc == self._last_crc:
            self._identical_run += 1
            self._max_identical_run = max(self._max_identical_run, self._identical_run)
        else:
            self._identical_run = 1
        self._last_crc = crc if size else None

    def record_duration(self, seconds: float) -> None:
        """How long one read took, whatever its result."""
        self._max_read = max(self._max_read, seconds)

    def record_unreadable(self, size: int) -> None:
        """A payload the camera returned but that cannot be decoded."""
        self._reads += 1
        self._unreadable += 1
        self._sizes.append(size)

    def record_failure(self) -> None:
        """Any other failed read (USB error, device busy...)."""
        self._reads += 1
        self._failed += 1

    def summary_due(self, now: float) -> bool:
        return self._window_start is not None and now - self._window_start >= SUMMARY_INTERVAL_S

    def take_summary(self, now: float, *, label: str = "live view stats") -> str | None:
        """The summary line for the window just ended, then starts the next
        window (the gap clock and identical-JPEG run carry over). `None`
        when nothing was read."""
        start = self._window_start
        self._window_start = now
        if start is None or self._reads == 0:
            self._reset_counters()
            return None
        if self._last_frame_at is not None:
            # The silence still running at the end of the window counts too.
            self._max_gap = max(self._max_gap, now - self._last_frame_at)
        median = int(statistics.median(self._sizes)) if self._sizes else 0
        line = (
            f"{label} ({now - start:.0f} s): reads={self._reads} frames={self._frames} "
            f"max_gap={self._max_gap:.2f} s max_read={self._max_read:.2f} s median_jpeg={median} B "
            f"max_identical_jpegs={self._max_identical_run} "
            f"empty_or_unreadable={self._unreadable} failed={self._failed}"
        )
        self._reset_counters()
        return line
