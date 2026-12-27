"""Real `CameraBackend` implementation, backed by `python-gphoto2`.

Only imported when `config.json:camera.enabled` is true (wired in
`app_context.py`) — never at module load time from anywhere else in
`scanassistant.camera`, so a user without a tethered camera never pays for
(or hits install/USB-permission issues from) `libgphoto2`.
"""

from __future__ import annotations

import contextlib
import gc
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NoReturn

import gphoto2

from scanassistant.camera.backend import LiveViewFrame
from scanassistant.camera.errors import (
    CameraBackendError,
    CameraBusyError,
    CameraIOError,
    CameraLinkError,
    CameraNotFoundError,
)
from scanassistant.camera.gvfs import camera_on_usb_bus, camera_usb_devices, release_gvfs_claim
from scanassistant.camera.preview import decode_preview_jpeg
from scanassistant.camera.trace import CameraTrace
from scanassistant.journal.techlog import get_logger

__all__ = ["GphotoCameraBackend", "release_gvfs_claim"]

# `python-gphoto2` folds the PTP response code into the exception's own
# message text (e.g. "-53: Could not claim the USB device", "0x2019: PTP
# Device Busy") rather than exposing a stable set of named constants for
# every protocol-level condition — matching on well-known substrings is
# the same approach `gphoto2` CLI users rely on in practice (see
# IMPLEMENTATION_NOTES.md). Exercised against a real D750: the "Could not
# claim the USB device" case below is by far the most common one in
# practice, not a rare edge case — see `release_gvfs_claim`.
_NOT_FOUND_MARKERS = ("could not claim the usb device", "no camera found", "model not found")
_DEVICE_BUSY_MARKERS = ("0x2019", "device busy")

# Both `capturetarget` and `liveviewimagezoomratio` are vendor-worded PTP
# enum widgets — `get_choice(i)`/`get_value()` return whatever label
# libgphoto2's gettext catalog produces for the *host's* locale (confirmed
# on this machine: French gives "Carte mémoire"/"Affichage entier"/"100 %"
# — that last one with a non-breaking space — not the English labels a
# quick manual check without `locale.setlocale()` first turns up, which is
# `LC_ALL`-dependent and silently returns the English labels regardless of
# the desktop's actual locale). A hardcoded label, in any one language,
# is therefore never safe to `set_value()` with — it either no-ops
# silently (target language doesn't match) or, worse, "coincidentally"
# looks like it worked because the widget was already left in that state
# by an earlier call. Choice **position** is what's actually stable
# (confirmed identical ordering in both English and French), so every
# lookup here goes through it instead of any label text.
_CAPTURE_TARGET_CHOICE_INDEX = {"sdram": 0, "card": 1}  # Internal RAM, Memory card
# Confirmed against the real D750: `liveviewimagezoomratio` offers more
# than a plain on/off toggle — "Entire Display", 25 %, 50 %, 100 %, 200 %
# at choice positions 0/2/4/6/7 (1/3/5 are reserved values this body lists
# but never actually offers). Level 0 here means unzoomed; each further
# level asks the camera for a progressively tighter camera-side crop.
_LIVE_VIEW_ZOOM_CHOICE_INDEX = (0, 2, 4, 6, 7)


# libgphoto2 codes meaning "this way of accessing a setting is not accepted"
# (bad parameters, not supported), as opposed to a lost link or a busy body.
_SINGLE_REFUSAL_CODES = frozenset({-2, -6})

# libgphoto2 codes for a failed USB link. The first set means the device of
# the session is gone (not found, claim lost); the second an I/O error or
# timeout, after which the camera may or may not still answer.
_LINK_DEAD_CODES = frozenset({-52, -53})
_LINK_IO_CODES = frozenset({-7, -10, -34, -35, -51})


def _find_choice_index(widget: gphoto2.CameraWidget, value: str) -> int | None:
    for i in range(widget.count_choices()):
        if widget.get_choice(i) == value:
            return i
    return None


# How long `download_captured_files` waits, in total, for the RAW produced
# by the trigger just sent — comfortably under the GUI's own 15 s
# capture-trigger deadline (`gui/screens/capture.py`) so that deadline
# still gets to fire on genuine silence instead of this wait swallowing it.
_DOWNLOAD_WAIT_TIMEOUT_S = 10.0
_DOWNLOAD_POLL_MS = 500
# Retries of a transfer refused by a busy camera: the first ones are always
# made, the last pause then repeats until the download deadline.
_BUSY_RETRY_DELAYS_S = (0.3, 0.6, 1.2)
_NIKON_IDENTITY_PREFIX = "04b0:"

# After `CAPTURE_COMPLETE`, a body set to RAW+JPEG may still announce its
# second file: keep draining events for a short while (a `GP_EVENT_TIMEOUT`
# ends it at once), always inside the total budget above.
_DRAIN_POLL_MS = 300
_DRAIN_MAX_S = 1.5

# Emptying the event queue before a shot: waits for nothing new, and is bounded
# whatever the camera keeps sending. Reading one announcement left over can take
# more than 1 s: a short total limit left the following ones for the shot to
# come. A camera that stays busy is given up sooner.
_STALE_POLL_MS = 1
_STALE_MAX_S = 8.0
_STALE_BUSY_MAX_S = 1.0
_STALE_MAX_EVENTS = 500
_STALE_BUSY_PAUSE_S = 0.1

# A JPEG or TIFF is never downloaded into the watched folder: the card keeps it
# (`capturetarget=card`) and the operator is told the body is not on RAW only.
_NON_RAW_SUFFIXES = frozenset({".jpg", ".jpeg", ".jpe", ".tif", ".tiff"})


def _is_busy(exc: gphoto2.GPhoto2Error) -> bool:
    message = str(exc).lower()
    return getattr(exc, "code", None) == -110 or any(m in message for m in _DEVICE_BUSY_MARKERS)


def _free_path(path: Path) -> Path:
    """`path`, or a numbered neighbour when a file already has that name: a RAW
    still waiting in the watched folder is never overwritten."""
    candidate, number = path, 1
    while candidate.exists():
        number += 1
        candidate = path.with_name(f"{path.stem}_{number}{path.suffix}")
    return candidate


def _save_whole(camera_file: gphoto2.CameraFile, path: Path) -> None:
    """Writes under a temporary name, ignored by the folder monitor, then
    renames: a cut transfer never leaves part of a file to be ingested."""
    part = path.with_name(f"{path.name}.part")
    try:
        camera_file.save(str(part))
        os.replace(part, path)
    except BaseException:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
        raise


def _complete_file(camera_file: gphoto2.CameraFile, path: Path) -> tuple[Path, int, float] | None:
    """`path` with its size and time when it holds exactly what the camera sent.
    `None` on any doubt: the folder monitor then waits as for any other file."""
    try:
        expected = memoryview(camera_file.get_data_and_size()).nbytes
        found = path.stat()
    except Exception:  # only costs the usual wait
        get_logger().debug("size of %s not confirmed", path.name, exc_info=True)
        return None
    if expected <= 0 or found.st_size != expected:
        get_logger().warning(
            "%s: %d bytes on disk for %d received", path.name, found.st_size, expected
        )
        return None
    return path, found.st_size, found.st_mtime


def _is_single_refusal(exc: Exception) -> bool:
    """Whether the binding or the body does not take this kind of access: a
    lost link or a busy camera is not that, and keeps its usual handling."""
    return isinstance(exc, AttributeError) or getattr(exc, "code", None) in _SINGLE_REFUSAL_CODES


def _set_value(value: int) -> Callable[[gphoto2.CameraWidget], bool]:
    def change(widget: gphoto2.CameraWidget) -> bool:
        widget.set_value(value)
        return True

    return change


def _backend_error_for(exc: gphoto2.GPhoto2Error) -> CameraBackendError:
    message = str(exc).lower()
    error: CameraBackendError
    if any(marker in message for marker in _NOT_FOUND_MARKERS):
        error = CameraNotFoundError(str(exc))
    elif any(marker in message for marker in _DEVICE_BUSY_MARKERS):
        error = CameraBusyError(str(exc))
    elif getattr(exc, "code", None) in _LINK_DEAD_CODES | _LINK_IO_CODES:
        error = CameraLinkError(str(exc), dead=exc.code in _LINK_DEAD_CODES)
    else:
        error = CameraIOError(str(exc))
    error.__cause__ = exc
    return error


def _raise_for_gphoto_error(exc: gphoto2.GPhoto2Error) -> NoReturn:
    raise _backend_error_for(exc)


class GphotoCameraBackend:
    """One instance = one camera handle, used from exactly one thread
    (`CameraController`'s background thread) — never shared."""

    def __init__(self, trace: CameraTrace | None = None) -> None:
        self._camera: gphoto2.Camera | None = None
        self._context = gphoto2.Context()
        self._skipped: list[str] = []
        self.trace = trace if trace is not None else CameraTrace()
        # Settings this connection refuses to access one at a time.
        self._single_refused: set[str] = set()
        self._link_error: CameraLinkError | None = None
        self._renamed: list[tuple[str, str]] = []
        self._complete: list[tuple[Path, int, float]] = []

    @contextlib.contextmanager
    def _command(self, name: str) -> Iterator[None]:
        """One command sent to the camera: logged, and its link failure kept
        even when the caller swallows the exception."""
        with self.trace.command(name):
            try:
                yield
            except gphoto2.GPhoto2Error as exc:
                self._note_link_error(exc)
                raise

    def _note_link_error(self, exc: gphoto2.GPhoto2Error) -> None:
        code = getattr(exc, "code", None)
        if code not in _LINK_DEAD_CODES | _LINK_IO_CODES:
            return
        dead = code in _LINK_DEAD_CODES
        if self._link_error is None or dead:
            self._link_error = CameraLinkError(str(exc), dead=dead)

    def take_link_error(self) -> CameraLinkError | None:
        error, self._link_error = self._link_error, None
        return error

    def camera_devices(self) -> dict[str, str] | None:
        return camera_usb_devices()

    def session_address(self) -> str | None:
        if self._camera is None:
            return None
        devices = camera_usb_devices()
        if not devices:
            return None
        try:  # "usb:001,007": the port libgphoto2 opened
            path = self._camera.get_port_info().get_path()
            bus, number = path.removeprefix("usb:").split(",")
            address = f"{int(bus)}.{int(number)}"
        except (AttributeError, ValueError, gphoto2.GPhoto2Error):
            address = ""
        if address in devices:
            return address
        # Port unknown: only an unambiguous camera is watched.
        nikons = [a for a, i in devices.items() if i.startswith(_NIKON_IDENTITY_PREFIX)]
        candidates = nikons or list(devices)
        return candidates[0] if len(candidates) == 1 else None

    def take_complete_files(self) -> list[tuple[Path, int, float]]:
        complete, self._complete = self._complete, []
        return complete

    def take_renamed_files(self) -> list[tuple[str, str]]:
        renamed, self._renamed = self._renamed, []
        return renamed

    def connect(self) -> None:
        # No attempt while the kernel does not list the camera: each attempt
        # would only claim and release the USB device for nothing (and, with
        # the camera off, make gvfs and libgphoto2 fight over nothing).
        if not camera_on_usb_bus():
            raise CameraNotFoundError("no camera on the USB bus")
        # Cheap and harmless if gvfs's gphoto2 monitor isn't running (the
        # normal case — see `release_gvfs_claim`): every connect attempt
        # gets this for free rather than only the operator's manual
        # Capture ▸ Release camera action, since the same USB-claim
        # conflict can just as easily hit the very first automatic
        # connect at session start.
        release_gvfs_claim()
        camera = gphoto2.Camera()
        failure: CameraBackendError | None = None
        try:
            with self._command("init"):
                camera.init(self._context)
        except gphoto2.GPhoto2Error as exc:
            # `init()` failing partway (e.g. right after claiming the USB
            # interface but before the PTP handshake completes) can leave
            # that claim held at the OS level — relying on `camera` simply
            # going out of scope here does *not* release it (observed:
            # the process keeps the USB device open, blocking every
            # subsequent attempt, including a fresh external one). Explicit
            # best-effort `exit()` first, so a failed connect never leaks a
            # claim into the next retry.
            with contextlib.suppress(gphoto2.GPhoto2Error):
                camera.exit(self._context)
            failure = _backend_error_for(exc)
            # The frames of the failed call hold `camera` through their locals.
            exc.__traceback__ = None
        if failure is not None:
            # Raised outside the `except` block, after dropping the handle: a
            # traceback kept alive by the exception would otherwise hold the
            # `Camera` (and the USB descriptor libgphoto2 left open on a
            # failed claim) until the next garbage collection.
            del camera
            gc.collect()
            raise failure
        self._camera = camera
        self._single_refused.clear()
        self._link_error = None

    def disconnect(self) -> None:
        if self._camera is not None:
            try:
                with self._command("exit"):
                    self._camera.exit(self._context)
            except gphoto2.GPhoto2Error:
                pass  # best-effort, same reasoning as `stop_live_view`: the
                # device may already be gone (unplugged, re-enumerated) —
                # nothing to do about a failure to cleanly close a handle
                # to it, and this used to escape uncaught all the way out
                # of `CameraController._run()`'s own cleanup, permanently
                # killing that thread on a real, still-connected D750.
            finally:
                self._camera = None

    def set_capture_target(self, target: str) -> str:
        index = _CAPTURE_TARGET_CHOICE_INDEX.get(target)

        def change(widget: gphoto2.CameraWidget) -> bool:
            if index is None or index >= widget.count_choices():
                return False
            if _find_choice_index(widget, str(widget.get_value())) == index:
                return False  # already right: nothing to write
            widget.set_value(widget.get_choice(index))
            return True

        try:
            widget, written = self._update_setting("capturetarget", change)
            if written:
                # Re-read: some bodies silently ignore an unsupported value.
                widget = self._read_setting("capturetarget")
            effective_label = str(widget.get_value())
            effective_index = _find_choice_index(widget, effective_label)
            for name, i in _CAPTURE_TARGET_CHOICE_INDEX.items():
                if i == effective_index:
                    return name
            return effective_label
        except gphoto2.GPhoto2Error as exc:
            _raise_for_gphoto_error(exc)

    def release_control(self) -> bool:
        """Takes a Nikon body out of computer control mode, so that its dials
        and menus answer. The next trigger or preview read takes it back.
        Returns False when the body has no such setting.

        A failure here says nothing about the USB link, so it is traced but not
        kept as a link error. The setting always reads "0": it is written
        without looking at its value."""
        camera = self._require_camera()
        try:
            write = camera.set_single_config
            with self.trace.command("get controlmode"):
                widget = camera.get_single_config("controlmode", self._context)
            widget.set_value("0")
            with self.trace.command("set controlmode=0"):
                write("controlmode", widget, self._context)
        except AttributeError:
            return False
        except gphoto2.GPhoto2Error as exc:
            if _is_single_refusal(exc):
                return False
            if _is_busy(exc):
                raise CameraBusyError(str(exc)) from exc
            raise CameraIOError(str(exc)) from exc
        return True

    def read_image_quality(self) -> str | None:
        try:
            value = str(self._read_setting("imagequality").get_value())
        except (gphoto2.GPhoto2Error, CameraNotFoundError):
            return None  # no such widget (other bodies) or unreadable: stay silent
        return value or None

    def read_battery_level(self) -> str | None:
        try:
            value = str(self._read_setting("batterylevel").get_value())
        except (gphoto2.GPhoto2Error, CameraNotFoundError):
            return None  # no such widget or unreadable: stay silent
        return value or None

    def start_live_view(self) -> None:
        try:
            try:
                self._update_setting("viewfinder", _set_value(1))
            except gphoto2.GPhoto2Error as exc:
                if not _is_busy(exc):
                    raise
                # The D750 also answers busy when live view is already open: closed
                # and opened again. A camera really busy refuses the closing too.
                self._update_setting("viewfinder", _set_value(0))
                self._update_setting("viewfinder", _set_value(1))
        except gphoto2.GPhoto2Error as exc:
            _raise_for_gphoto_error(exc)

    def stop_live_view(self) -> bool:
        self._require_camera()
        try:
            self._update_setting("viewfinder", _set_value(0))
        except gphoto2.GPhoto2Error:
            return False  # best-effort: about to disconnect or already torn down
        return True

    def set_live_view_zoom_level(self, level: int) -> bool:
        # `liveviewimagezoomratio` — the same property the body's own
        # rear-screen zoom button drives — genuinely crops/zooms at the
        # sensor/ISP level rather than this app blowing up the same
        # low-res preview pixels. Best-effort and silent: a body without
        # this widget, an out-of-range level, or not currently in live
        # view, just keeps showing whatever it last had, not worth its
        # own error banner for a focus-check convenience.
        if not 0 <= level < len(_LIVE_VIEW_ZOOM_CHOICE_INDEX):
            return False
        index = _LIVE_VIEW_ZOOM_CHOICE_INDEX[level]

        def change(widget: gphoto2.CameraWidget) -> bool:
            if index >= widget.count_choices():
                return False
            widget.set_value(widget.get_choice(index))
            return True

        try:
            _widget, written = self._update_setting("liveviewimagezoomratio", change)
        except (gphoto2.GPhoto2Error, CameraNotFoundError):
            return False
        return written

    # --- one setting at a time -------------------------------------------------

    def _read_setting(self, name: str) -> gphoto2.CameraWidget:
        """Reads `name` alone, or through the whole configuration tree when the
        binding or the body does not accept that."""
        camera = self._require_camera()
        if name not in self._single_refused:
            try:
                with self._command(f"get {name}"):
                    return camera.get_single_config(name, self._context)
            except (AttributeError, gphoto2.GPhoto2Error) as exc:
                if not _is_single_refusal(exc):
                    raise
                self._refuse_single(name, exc)
        with self._command(f"get all settings ({name})"):
            return camera.get_config(self._context).get_child_by_name(name)

    def _update_setting(
        self, name: str, change: Callable[[gphoto2.CameraWidget], bool]
    ) -> tuple[gphoto2.CameraWidget, bool]:
        """Reads `name`, applies `change` to it and writes it back when `change`
        says so. Same fallback as `_read_setting`. Returns the widget and
        whether something was written."""
        camera = self._require_camera()
        if name not in self._single_refused:
            try:
                write_single = camera.set_single_config  # checked before any read
                with self._command(f"get {name}"):
                    widget = camera.get_single_config(name, self._context)
                if not change(widget):
                    return widget, False
                with self._command(f"set {name}={widget.get_value()}"):
                    write_single(name, widget, self._context)
                return widget, True
            except (AttributeError, gphoto2.GPhoto2Error) as exc:
                if not _is_single_refusal(exc):
                    raise
                self._refuse_single(name, exc)
        with self._command(f"get all settings ({name})"):
            config = camera.get_config(self._context)
            widget = config.get_child_by_name(name)
        if not change(widget):
            return widget, False
        with self._command(f"set all settings ({name}={widget.get_value()})"):
            camera.set_config(config, self._context)
        return widget, True

    def _refuse_single(self, name: str, exc: Exception) -> None:
        self._single_refused.add(name)
        get_logger().warning(
            "camera setting %s cannot be accessed alone (%s): "
            "whole configuration used until the next connection",
            name,
            exc,
        )

    def camera_present(self) -> bool:
        return camera_on_usb_bus()

    def read_preview_frame(self) -> LiveViewFrame:
        camera = self._require_camera()
        try:
            camera_file = gphoto2.CameraFile()
            camera.capture_preview(camera_file, self._context)
            jpeg_bytes = camera_file.get_data_and_size()
        except gphoto2.GPhoto2Error as exc:
            self._note_link_error(exc)
            _raise_for_gphoto_error(exc)
        return decode_preview_jpeg(bytes(jpeg_bytes))

    def trigger_capture(self) -> None:
        camera = self._require_camera()
        try:
            with self._command("trigger_capture"):
                camera.trigger_capture(self._context)
        except gphoto2.GPhoto2Error as exc:
            _raise_for_gphoto_error(exc)

    def discard_pending_events(
        self, left: list[str], *, keep_in: Path | None = None, kept: list[str] | None = None
    ) -> None:
        """Empties the events already waiting on the camera. A RAW announced there was
        not asked by the shot to come: it is saved in `keep_in` (its name added to
        `kept`), or else stays on the card, its name added to `left`. Never deleted
        from the card."""
        camera = self._require_camera()
        deadline = time.monotonic() + _STALE_MAX_S
        busy_until = time.monotonic() + _STALE_BUSY_MAX_S
        waiting: list[tuple[str, str]] = []  # (folder, name) still to be saved apart
        emptied = False
        try:
            with self._command("empty event queue"):
                for _ in range(_STALE_MAX_EVENTS):
                    try:
                        event_type, event_data = camera.wait_for_event(
                            _STALE_POLL_MS, self._context
                        )
                    except gphoto2.GPhoto2Error as exc:
                        if not _is_busy(exc) or time.monotonic() >= busy_until:
                            raise
                        time.sleep(_STALE_BUSY_PAUSE_S)
                        continue
                    busy_until = time.monotonic() + _STALE_BUSY_MAX_S
                    if event_type == gphoto2.GP_EVENT_TIMEOUT:
                        emptied = True
                        break
                    if event_type == gphoto2.GP_EVENT_FILE_ADDED:
                        if Path(event_data.name).suffix.lower() in _NON_RAW_SUFFIXES:
                            get_logger().info("camera file %s left on the card", event_data.name)
                        elif keep_in is None:
                            left.append(event_data.name)
                        else:
                            waiting.append((event_data.folder, event_data.name))
                    if time.monotonic() >= deadline:
                        break
            if not emptied:
                get_logger().warning("camera events still waiting: the queue was not emptied")
        except gphoto2.GPhoto2Error as exc:
            _raise_for_gphoto_error(exc)
        finally:
            if keep_in is not None:
                self._save_apart(camera, waiting, keep_in, left, [] if kept is None else kept)

    def _save_apart(
        self,
        camera: gphoto2.Camera,
        waiting: list[tuple[str, str]],
        folder: Path,
        left: list[str],
        kept: list[str],
    ) -> None:
        """Downloads photos nobody asked for into `folder`, under their camera names.
        Never raises: a file that cannot be saved stays on the card."""
        for camera_folder, name in waiting:
            try:
                camera_file = self._fetch(
                    camera, camera_folder, name, time.monotonic() + _DOWNLOAD_WAIT_TIMEOUT_S
                )
                folder.mkdir(parents=True, exist_ok=True)
                path = _free_path(folder / name)
                _save_whole(camera_file, path)
            except Exception:
                get_logger().warning("camera file %s not saved apart", name, exc_info=True)
                left.append(name)
            else:
                kept.append(path.name)

    def skipped_files(self) -> list[str]:
        return list(self._skipped)

    def download_captured_files(self, destination_dir: Path) -> list[Path]:
        camera = self._require_camera()
        written: list[Path] = []
        self._skipped = []
        try:
            with self._command("wait for captured files"):
                self._download(camera, destination_dir, written)
        except gphoto2.GPhoto2Error as exc:
            _raise_for_gphoto_error(exc)
        except OSError as exc:
            raise CameraIOError(f"could not write the captured file: {exc}") from exc
        return written

    def _download(self, camera: gphoto2.Camera, destination_dir: Path, written: list[Path]) -> None:
        deadline = time.monotonic() + _DOWNLOAD_WAIT_TIMEOUT_S
        draining_until: float | None = None
        while True:
            now = time.monotonic()
            limit = deadline if draining_until is None else min(deadline, draining_until)
            remaining_s = limit - now
            if remaining_s <= 0:
                if draining_until is not None:
                    get_logger().warning(
                        "camera still sending events %.1f s after capture complete: "
                        "anything later is not downloaded",
                        _DRAIN_MAX_S,
                    )
                break
            poll_ms = _DOWNLOAD_POLL_MS if draining_until is None else _DRAIN_POLL_MS
            wait_ms = min(poll_ms, max(1, int(remaining_s * 1000)))
            try:
                event_type, event_data = camera.wait_for_event(wait_ms, self._context)
            except gphoto2.GPhoto2Error as exc:
                if not _is_busy(exc):
                    raise
                time.sleep(_BUSY_RETRY_DELAYS_S[0])
                continue
            if event_type == gphoto2.GP_EVENT_FILE_ADDED:
                if Path(event_data.name).suffix.lower() in _NON_RAW_SUFFIXES:
                    self._skipped.append(event_data.name)
                    get_logger().warning(
                        "camera file %s is not a RAW: left on the card", event_data.name
                    )
                    continue
                camera_file = self._fetch(camera, event_data.folder, event_data.name, deadline)
                local_path = _free_path(destination_dir / event_data.name)
                if local_path.name != event_data.name:
                    get_logger().warning(
                        "%s is already in the watched folder: the new file is saved as %s",
                        event_data.name,
                        local_path.name,
                    )
                    self._renamed.append((event_data.name, local_path.name))
                _save_whole(camera_file, local_path)
                written.append(local_path)
                complete = _complete_file(camera_file, local_path)
                if complete is not None:
                    self._complete.append(complete)
            elif event_type == gphoto2.GP_EVENT_CAPTURE_COMPLETE and (written or self._skipped):
                # The D750 reports FILE_ADDED before CAPTURE_COMPLETE, but a
                # RAW+JPEG body may announce its second file after it: drain
                # the events for a short window instead of stopping here.
                draining_until = time.monotonic() + _DRAIN_MAX_S
            elif event_type == gphoto2.GP_EVENT_TIMEOUT and draining_until is not None:
                break

    def _fetch(
        self, camera: gphoto2.Camera, folder: str, name: str, deadline: float
    ) -> gphoto2.CameraFile:
        """One file off the card into memory. A busy camera is asked again for
        this same file: its announcement is not repeated."""
        attempt = 0
        while True:
            camera_file = gphoto2.CameraFile()
            try:
                with self._command(f"file_get {name}"):
                    camera.file_get(
                        folder, name, gphoto2.GP_FILE_TYPE_NORMAL, camera_file, self._context
                    )
                return camera_file
            except gphoto2.GPhoto2Error as exc:
                if not _is_busy(exc):
                    raise
                delay = _BUSY_RETRY_DELAYS_S[min(attempt, len(_BUSY_RETRY_DELAYS_S) - 1)]
                attempt += 1
                if attempt > len(_BUSY_RETRY_DELAYS_S) and time.monotonic() + delay > deadline:
                    raise
                time.sleep(delay)

    def _require_camera(self) -> gphoto2.Camera:
        if self._camera is None:
            raise CameraNotFoundError("not connected")
        return self._camera
