"""Backend abstraction over the physical camera.

`CameraBackend` is the pluggable interface: `FakeCameraBackend` (below) is
used by every test; the real implementation
(`camera.gphoto_backend.GphotoCameraBackend`) wraps `python-gphoto2` and
lives in its own module so that importing this one — or any other part of
`scanassistant.camera` — never imports `gphoto2`: the dependency must not
even be touched unless `camera.enabled` is true.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from scanassistant.camera.errors import (
    CameraBusyError,
    CameraIOError,
    CameraLinkError,
    CameraNotFoundError,
)


def is_available() -> bool:
    """Whether the `gphoto2` binding is installed in this venv.

    `find_spec` only locates the module, never imports it — same "not even
    touched unless enabled" guarantee as the rest of this file, so this is
    safe to call before `camera.enabled` is actually turned on (that's the
    point: `preferences.py` calls it right when the operator flips the
    switch, to decide whether to offer installing it first)."""
    return importlib.util.find_spec("gphoto2") is not None


def image_quality_is_not_raw_only(value: str) -> bool:
    """Whether a camera `imagequality` value also (or only) produces a non-RAW file.

    Nikon values look like "NEF (Raw)", "NEF+Fine", "JPEG Fine", "TIFF (RGB)";
    anything else (other brands, unknown wording) is not flagged."""
    lowered = value.lower()
    return any(marker in lowered for marker in ("jpeg", "jpg", "tif", "+"))


@dataclass(frozen=True)
class LiveViewFrame:
    """One live view frame, already decoded to raw RGB — never re-decoded by
    the GUI (a `QImage` can wrap `rgb_bytes` directly)."""

    width: int
    height: int
    rgb_bytes: bytes  # tightly packed RGB888, row-major, no padding
    # Size and CRC-32 of the JPEG the camera sent (0 when unknown): only
    # read by the live view statistics, never by the display.
    source_size: int = 0
    source_crc: int = 0


class CameraBackend(Protocol):
    def connect(self) -> None:
        """Raises `CameraNotFoundError` or `CameraBusyError`/`CameraIOError`."""
        ...

    def disconnect(self) -> None: ...

    def set_capture_target(self, target: str) -> str:
        """Applies `target` ("card"/"sdram") and returns the value actually
        read back — some bodies silently ignore an unsupported value."""
        ...

    def release_control(self) -> bool:
        """Gives the body its dials and menus back; the next trigger or preview
        read takes control again. False when the body has no such setting.
        Raises `CameraBusyError` or `CameraIOError`, neither of which tells
        anything about the link."""
        ...

    def read_image_quality(self) -> str | None:
        """The camera's image quality setting ("NEF (Raw)", "NEF+Fine", ...), or
        `None` when the body has no such setting or it cannot be read. Never raises."""
        ...

    def start_live_view(self) -> None:
        """Raises `CameraBusyError` on the well-known transient PTP busy
        error — the caller is expected to retry with backoff."""
        ...

    def stop_live_view(self) -> bool | None:
        """Never raises for a camera-side failure; `False` when the camera did
        not take the request."""
        ...

    def set_live_view_zoom_level(self, level: int) -> bool | None:
        """Best-effort camera-side live view zoom/crop step (the same
        feature a Nikon body's own rear-screen zoom button drives) —
        genuinely more detail to judge focus by, not this app's own
        digital zoom/pan blowing up the same low-res preview pixels. `0`
        is unzoomed; higher levels ask for progressively tighter crops, up
        to whatever the body actually offers. Never raises: a body that
        doesn't support a given level, or isn't in live view yet, just
        keeps showing whatever it last had. `False` when the level was not
        applied."""
        ...

    def read_preview_frame(self) -> LiveViewFrame:
        """Blocking call — throughput is dictated by the camera/USB link."""
        ...

    def camera_present(self) -> bool:
        """Whether the camera is still listed on the USB bus. Cheap, no USB
        traffic, never raises; `True` whenever it cannot tell."""
        ...

    def camera_devices(self) -> dict[str, str] | None:
        """Cameras on the USB bus, number to identity; `None` when it cannot tell."""
        ...

    def session_address(self) -> str | None:
        """USB number of the camera the open session is on, `None` when unknown.
        Once gone from the bus, the session is dead."""
        ...

    def take_renamed_files(self) -> list[tuple[str, str]]:
        """Downloaded files saved under another name because theirs was taken,
        as (camera name, saved name), since the last call."""
        ...

    def take_link_error(self) -> CameraLinkError | None:
        """The USB link failure met by the commands sent since the last call, if
        any, including those a method swallowed."""
        ...

    def read_battery_level(self) -> str | None:
        """The camera's `batterylevel` reading ("100%", "Low"...), or `None`
        when the body has no such widget or it cannot be read. Read-only,
        never raises."""
        ...

    def trigger_capture(self) -> None:
        """Fires the shutter. Does not wait for the resulting file — see
        `download_captured_files` for that."""
        ...

    def download_captured_files(self, destination_dir: Path) -> list[Path]:
        """Waits for the file(s) produced by the capture just triggered and
        downloads each into `destination_dir` under its camera-side name,
        over the same USB/PTP session — no second connection to the camera
        is ever opened. Returns the local paths written, in arrival order.

        A plain "nothing arrived" is not an error: it returns `[]` and lets
        the caller's own watched-folder deadline surface the silence,
        exactly as it would for a manually transferred file.

        Only RAW files are downloaded: a JPEG or TIFF produced by a body set
        to RAW+JPEG stays on the card and is listed by `skipped_files`."""
        ...

    def skipped_files(self) -> list[str]:
        """Camera-side names of the non-RAW files the last
        `download_captured_files` call left on the card."""
        ...


class FakeCameraBackend:
    """Test double — no hardware, no `gphoto2` import.

    `busy_count` simulates the camera refusing `start_live_view()` that
    many times with `CameraBusyError` before succeeding, exercising the
    controller's retry/backoff — `trigger_busy_count` is the same idea for
    `trigger_capture()`. `reported_capture_target` lets a test simulate a
    body that ignores the requested value. `captured_file_names` is what
    `download_captured_files` "produces" after each trigger — empty by
    default, i.e. nothing ever arrives (matches a fresh double not wired
    for the download path).
    """

    def __init__(
        self,
        *,
        connect_error: Exception | None = None,
        busy_count: int = 0,
        trigger_error: Exception | None = None,
        trigger_busy_count: int = 0,
        reported_capture_target: str | None = None,
        captured_file_names: tuple[str, ...] = (),
        download_error: Exception | None = None,
        read_error: Exception | None = None,
        reads_to_fail_after_trigger: int = 0,
        image_quality: str | None = None,
        skipped_file_names: tuple[str, ...] = (),
        battery_level: str | None = None,
    ) -> None:
        self.connect_error = connect_error
        self.image_quality = image_quality
        self.battery_level = battery_level
        self.skipped_file_names = skipped_file_names
        self._skipped: list[str] = []
        self.busy_count = busy_count
        self.trigger_error = trigger_error
        # Same idea as `busy_count` (`start_live_view`), for `trigger_capture`:
        # the camera refuses this many attempts with `CameraBusyError` before
        # actually firing, exercising the controller's own trigger retry.
        self.trigger_busy_count = trigger_busy_count
        self._trigger_attempts = 0
        self.reported_capture_target = reported_capture_target
        self.captured_file_names = captured_file_names
        self.download_error = download_error
        self.read_error = read_error
        # Real D750 behavior: the read right after a trigger_capture()
        # (mirror cycling, the event-driven download wait) fails outright a
        # few times before the live view stream picks back up on its own —
        # simulates that without a fixed `read_error` masking every read.
        self.reads_to_fail_after_trigger = reads_to_fail_after_trigger
        self._reads_to_fail = 0
        self.connected = False
        self.live_view_active = False
        self.triggered_count = 0
        self.frames_read = 0
        self.downloaded_files: list[Path] = []
        self._complete: list[tuple[Path, int, float]] = []
        self.zoom_level_requests: list[int] = []
        self.present = True  # what `camera_present` answers: False simulates an unplugged body
        self.stop_live_view_calls = 0
        self.release_control_calls = 0
        self._start_live_view_attempts = 0

    def connect(self) -> None:
        if self.connect_error is not None:
            raise self.connect_error
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False
        self.live_view_active = False

    def set_capture_target(self, target: str) -> str:
        if not self.connected:
            raise CameraNotFoundError("not connected")
        return self.reported_capture_target or target

    def release_control(self) -> bool:
        self.release_control_calls += 1
        return True

    def read_image_quality(self) -> str | None:
        return self.image_quality

    def read_battery_level(self) -> str | None:
        return self.battery_level

    def start_live_view(self) -> None:
        if not self.connected:
            raise CameraNotFoundError("not connected")
        self._start_live_view_attempts += 1
        if self._start_live_view_attempts <= self.busy_count:
            raise CameraBusyError("0x2019 device busy")
        self.live_view_active = True

    def stop_live_view(self) -> None:
        self.live_view_active = False
        self.stop_live_view_calls += 1

    def set_live_view_zoom_level(self, level: int) -> None:
        self.zoom_level_requests.append(level)

    def camera_present(self) -> bool:
        return self.present

    def read_preview_frame(self) -> LiveViewFrame:
        if not self.connected or not self.live_view_active:
            raise CameraNotFoundError("live view not active")
        if self.read_error is not None:
            raise self.read_error
        if self._reads_to_fail > 0:
            self._reads_to_fail -= 1
            raise CameraIOError("[-110] Could not claim the USB device")
        self.frames_read += 1
        shade = self.frames_read % 256
        return LiveViewFrame(width=4, height=4, rgb_bytes=bytes([shade]) * (4 * 4 * 3))

    def trigger_capture(self) -> None:
        if not self.connected:
            raise CameraNotFoundError("not connected")
        self._trigger_attempts += 1
        if self._trigger_attempts <= self.trigger_busy_count:
            raise CameraBusyError("0x2019 device busy")
        if self.trigger_error is not None:
            raise self.trigger_error
        self.triggered_count += 1
        self._reads_to_fail = self.reads_to_fail_after_trigger

    def download_captured_files(self, destination_dir: Path) -> list[Path]:
        if not self.connected:
            raise CameraNotFoundError("not connected")
        if self.download_error is not None:
            raise self.download_error
        self._skipped = list(self.skipped_file_names)
        written = []
        for name in self.captured_file_names:
            path = destination_dir / name
            path.write_bytes(b"fake-raw-data")
            written.append(path)
            stat = path.stat()
            self._complete.append((path, stat.st_size, stat.st_mtime))
        self.downloaded_files.extend(written)
        return written

    def take_complete_files(self) -> list[tuple[Path, int, float]]:
        complete, self._complete = self._complete, []
        return complete

    def skipped_files(self) -> list[str]:
        return list(self._skipped)
