"""Serializes all access to a `CameraBackend` onto one dedicated thread.

A `gphoto2.Camera` handle is not safe to use from more than one thread at
once — live view frame reads and the remote trigger must therefore share
a single command queue rather than run on separate threads. Callbacks
(`on_connected`, `on_disconnected`, `on_frame`, `on_capture_triggered`,
`on_capture_downloaded`, `on_error`, `on_live_view_recovery`,
`on_live_view_stopped`) are invoked from that background
thread; a GUI adapter is
responsible for marshalling them onto the Qt thread (e.g. via a `Signal`,
safe to emit cross-thread), never this module — it must not import
PySide6.
"""

from __future__ import annotations

import queue as queue_module
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path

from scanassistant.camera.backend import (
    CameraBackend,
    LiveViewFrame,
    image_quality_is_not_raw_only,
)
from scanassistant.camera.errors import (
    CODE_LIVE_VIEW_FAILED,
    CODE_NOT_DETECTED,
    CODE_NOT_RAW_ONLY,
    CODE_TRIGGER_FAILED,
    CODE_USB_BUSY,
    CameraBackendError,
    CameraBusyError,
    CameraError,
    CameraFrameError,
    CameraIOError,
    CameraLinkError,
    CameraNotFoundError,
)
from scanassistant.camera.live_stats import LiveViewStats
from scanassistant.camera.trace import CameraTrace, outcome_of
from scanassistant.journal.techlog import get_logger

# Backoff before each retry of `start_live_view()` after a transient PTP
# "device busy" error — the last `None` means "give up".
_LIVE_VIEW_RETRY_DELAYS_S: tuple[float | None, ...] = (0.5, 1.0, 2.0, None)

# Same idea for `connect()` — a fresh USB device (just replugged, or just
# released from a gvfs claim) can take a moment before `libgphoto2` can
# actually talk to it.
_CONNECT_RETRY_DELAYS_S: tuple[float | None, ...] = (0.5, 1.0, 2.0, None)

# Same transient PTP "device busy" condition `_LIVE_VIEW_RETRY_DELAYS_S`
# already retries for `start_live_view()` (well-documented Nikon firmware
# behavior, not a driver bug — see this error's own docstring) can just as
# well hit the remote trigger itself, especially right on the first shot of
# a session. Missing here for a long time: `trigger_capture()` raising
# `CameraBusyError` used to propagate straight out of `_handle_trigger`,
# past its own `except CameraIOError` (a sibling exception, not a
# superclass — never caught there) and into `_handle_command`'s outer
# defensive `except Exception`, which only logs it — no retry, no
# `on_error`, nothing the operator could see. The shutter (and sometimes
# the mirror) would fire while the app showed nothing at all, until an
# operator's own repeated manual presses happened to land outside the
# firmware's busy window.
_TRIGGER_RETRY_DELAYS_S: tuple[float | None, ...] = (0.5, 1.0, 2.0, None)

# After a shot the live view is closed and opened again: on the D750 the frames
# can keep arriving while the image no longer changes. The restart follows the
# download at once, which is when a new image was observed on the camera, and
# waits for the last shot when several are queued. Should the image still not
# change (same JPEG for this long and at least this many frames: the camera
# repeats an image up to 3 times at high zoom, and for about half a second
# during an exposure), live view is restarted once more with a pause between
# closing and opening, as a manual close and reopen does; then the recovery
# below takes over.
_LIVE_VIEW_RESTART_DELAY_S = 1.5
_FROZEN_IMAGE_AFTER_S = 2.0
_FROZEN_IMAGE_MIN_FRAMES = 8

_LIVE_VIEW_POLL_INTERVAL_S = 0.01  # while live view is on, between frame attempts

# How long a run of consecutive frame-read failures is tolerated before
# actually disconnecting. Confirmed on the real D750: the read right after
# a trigger_capture() (mirror cycling, the event-driven download wait)
# fails outright a few times before the stream picks back up on its own —
# indistinguishable, from a single failure, from the camera having actually
# left the USB port. A short grace window rides out the former without
# meaningfully delaying detection of the latter.
#
# Widened from the original 3.0s: reported in real use as live view going
# dark on every single capture, staying off until the operator noticed and
# pressed L again (`start_live_view` is deliberately manual-only, never
# auto-resumed — `gui.screens.capture.toggle_live_view`'s own docstring) —
# i.e. reads were still failing past 3s on a real trigger often enough to
# actually disconnect, not just the brief blip this was tuned against.
# Comfortably under both the camera thread's own post-trigger download
# wait (`camera.gphoto_backend._DOWNLOAD_WAIT_TIMEOUT_S`, 10s — reads
# aren't even attempted during that wait, so none of it counts against
# this grace window) and the GUI's overall capture-trigger deadline
# (`gui.screens.capture._CAPTURE_TRIGGER_TIMEOUT_S`, 15s).
_READ_FAILURE_GRACE_S = 8.0

# Live view that cannot be read. A frame the camera sends empty or cut short
# is dropped (the last image stays on screen) and the next one is read, with
# nothing shown to the operator; real journals show such frames isolated or
# in short runs after a trigger. A run with no valid frame for this long is
# no longer a blip (several times longer than a post-trigger run, still short
# enough to be noticed on screen): live view is then stopped and started again
# on the camera, up to `len(_RECOVERY_PAUSES_S)` times, each after the pause
# listed (the camera needs a moment to settle between the two). If none gives
# a readable frame, live view stops with a banner. The same path handles an
# unexpected exception in the read loop. The attempt counter starts over once
# frames have flowed for `_RECOVERY_RESET_AFTER_S`.
_UNREADABLE_RECOVERY_AFTER_S = 4.0
_RECOVERY_PAUSES_S: tuple[float, ...] = (1.0, 2.0, 3.0)
_RECOVERY_RESET_AFTER_S = 30.0
# No recovery attempt and no stop within this long after a trigger: the
# post-trigger restart owns the live view then, and reads are expected to
# fail for a while.
_POST_TRIGGER_QUIET_S = 20.0
_PRESENCE_PROBE_INTERVAL_S = 0.25  # between USB presence checks during a recovery pause
_CRASH_BACKOFF_S = 0.05  # pause after an unexpected exception, never a busy loop

# Pause before the next read after an unreadable frame or a failed read:
# asking again at once only adds load on a busy camera. Grows with each one in
# a row.
_UNREADABLE_PAUSES_S: tuple[float, ...] = (0.1, 0.2, 0.35, 0.5)

_BUS_PROBE_INTERVAL_S = 0.5  # USB presence checks after a failure, until the camera is back
_FAILURE_WINDOW_S = 60.0  # how far back the failure summary counts
_BUS_PROBE_SLOW_AFTER_S = 60.0  # a camera gone this long is checked less often
_BUS_PROBE_SLOW_INTERVAL_S = 2.0

# Session upkeep. While connected, the USB number of the camera is checked (no
# camera traffic) so that an unplugged or power-cycled body is noticed even with
# live view off. A lost session is reopened on its own; on a camera that did not
# leave the bus, at most `_MAX_REOPENS` times per `_REOPEN_WINDOW_S`.
_SESSION_CHECK_INTERVAL_S = 2.0
_RECONNECT_SETTLE_S = 0.5  # a device just listed is not ready at once
_LINK_RETRY_DELAY_S = 0.3  # before the single retry of a command after an I/O error
_MAX_REOPENS = 3
_REOPEN_WINDOW_S = 60.0

# A Nikon body under computer control ignores its dials and menus. Control is
# given back once live view is closed and nothing else is asked for, a short
# moment after the last operation (a command queued meanwhile goes first, and
# the body answers "busy" right after an opening or a closing). A busy body is
# asked again a few times, then left as it is.
_RELEASE_DELAY_S = 0.3
_RELEASE_RETRY_DELAYS_S: tuple[float, ...] = (0.3, 0.6, 1.2)

# An unexpected exception anywhere in the camera thread is logged and shown once
# per incident, then the loop goes on after a growing pause.
_FAULT_PAUSES_S: tuple[float, ...] = (0.1, 0.5, 1.0, 2.0, 5.0)
_FAULT_INCIDENT_GAP_S = 30.0  # this long without a fault ends the incident


@dataclass
class _Failure:
    """One failure of the camera link, open until the camera answers again."""

    at: float
    disconnected: bool = False
    absent_since: float | None = None
    absent_s: float = 0.0
    seen_absent: bool = False
    attempts: int = 0


class _Command(Enum):
    CONNECT = auto()
    RECONNECT = auto()
    DISCONNECT = auto()
    CHECK_CARD = auto()
    START_LIVE_VIEW = auto()
    STOP_LIVE_VIEW = auto()
    SET_LIVE_VIEW_ZOOM = auto()
    TRIGGER_CAPTURE = auto()
    SHUTDOWN = auto()


class CameraController:
    def __init__(
        self,
        backend: CameraBackend,
        *,
        capture_target: str = "card",
        on_connected: Callable[[], None] | None = None,
        on_disconnected: Callable[[], None] | None = None,
        on_frame: Callable[[LiveViewFrame], None] | None = None,
        on_capture_triggered: Callable[[], None] | None = None,
        on_capture_downloaded: Callable[[list[Path]], None] | None = None,
        on_error: Callable[[CameraError], None] | None = None,
        on_trigger_done: Callable[[object, list[Path] | None], None] | None = None,
        on_live_view_recovery: Callable[[int, int, str], None] | None = None,
        on_live_view_stopped: Callable[[str], None] | None = None,
        on_file_renamed: Callable[[str, str], None] | None = None,
        on_files_left: Callable[[list[str], bool, str], None] | None = None,
        on_files_set_aside: Callable[[list[str], list[str], str], None] | None = None,
        on_files_complete: Callable[[list[tuple[Path, int, float]]], None] | None = None,
        trace: CameraTrace | None = None,
    ) -> None:
        self._backend = backend
        if trace is None:
            trace = getattr(backend, "trace", None) or CameraTrace()
        self._trace = trace
        # What the camera is believed to be doing, to skip commands that would
        # change nothing. `None`: unknown (error, fault), so send the command.
        self._view_open: bool | None = None
        self._zoom_active: int | None = None
        self._next_read_at = 0.0
        self._unreadable_in_a_row = 0
        # For the failure summary.
        self._operation = "none"
        self._failure: _Failure | None = None
        self._last_good_frame_at: float | None = None
        self._unreadable_times: deque[float] = deque(maxlen=1000)
        self._recovery_times: deque[float] = deque(maxlen=100)
        self._next_bus_probe_at = 0.0
        # Session upkeep.
        self._session_address: str | None = None
        self._camera_identity: str | None = None  # of the last session's body
        self._next_session_check_at = 0.0
        self._reconnect_at: float | None = None
        self._reconnect_needs_settle = False
        self._reopen_times: deque[float] = deque(maxlen=_MAX_REOPENS)
        # Control mode of the body: when to give it back, and whether it can be.
        self._release_at: float | None = None
        self._release_attempts = 0
        self._release_supported = True
        self._live_view_wanted = False  # opened by the operator and not closed since
        self._resume_live_view = False  # reopen it with the next session
        self._capture_target = capture_target
        self._on_connected = on_connected
        self._on_disconnected = on_disconnected
        self._on_frame = on_frame
        self._on_capture_triggered = on_capture_triggered
        self._on_capture_downloaded = on_capture_downloaded
        self._on_error = on_error
        self._on_trigger_done = on_trigger_done
        self._on_files_left = on_files_left
        self._on_files_set_aside = on_files_set_aside
        self._on_files_complete = on_files_complete
        # One token per queued trigger, handed back with what it downloaded.
        self._trigger_tokens: deque[object] = deque()
        self._downloaded: list[Path] | None = None
        self._on_live_view_recovery = on_live_view_recovery
        self._on_live_view_stopped = on_live_view_stopped
        self._on_file_renamed = on_file_renamed
        self._stop_requested = threading.Event()  # cuts a fault pause short
        self._last_fault_at: float | None = None
        self._faults = 0

        self._commands: queue_module.Queue[_Command] = queue_module.Queue()
        self._connected = False
        self._fps_lock = threading.Lock()
        self._fps: int | None = None
        self._last_frame_at = 0.0
        self._read_failures_since: float | None = None
        self._unreadable_since: float | None = None
        self._crash_logged = False
        self._recovery_attempts = 0
        self._recovery_awaiting_frame = False
        self._recovery_restart_at: float | None = None
        self._last_recovery_at = 0.0
        self._last_trigger_done_at = float("-inf")
        self._restart_owed = False  # a shot was fired, live view not reopened yet
        self._feed_has_varied = False
        self._previous_crc = 0
        self._frozen_watch = 0  # 0: off; 1: after a shot; 2: after the second restart
        self._reset_frozen_run()
        self._stats = LiveViewStats()
        self._last_error_signature: tuple[str, tuple[tuple[str, object], ...]] | None = None
        self._download_folder_lock = threading.Lock()
        self._download_folder: Path | None = None
        self._aside_folder: Path | None = None
        self._zoom_level_lock = threading.Lock()
        self._zoom_level_requested = 0
        self._zoom_level_pending = False
        self._next_presence_probe_at = 0.0
        self._thread = threading.Thread(target=self._run, name="scanassistant-camera", daemon=True)
        self._thread.start()

    # --- public API: each call only enqueues a command, never blocks on
    # the hardware itself, so it is always safe to call from the Qt thread.

    def connect(self) -> None:
        self._commands.put(_Command.CONNECT)

    def reconnect(self) -> None:
        """Closes the current session, if any, and opens a new one: an explicit
        request of the operator, whose failure is reported again."""
        self._commands.put(_Command.RECONNECT)

    def disconnect(self) -> None:
        self._commands.put(_Command.DISCONNECT)

    def start_live_view(self) -> None:
        self._commands.put(_Command.START_LIVE_VIEW)

    def stop_live_view(self) -> None:
        self._commands.put(_Command.STOP_LIVE_VIEW)

    def set_live_view_zoom_level(self, level: int) -> None:
        # Only the latest request ever matters (a rapid succession of wheel
        # notches only needs the backend to end up at the last level asked
        # for) — `_zoom_level_pending` keeps a fast scroll from piling up
        # redundant queue entries once one is already in flight. Matters
        # more here than it first looks: each of these is a real PTP round
        # trip, slow enough over USB2 to noticeably stall live view frame
        # delivery if several pile up back-to-back.
        with self._zoom_level_lock:
            self._zoom_level_requested = level
            if self._zoom_level_pending:
                return
            self._zoom_level_pending = True
        self._commands.put(_Command.SET_LIVE_VIEW_ZOOM)

    def trigger_capture(self, token: object = None) -> None:
        """Queues one shot. `on_trigger_done(token, files)` follows, once per call:
        `files` downloaded (empty when the shot failed or brought nothing), None
        when this controller downloads nothing."""
        self._trigger_tokens.append(token)
        self._commands.put(_Command.TRIGGER_CAPTURE)

    def check_card(self) -> None:
        """Looks for a photo announced by the camera and never downloaded.
        `on_files_left(names, True, error)` follows, even with nothing found."""
        self._commands.put(_Command.CHECK_CARD)

    def _report_left(self, asked: bool) -> None:
        """Empties the camera's event queue; never raises, a shot goes on without it."""
        discard = getattr(self._backend, "discard_pending_events", None)
        left: list[str] = []
        error = ""
        if discard is not None and self._connected:
            try:
                discard(left)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                get_logger().warning("could not empty the camera event queue: %s", error)
        if left:
            get_logger().warning("left on the camera card: %s", ", ".join(left))
        if asked or left or error:
            self._notify(self._on_files_left, left, asked, error)

    def _set_aside_waiting(self) -> None:
        """Before a shot: a photo already waiting on the camera was not asked by it
        and must not take its name. `on_files_set_aside(saved, left, error)` follows
        when there was one, or when the camera could not be asked. Never raises."""
        with self._download_folder_lock:
            aside = None if self._download_folder is None else self._aside_folder
        discard = getattr(self._backend, "discard_pending_events", None)
        if aside is None or discard is None:
            return
        saved: list[str] = []
        left: list[str] = []
        error = ""
        try:
            discard(left, keep_in=aside, kept=saved)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            get_logger().warning("could not empty the camera event queue: %s", error)
        if saved:
            get_logger().warning("photo(s) saved in %s: %s", aside, ", ".join(saved))
        if left:
            get_logger().warning("left on the camera card: %s", ", ".join(left))
        if saved or left or error:
            self._notify(self._on_files_set_aside, saved, left, error)

    def set_live_view_fps(self, fps: int | None) -> None:
        with self._fps_lock:
            self._fps = fps

    def set_download_folder(self, folder: Path | None, *, aside: Path | None = None) -> None:
        """Where a captured file gets downloaded to, over the same PTP
        session, right after the shutter fires — normally the campaign's
        watched folder, set on capture start and cleared back to `None` on
        shutdown. `None` means "don't even try": `trigger_capture` still
        fires the shutter, but nothing is downloaded. `aside`: where a photo
        that no shot asked for is saved, outside the watched folder."""
        with self._download_folder_lock:
            self._download_folder = folder
            self._aside_folder = aside

    def is_connected(self) -> bool:
        """Best-effort snapshot — set only from the camera thread; a caller
        may briefly observe a stale value, never a torn one (plain `bool`
        assignment)."""
        return self._connected

    def shutdown(self) -> None:
        """Blocks until the camera thread has released the device."""
        self._stop_requested.set()
        self._commands.put(_Command.SHUTDOWN)
        self._thread.join(timeout=5.0)

    # --- background thread

    def _run(self) -> None:
        live_view_active = False
        try:
            while True:
                # Each step is guarded on its own: a step that keeps failing
                # must neither kill the thread nor keep commands from being served.
                try:
                    live_view_active = self._watch_session(live_view_active)
                except Exception as exc:
                    self._report_fault(exc)
                try:
                    timeout = self._wait_timeout(live_view_active)
                except Exception as exc:
                    self._report_fault(exc)
                    timeout = _SESSION_CHECK_INTERVAL_S
                try:
                    command = self._commands.get(timeout=timeout)
                except queue_module.Empty:
                    command = None
                if command is _Command.SHUTDOWN:
                    return
                try:
                    self._probe_bus_if_due()
                except Exception as exc:
                    self._report_fault(exc)
                try:
                    if command is not None:
                        live_view_active = self._handle_command(command, live_view_active)
                        live_view_active = self._restart_after_shot(live_view_active)
                    elif live_view_active:
                        try:
                            live_view_active = self._read_and_emit_frame()
                        except Exception as exc:  # recovery of the live view first
                            live_view_active = self._handle_read_crash(exc)
                        self._log_stats_if_due()
                    else:
                        self._release_control_if_due()
                except Exception as exc:
                    self._report_fault(exc)
                self._operation = "none"
                if not self._connected:
                    live_view_active = False
        finally:
            if self._connected:
                try:
                    self._safe_disconnect(failed=False)
                except Exception:
                    get_logger().exception("camera could not be released")

    def _report_fault(self, exc: Exception) -> None:
        """An exception nothing else handled: logged and put on the banner once
        per incident, then a pause (cut short by `shutdown`)."""
        now = time.monotonic()
        new = self._last_fault_at is None or now - self._last_fault_at >= _FAULT_INCIDENT_GAP_S
        self._last_fault_at = now
        self._faults = 1 if new else self._faults + 1
        if new:
            get_logger().error("camera thread fault, going on", exc_info=exc)
            self._trace.dump(f"camera thread fault: {type(exc).__name__}")
            if self._on_error is not None:
                try:
                    self._on_error(CameraError(CODE_LIVE_VIEW_FAILED, {"fault": True}))
                except Exception:
                    get_logger().exception("camera fault could not be shown")
        else:
            get_logger().debug("camera thread fault again (%d)", self._faults, exc_info=exc)
        self._stop_requested.wait(_FAULT_PAUSES_S[min(self._faults, len(_FAULT_PAUSES_S)) - 1])

    def _notify(self, callback: Callable[..., None] | None, *args: object) -> None:
        """A failing subscriber never leaves the camera handling half done."""
        if callback is None:
            return
        try:
            callback(*args)
        except Exception as exc:
            self._report_fault(exc)

    def _wait_timeout(self, live_view_active: bool) -> float | None:
        """How long the thread may sleep for a command. `None`: nothing to watch."""
        if live_view_active:
            return _LIVE_VIEW_POLL_INTERVAL_S
        if self._connected:
            if self._release_at is None:
                return _SESSION_CHECK_INTERVAL_S
            return min(_SESSION_CHECK_INTERVAL_S, max(0.0, self._release_at - time.monotonic()))
        if self._reconnect_at is not None:
            return max(0.01, self._reconnect_at - time.monotonic())
        if self._failure is not None:
            return self._bus_probe_interval()
        return None

    def _handle_command(self, command: _Command, live_view_active: bool) -> bool:
        try:
            if command is _Command.CONNECT:
                return self._connect_and_resume(live_view_active)
            if command is _Command.RECONNECT:
                if self._connected:
                    self._resume_live_view = self._live_view_wanted
                    self._safe_disconnect(failed=False)
                self._last_error_signature = None
                self._camera_identity = None
                self._reopen_times.clear()
                return self._connect_and_resume(False)
            if command is _Command.DISCONNECT:
                self._trace.note("disconnect requested")
                self._live_view_wanted = self._resume_live_view = False
                self._reconnect_at = self._failure = None
                self._last_error_signature = None
                self._camera_identity = None
                self._safe_disconnect(failed=False)
                return False
            if command is _Command.START_LIVE_VIEW:
                live_view_active = self._renew_if_gone(live_view_active)
                if live_view_active and self._view_open and self._recovery_restart_at is None:
                    return True  # already open and delivering: nothing to ask the camera
                self._reset_live_view_faults()
                return self._handle_start_live_view()
            if command is _Command.STOP_LIVE_VIEW:
                self._live_view_wanted = self._resume_live_view = False
                live_view_active = self._renew_if_gone(live_view_active)
                if live_view_active:
                    self._log_stats_summary()
                    if self._view_open is not False:
                        self._close_live_view()
                        self._check_link(retry=self._backend.stop_live_view)
                    self._release_later()
                self._reset_live_view_faults()
                return False
            if command is _Command.SET_LIVE_VIEW_ZOOM:
                with self._zoom_level_lock:
                    level = self._zoom_level_requested
                    self._zoom_level_pending = False
                live_view_active = self._renew_if_gone(live_view_active)
                # Refused with live view closed ([-2]), and that refusal makes the
                # backend read the whole configuration from then on: seconds lost.
                if self._connected and live_view_active and level != self._zoom_active:
                    self._operation = "live view zoom"

                    def zoom() -> object:
                        return self._backend.set_live_view_zoom_level(level)

                    taken = self._safe_call(zoom)
                    self._zoom_active = None if taken is False else level
                    self._check_link(retry=zoom)
                return live_view_active
            if command is _Command.CHECK_CARD:
                self._report_left(asked=True)
                return live_view_active
            if command is _Command.TRIGGER_CAPTURE:
                token = self._trigger_tokens.popleft() if self._trigger_tokens else None
                self._downloaded = []
                try:
                    # A token marks a shot whose file is bound to a name: nothing
                    # older may come with it.
                    return self._handle_trigger(
                        self._renew_if_gone(live_view_active), check_card=token is not None
                    )
                finally:
                    self._notify(self._on_trigger_done, token, self._downloaded)
                    # After the answer: the screen has settled the shot by then.
                    self._report_complete_files()
        except Exception as exc:  # defensive: a bug here must not kill the thread
            get_logger().warning("camera command %s crashed unexpectedly", command)
            self._report_fault(exc)
        return live_view_active

    # --- session upkeep

    def _connect_and_resume(self, live_view_active: bool) -> bool:
        """Opens a session, replacing a dead one, then reopens live view when it
        was open at the time of the loss."""
        if self._connected and self._session_gone():
            self._resume_live_view = self._live_view_wanted
            self._safe_disconnect(reason="session no longer valid")
            live_view_active = False
        self._handle_connect()
        if not self._connected:
            return False
        if not self._resume_live_view:
            return live_view_active
        self._resume_live_view = False
        self._live_view_wanted = False  # a restart that fails is not tried again
        self._reset_live_view_faults()
        return self._handle_start_live_view()

    def _renew_if_gone(self, live_view_active: bool) -> bool:
        """Before a command: a session whose camera left or came back under a
        new number is replaced first."""
        if not self._connected or not self._session_gone():
            return live_view_active
        self._lose_session("camera left the USB bus or changed number")
        if not self._probe_bus():
            return False
        return self._connect_and_resume(False)

    def _watch_session(self, live_view_active: bool) -> bool:
        """Periodic checks, without any camera traffic: notices a camera gone
        while nothing is asked of it, and reopens a lost session."""
        now = time.monotonic()
        if self._connected:
            if now >= self._next_session_check_at:
                self._next_session_check_at = now + _SESSION_CHECK_INTERVAL_S
                if self._session_gone():
                    self._lose_session("camera left the USB bus or changed number")
                    return False
            return live_view_active
        if self._reconnect_at is None or now < self._reconnect_at:
            return live_view_active
        if not self._probe_bus():
            self._reconnect_needs_settle = True
            self._reconnect_at = now + self._bus_probe_interval()
        elif self._reconnect_needs_settle:
            self._reconnect_needs_settle = False
            self._reconnect_at = now + _RECONNECT_SETTLE_S
        else:
            self._reconnect_at = None
            return self._connect_and_resume(False)
        return live_view_active

    def _take_link_error(self) -> CameraLinkError | None:
        take = getattr(self._backend, "take_link_error", None)
        return None if take is None else take()

    def _usb_devices(self) -> dict[str, str] | None:
        probe = getattr(self._backend, "camera_devices", None)
        if probe is None:
            return None
        try:
            return probe()
        except Exception:
            get_logger().warning("camera address probe failed", exc_info=True)
            return None

    def _record_session_camera(self) -> None:
        """Number and identity of the body just opened: only that one is watched,
        whatever else is plugged in or out."""
        self._session_address = None
        read = getattr(self._backend, "session_address", None)
        try:
            address = None if read is None else read()
        except Exception:
            get_logger().warning("camera address unknown", exc_info=True)
            return
        devices = self._usb_devices()
        if address is not None and devices and address in devices:
            self._session_address = address
            self._camera_identity = devices[address]

    def _session_gone(self) -> bool:
        """The camera the session was opened on is no longer on the bus. `False`
        whenever it cannot tell."""
        if not self._probe_bus():
            return True
        if self._session_address is None:
            return False
        devices = self._usb_devices()
        return devices is not None and self._session_address not in devices

    def _check_link(self, retry: Callable[[], object] | None = None) -> None:
        """To call after a command. A link failure on a camera still there gets
        one short retry (`retry`), then the session is closed and reopened."""
        error = self._take_link_error()
        if error is None or not self._connected:
            return
        if retry is not None and not error.dead and not self._session_gone():
            time.sleep(_LINK_RETRY_DELAY_S)
            self._safe_call(retry)
            error = self._take_link_error()
            if error is None:
                return
        self._lose_session(str(error))

    def _lose_session(self, reason: str) -> None:
        """Closes a session that no longer works and plans the next one."""
        self._resume_live_view = self._live_view_wanted
        # Unplugged or power-cycled: a new situation, not a link that keeps failing.
        replugged = self._session_gone()
        self._safe_disconnect(reason=reason)
        now = time.monotonic()
        if not self._probe_bus():
            self._reconnect_at = now + self._bus_probe_interval()
            self._reconnect_needs_settle = True
            self._emit_error(CODE_NOT_DETECTED, {})
            return
        recent = [at for at in self._reopen_times if now - at < _REOPEN_WINDOW_S]
        if replugged or len(recent) < _MAX_REOPENS:
            if not replugged:
                self._reopen_times.append(now)
            self._reconnect_at = now + _RECONNECT_SETTLE_S
            self._reconnect_needs_settle = False
            return
        # Still there but failing again and again: left to the slower retries
        # of the interface and to the operator.
        get_logger().error("camera session reopened %d times, giving up", len(recent))
        self._reconnect_at = None
        resume, self._resume_live_view = self._resume_live_view, False
        self._emit_error(CODE_NOT_DETECTED, {"reason": reason})
        if resume:
            self._notify_stopped(reason)

    def _handle_connect(self) -> None:
        if self._connected:
            # Idempotent: callers (the initial connect attempt, `start()`
            # calling it again on every capture-session entry, the
            # periodic auto-reconnect poll) don't have to track whether a
            # previous attempt already succeeded — reconnecting for real
            # would create a second `gphoto2.Camera()` without the first
            # one ever being released.
            return
        # Same reasoning as `_handle_start_live_view`'s retry: a single
        # failed attempt right after the USB device shows up (still
        # settling, a just-killed gvfs claim not fully released yet...) is
        # far more common in practice than the camera being genuinely
        # absent — retrying here is what used to require the operator to
        # notice the error and click Capture ▸ Release camera themselves.
        self._operation = "connect"
        for delay in _CONNECT_RETRY_DELAYS_S:
            if self._failure is not None:
                self._failure.attempts += 1
                self._probe_bus()
            try:
                self._backend.connect()
            except CameraBusyError:
                if delay is None:
                    self._emit_error(CODE_USB_BUSY, {})
                    return
                time.sleep(delay)
                continue
            except CameraNotFoundError:
                if delay is None:
                    self._emit_error(CODE_NOT_DETECTED, {})
                    return
                time.sleep(delay)
                continue
            except CameraIOError as exc:
                if delay is None:
                    self._emit_error(CODE_NOT_DETECTED, {"reason": str(exc)})
                    return
                time.sleep(delay)
                continue
            self._connected = True
            self._last_error_signature = None
            self._view_open = None
            self._zoom_active = None
            self._record_session_camera()
            self._next_session_check_at = time.monotonic() + _SESSION_CHECK_INTERVAL_S
            self._reconnect_at = None
            self._take_link_error()
            self._probe_bus()
            self._end_failure()
            self._confirm_capture_target()
            self._notify(self._on_connected)
            self._check_image_quality()
            self._log_battery()
            error = self._take_link_error()
            if error is not None and (error.dead or self._session_gone()):
                self._lose_session(str(error))
                return
            self._release_supported = True
            self._release_later()
            return

    # --- control of the body ------------------------------------------------------

    def _release_later(self) -> None:
        """An operation may have taken control of the body: give it back once idle."""
        self._release_at = time.monotonic() + _RELEASE_DELAY_S
        self._release_attempts = 0

    def _release_control_if_due(self) -> None:
        """Best effort, with live view closed: a failure is only logged."""
        if self._release_at is None or not self._connected or time.monotonic() < self._release_at:
            return
        self._release_at = None
        if not self._release_supported:
            return
        self._operation = "release control"
        try:
            self._release_supported = self._backend.release_control()
            if not self._release_supported:
                get_logger().info("this camera has no control mode setting: left as it is")
        except CameraBusyError:
            if self._release_attempts < len(_RELEASE_RETRY_DELAYS_S):
                pause = _RELEASE_RETRY_DELAYS_S[self._release_attempts]
                self._release_at = time.monotonic() + pause
                self._release_attempts += 1
            else:
                get_logger().warning("camera still busy: its dials stay locked for now")
        except Exception as exc:  # never worth a banner or a new session
            get_logger().warning("camera control could not be given back: %s", exc)

    def _check_image_quality(self) -> None:
        """Warns when the body is not on RAW only: a RAW+JPEG shot would
        leave its JPEG on the card, outside the campaign."""
        try:
            quality = self._backend.read_image_quality()
        except Exception:  # best-effort: must never block the connection
            get_logger().warning("could not read imagequality on connect", exc_info=True)
            return
        if quality is not None and image_quality_is_not_raw_only(quality):
            self._emit_error(CODE_NOT_RAW_ONLY, {"reason": "image_quality", "quality": quality})

    def _confirm_capture_target(self) -> None:
        try:
            effective = self._backend.set_capture_target(self._capture_target)
        except CameraBackendError:
            get_logger().warning("could not set capturetarget=%s on connect", self._capture_target)
            return
        if effective != self._capture_target:
            get_logger().warning(
                "camera reports capturetarget=%s after requesting %s — "
                "captured files may not follow the usual ingestion path",
                effective,
                self._capture_target,
            )

    def _handle_start_live_view(self) -> bool:
        if not self._connected:
            self._emit_error(CODE_NOT_DETECTED, {})
            return False
        self._operation = "live view start"
        self._zoom_active = None
        self._release_later()  # done only if live view ends up closed
        link_retried = False
        for delay in _LIVE_VIEW_RETRY_DELAYS_S:
            try:
                self._backend.start_live_view()
                self._take_link_error()
                self._live_view_wanted = True
                self._view_open = True
                self._reset_read_pause()
                self._last_frame_at = 0.0
                self._stats.start(time.monotonic())
                self._reset_frozen_run()
                self._restore_zoom()
                return True
            except CameraBusyError:
                if delay is None:
                    self._emit_error(CODE_LIVE_VIEW_FAILED, {"reason": "device_busy"})
                    return False
                time.sleep(delay)
            except (CameraIOError, CameraNotFoundError) as exc:
                error = self._take_link_error()
                gone = self._session_gone()
                if error is not None and not (error.dead or gone or link_retried):
                    link_retried = True
                    time.sleep(_LINK_RETRY_DELAY_S)
                    continue
                self._emit_error(CODE_LIVE_VIEW_FAILED, {"reason": str(exc)})
                if error is not None or gone:
                    self._lose_session(str(exc))
                return False
        return False

    def _handle_trigger(self, live_view_active: bool, *, check_card: bool = False) -> bool:
        """Returns the live-view-active state to carry forward. A shot can leave
        the live view feed frozen (frames without error, image never changing):
        the restart that unsticks it is noted here, done by `_restart_after_shot`."""
        if not self._connected:
            self._emit_error(CODE_NOT_DETECTED, {})
            return live_view_active
        self._operation = "trigger capture"
        self._release_later()
        if check_card:
            self._report_left(asked=False)
        else:
            self._set_aside_waiting()
        for delay in _TRIGGER_RETRY_DELAYS_S:
            try:
                self._backend.trigger_capture()
            except CameraBusyError:
                if delay is None:
                    self._emit_error(CODE_TRIGGER_FAILED, {"reason": "device_busy"})
                    return live_view_active
                time.sleep(delay)
                continue
            except (CameraIOError, CameraNotFoundError) as exc:
                # The shutter is never fired again on its own.
                self._emit_error(CODE_TRIGGER_FAILED, {"reason": str(exc)})
                self._check_link()
                return live_view_active
            break
        self._notify(self._on_capture_triggered)
        self._take_link_error()
        self._download_after_trigger()
        self._report_renamed()
        try:
            self._check_link()
            if not self._connected:
                return False
            self._restart_owed = live_view_active
            self._frozen_watch = 0
            return live_view_active
        finally:
            # The restart to come owns the live view: no recovery attempt can
            # start from a fault seen before it, nor during the quiet period.
            self._recovery_restart_at = None
            self._unreadable_since = None
            self._last_trigger_done_at = time.monotonic()
            self._release_later()  # counted from the end of the download

    def _restart_after_shot(self, live_view_active: bool) -> bool:
        """Closes and reopens live view after the last shot of the queue, however
        that last one ended."""
        if not self._restart_owed or self._trigger_tokens:
            return live_view_active
        self._restart_owed = False
        if not live_view_active or not self._connected:
            return live_view_active
        self._operation = "live view restart"
        self._log_stats_summary()
        self._close_live_view()
        if self._handle_start_live_view():
            self._frozen_watch = 1
            return True
        # `_handle_start_live_view` already put its own error on the banner.
        if self._connected:
            self._notify_stopped("restart after a shot failed")
        return False

    def _report_complete_files(self) -> None:
        """Files the last download wrote whole, with their size and time on disk."""
        take = getattr(self._backend, "take_complete_files", None)
        files = [] if take is None else take()
        if files:
            self._notify(self._on_files_complete, files)

    def _download_after_trigger(self) -> None:
        with self._download_folder_lock:
            folder = self._download_folder
        if folder is None:
            self._downloaded = None
            return
        try:
            downloaded = self._backend.download_captured_files(folder)
            skipped = self._backend.skipped_files()
        except (CameraIOError, CameraNotFoundError, CameraBusyError) as exc:
            # Not surfaced as its own error banner: a silent "nothing
            # downloaded" is indistinguishable, from the GUI's side, from
            # the camera never having produced a file at all — the
            # existing watched-folder deadline already covers both.
            get_logger().warning("download after capture failed: %s", exc)
            return
        if skipped:
            self._emit_error(CODE_NOT_RAW_ONLY, {"reason": "non_raw_file", "files": skipped})
        self._downloaded = list(downloaded)
        if not downloaded:
            # No exception, but nothing arrived either — the camera never
            # sent a FILE_ADDED event within the wait budget. Same
            # non-banner treatment as the exception case above, but this
            # silent-timeout path previously logged nothing at all, making
            # it indistinguishable after the fact from a download that
            # simply never got attempted.
            get_logger().warning("download after capture received no files")
            return
        self._notify(self._on_capture_downloaded, downloaded)

    def _report_renamed(self) -> None:
        take = getattr(self._backend, "take_renamed_files", None)
        for original, saved in [] if take is None else take():
            self._notify(self._on_file_renamed, original, saved)

    def _read_and_emit_frame(self) -> bool:
        """Returns whether live view is still active — a run of failures
        sustained past `_READ_FAILURE_GRACE_S` ends it (see below), a run of
        unreadable frames is handled by `_note_unreadable`, everything else
        keeps it going."""
        now = time.monotonic()
        if self._recovery_restart_at is not None:
            return self._continue_recovery(now)
        with self._fps_lock:
            fps = self._fps
        interval = 0.0 if fps is None else 1.0 / fps
        if now - self._last_frame_at < interval or now < self._next_read_at:
            return True
        self._operation = "frame read"
        try:
            frame = self._timed_read()
        except CameraFrameError as exc:
            # The link is fine, this one payload is not: skipped, the last
            # image stays displayed, the operator is told nothing.
            self._stats.record_unreadable(exc.size)
            self._view_open = None
            now = time.monotonic()
            self._unreadable_times.append(now)
            active = self._note_unreadable(now, str(exc))
            since = self._unreadable_since
            self._pause_reads(now, None if since is None else since + _UNREADABLE_RECOVERY_AFTER_S)
            return active
        except (CameraIOError, CameraNotFoundError) as exc:
            self._stats.record_failure()
            self._view_open = None
            error = self._take_link_error()
            self._emit_error(CODE_LIVE_VIEW_FAILED, {"reason": str(exc)})
            if (error is not None and error.dead) or self._session_gone():
                self._read_failures_since = None
                self._log_stats_summary()
                self._lose_session(str(exc))
                return False
            now = time.monotonic()
            if self._read_failures_since is None:
                self._read_failures_since = now
            elif now - self._read_failures_since >= _READ_FAILURE_GRACE_S:
                # Sustained failure, not a momentary blip right after a
                # trigger — the camera itself is gone from the USB port
                # (unplugged, re-enumerated to a new address, put itself to
                # sleep...). Retrying forever at the live-view poll rate
                # left the controller stuck believing it was still
                # connected — actually dropping the connection here lets
                # the existing reconnect poll
                # (`CaptureScreen._camera_reconnect_timer`) pick it back up
                # on its own once the device is reachable again, instead of
                # requiring the operator to restart the app.
                self._read_failures_since = None
                self._log_stats_summary()
                self._lose_session(str(exc))
                return False
            self._pause_reads(now, self._read_failures_since + _READ_FAILURE_GRACE_S)
            return True
        self._view_open = True
        self._read_failures_since = None
        self._last_error_signature = None
        self._last_frame_at = time.monotonic()
        self._note_valid_frame(self._last_frame_at, frame)
        if self._on_frame is not None:
            self._on_frame(frame)
        return self._check_frozen_image(frame.source_crc)

    def _timed_read(self) -> LiveViewFrame:
        """One live view read, its duration and result kept for the logs."""
        started = time.monotonic()
        outcome = "ok"
        try:
            return self._backend.read_preview_frame()
        except CameraFrameError:
            outcome = "unreadable"
            raise
        except Exception as exc:
            outcome = outcome_of(exc)
            raise
        finally:
            duration = time.monotonic() - started
            self._stats.record_duration(duration)
            self._trace.frame(duration * 1000, outcome)

    def _pause_reads(self, now: float, due: float | None) -> None:
        """Delays the next read, without blocking the command queue and never
        past `due`, when the automatic recovery or the reopening is decided."""
        index = min(self._unreadable_in_a_row, len(_UNREADABLE_PAUSES_S) - 1)
        self._unreadable_in_a_row += 1
        resume_at = now + _UNREADABLE_PAUSES_S[index]
        if due is not None and now < due:
            resume_at = min(resume_at, due)
        self._next_read_at = resume_at

    def _reset_read_pause(self) -> None:
        self._next_read_at = 0.0
        self._unreadable_in_a_row = 0

    def _restore_zoom(self) -> None:
        """After a shot: the camera drops its zoom each time live view closes, the
        interface still shows it. A dead link shows at the next frame."""
        with self._zoom_level_lock:
            level = self._zoom_level_requested
        if not level:
            return
        taken = self._safe_call(lambda: self._backend.set_live_view_zoom_level(level))
        self._take_link_error()
        self._zoom_active = None if taken is False else level

    def _close_live_view(self) -> None:
        previous, self._operation = self._operation, "live view stop"
        taken = self._safe_call(self._backend.stop_live_view)
        self._operation = previous
        self._view_open = None if taken is False else False
        self._zoom_active = None

    # --- live view fault handling

    def _note_valid_frame(self, now: float, frame: LiveViewFrame) -> None:
        self._stats.record_frame(now, size=frame.source_size, crc=frame.source_crc)
        if frame.source_crc:
            if self._previous_crc and frame.source_crc != self._previous_crc:
                self._feed_has_varied = True
            self._previous_crc = frame.source_crc
        self._last_good_frame_at = now
        self._reset_read_pause()
        self._end_failure()
        self._unreadable_since = None
        self._crash_logged = False
        if self._recovery_awaiting_frame:
            self._recovery_awaiting_frame = False
            get_logger().info("live view readable again after recovery")
        if self._recovery_attempts and now - self._last_recovery_at >= _RECOVERY_RESET_AFTER_S:
            self._recovery_attempts = 0

    def _reset_frozen_run(self) -> None:
        self._frozen_crc = 0
        self._frozen_since = 0.0
        self._frozen_frames = 0
        self._frozen_changes = 0

    def _check_frozen_image(self, crc: int) -> bool:
        """Watches the frames that follow the restart after a shot; returns
        whether live view is still active. Two changes of image show a live feed
        (one alone could be a frame left over from before the restart). A feed
        that never changed since it was opened (lens cap on) is not judged."""
        if not self._frozen_watch:
            return True
        if not crc or not self._feed_has_varied:
            self._frozen_watch = 0
            return True
        now = time.monotonic()
        if crc != self._frozen_crc:
            if self._frozen_crc:
                self._frozen_changes += 1
                if self._frozen_changes >= 2:
                    self._frozen_watch = 0
                    return True
            self._frozen_crc, self._frozen_since, self._frozen_frames = crc, now, 0
        self._frozen_frames += 1
        if (
            self._frozen_frames < _FROZEN_IMAGE_MIN_FRAMES
            or now - self._frozen_since < _FROZEN_IMAGE_AFTER_S
        ):
            return True
        reason = "image unchanged after a shot"
        if self._frozen_watch == 2:
            self._unreadable_since = self._frozen_since
            self._reset_frozen_run()
            return self._start_recovery(now, reason)
        self._frozen_watch = 2
        get_logger().warning(
            "live view image unchanged for %.1f s after a shot: restarting it with a %.1f s pause",
            now - self._frozen_since,
            _LIVE_VIEW_RESTART_DELAY_S,
        )
        self._log_stats_summary()
        self._close_live_view()
        self._recovery_restart_at = now + _LIVE_VIEW_RESTART_DELAY_S
        self._notify(self._on_live_view_recovery, 1, 1, reason)
        return True

    def _handle_read_crash(self, exc: Exception) -> bool:
        """An unexpected exception out of the read loop follows the path of
        a run of unreadable frames: recovery first, a clean stop last. The
        traceback is logged once per run."""
        self._stats.record_failure()
        self._view_open = None
        if not self._crash_logged:
            self._crash_logged = True
            get_logger().error("live view frame read crashed unexpectedly", exc_info=exc)
        time.sleep(_CRASH_BACKOFF_S)
        return self._note_unreadable(time.monotonic(), f"{type(exc).__name__}: {exc}")

    def _note_unreadable(self, now: float, reason: str) -> bool:
        """One more read without a usable frame; returns whether live view is
        still active. A short run is tolerated, a long one starts a recovery."""
        if self._unreadable_since is None:
            self._unreadable_since = now
            return True
        if now - self._unreadable_since < _UNREADABLE_RECOVERY_AFTER_S:
            return True
        if now - self._last_trigger_done_at < _POST_TRIGGER_QUIET_S:
            return True
        return self._start_recovery(now, reason)

    def _start_recovery(self, now: float, reason: str) -> bool:
        if self._recovery_attempts >= len(_RECOVERY_PAUSES_S):
            return self._stop_live_view_for_good(reason)
        attempt = self._recovery_attempts + 1
        total = len(_RECOVERY_PAUSES_S)
        since = now if self._unreadable_since is None else self._unreadable_since
        get_logger().warning(
            "live view recovery %d/%d after %.1f s without a usable frame: %s",
            attempt,
            total,
            now - since,
            reason,
        )
        self._log_stats_summary()
        self._close_live_view()
        self._recovery_times.append(now)
        self._recovery_attempts = attempt
        self._recovery_awaiting_frame = True
        self._last_recovery_at = now
        self._recovery_restart_at = now + _RECOVERY_PAUSES_S[attempt - 1]
        self._unreadable_since = None
        self._notify(self._on_live_view_recovery, attempt, total, reason)
        return True

    def _continue_recovery(self, now: float) -> bool:
        """Second half of a recovery: once its pause is over, starts live
        view again. Not a blocking sleep, so a trigger or a stop request
        queued meanwhile is served at once."""
        if self._recovery_restart_at is not None and now < self._recovery_restart_at:
            if self._camera_unplugged():
                # Unplugged during the pause: same path as a lost link, so the
                # automatic reconnection starts now instead of at the next restart.
                get_logger().warning("camera left the USB bus during a live view recovery pause")
                self._log_stats_summary()
                self._lose_session("camera left the USB bus during a live view recovery")
                return False
            return True
        self._recovery_restart_at = None
        if self._handle_start_live_view():
            return True
        # `_handle_start_live_view` already put its own error on the banner.
        if self._connected:
            self._notify_stopped("restart after recovery failed")
        return False

    def _camera_unplugged(self) -> bool:
        """The backend says the camera is no longer on the USB bus (probe
        rate-limited, errors count as "still there")."""
        probe = getattr(self._backend, "camera_present", None)
        now = time.monotonic()
        if probe is None or now < self._next_presence_probe_at:
            return False
        self._next_presence_probe_at = now + _PRESENCE_PROBE_INTERVAL_S
        try:
            return not probe()
        except Exception:
            get_logger().warning("camera presence probe failed", exc_info=True)
            return False

    def _stop_live_view_for_good(self, reason: str) -> bool:
        get_logger().error(
            "live view stopped: no usable frame after %d recovery attempt(s): %s",
            self._recovery_attempts,
            reason,
        )
        self._log_stats_summary()
        self._close_live_view()
        self._reset_live_view_faults()
        self._emit_error(CODE_LIVE_VIEW_FAILED, {"stopped": True, "reason": reason})
        self._notify_stopped(reason)
        return False

    def _notify_stopped(self, reason: str) -> None:
        self._live_view_wanted = False
        self._reset_live_view_faults()
        self._notify(self._on_live_view_stopped, reason)

    def _reset_live_view_faults(self) -> None:
        self._unreadable_since = None
        self._crash_logged = False
        self._recovery_attempts = 0
        self._recovery_awaiting_frame = False
        self._recovery_restart_at = None
        self._last_recovery_at = 0.0
        self._read_failures_since = None
        self._reset_read_pause()
        self._restart_owed = False
        self._feed_has_varied = False
        self._previous_crc = 0
        self._frozen_watch = 0
        self._reset_frozen_run()

    # --- failure record

    def _note_failure(self, reason: str) -> None:
        """Writes what led to a failure, once until the camera answers again.
        Facts only: the log does not say why the camera stopped answering."""
        if self._failure is not None:
            return
        now = time.monotonic()
        self._failure = _Failure(at=now)
        self._next_bus_probe_at = now + _BUS_PROBE_INTERVAL_S
        try:
            present = self._probe_bus()
            since = now - _FAILURE_WINDOW_S
            frame_at = self._last_good_frame_at
            action_age = self._trace.seconds_since_action()
            get_logger().warning(
                "camera failure summary: reason=%s; operation=%s; last good frame %s; "
                "last %.0f s: unreadable frames=%d, automatic recoveries=%d; "
                "last interface action %s; on USB bus=%s",
                reason,
                self._operation,
                "none" if frame_at is None else f"{now - frame_at:.1f} s ago",
                _FAILURE_WINDOW_S,
                sum(1 for at in self._unreadable_times if at >= since),
                sum(1 for at in self._recovery_times if at >= since),
                "none" if action_age is None else f"{action_age:.1f} s ago",
                "yes" if present else "no",
            )
        except Exception:  # a logging fault must not reach the camera handling
            get_logger().warning("could not write the camera failure summary", exc_info=True)
        self._trace.dump(reason)

    def _probe_bus(self) -> bool:
        """USB presence (no camera traffic), kept in the open failure record.
        `True` whenever it cannot tell."""
        probe = getattr(self._backend, "camera_present", None)
        try:
            present = probe is None or bool(probe())
        except Exception:
            get_logger().warning("camera presence probe failed", exc_info=True)
            return True
        if present and self._camera_identity is not None:
            devices = self._usb_devices()
            if devices is not None:
                present = self._camera_identity in devices.values()
        failure = self._failure
        if failure is not None:
            now = time.monotonic()
            if not present and failure.absent_since is None:
                failure.absent_since = now
                failure.seen_absent = True
            elif present and failure.absent_since is not None:
                failure.absent_s += now - failure.absent_since
                failure.absent_since = None
        return present

    def _bus_probe_interval(self) -> float:
        failure = self._failure
        if failure is not None and time.monotonic() - failure.at >= _BUS_PROBE_SLOW_AFTER_S:
            return _BUS_PROBE_SLOW_INTERVAL_S
        return _BUS_PROBE_INTERVAL_S

    def _probe_bus_if_due(self) -> None:
        if self._failure is not None and time.monotonic() >= self._next_bus_probe_at:
            self._next_bus_probe_at = time.monotonic() + self._bus_probe_interval()
            self._probe_bus()

    def _end_failure(self) -> None:
        """The camera answers again. Worth a line only when the link was
        dropped or the camera left the bus."""
        failure, self._failure = self._failure, None
        if failure is None or not (failure.disconnected or failure.seen_absent):
            return
        now = time.monotonic()
        absent_s = failure.absent_s
        if failure.absent_since is not None:
            absent_s += now - failure.absent_since
        get_logger().info(
            "camera back: %.1f s after the failure, %d connect attempt(s), %s",
            now - failure.at,
            failure.attempts,
            f"off the USB bus for {absent_s:.1f} s"
            if failure.seen_absent
            else "never seen off the USB bus",
        )

    # --- instrumentation

    def _log_stats_if_due(self) -> None:
        if self._stats.summary_due(time.monotonic()):
            self._log_stats_summary()

    def _log_stats_summary(self) -> None:
        line = self._stats.take_summary(time.monotonic())
        if line is not None:
            get_logger().info(line)

    def _log_battery(self) -> None:
        try:
            level = self._backend.read_battery_level()
        except Exception:  # best-effort: a reading must never disturb the camera thread
            get_logger().warning("could not read the camera battery level", exc_info=True)
            return
        if level is not None:
            get_logger().info("camera battery level: %s", level)

    def _safe_disconnect(self, *, failed: bool = True, reason: str = "camera disconnected") -> None:
        """`failed` is False for a requested disconnection, which is not an incident."""
        if failed:
            if self._failure is None:
                self._note_failure(reason)
            elif not self._failure.disconnected:
                present = self._probe_bus()
                get_logger().warning(
                    "camera link dropped %.1f s after the failure; on USB bus=%s",
                    time.monotonic() - self._failure.at,
                    "yes" if present else "no",
                )
            if self._failure is not None:
                self._failure.disconnected = True
        self._safe_call(self._backend.disconnect)
        self._take_link_error()
        self._session_address = None
        self._connected = False
        self._view_open = None
        self._zoom_active = None
        self._reset_live_view_faults()
        self._notify(self._on_disconnected)

    def _safe_call(self, action: Callable[[], object]) -> object:
        """Returns what `action` returns, `False` when it raised."""
        # Every caller here is inherently best-effort cleanup (stopping live
        # view or disconnecting while the device may already be gone) —
        # broad `Exception`, not just this app's own `CameraIOError`: a raw
        # `gphoto2.GPhoto2Error` from `disconnect()` used to escape this
        # narrower catch and propagate out of `_run()`'s own `finally`,
        # permanently killing the whole camera thread on a real device.
        try:
            return action()
        except Exception:
            get_logger().warning("camera backend call failed during cleanup", exc_info=True)
            return False

    def _emit_error(self, code: str, details: dict[str, object]) -> None:
        if code != CODE_NOT_RAW_ONLY:
            self._view_open = None
            self._zoom_active = None
        if code == CODE_LIVE_VIEW_FAILED:
            self._note_failure(f"{code}: {details.get('reason', '')}")
        # Deduplicated against the last one reported: the periodic
        # auto-reconnect poll (`gui.screens.capture`'s own
        # `_camera_reconnect_timer`) keeps calling `connect()` on a screen
        # that has no camera UI at all (Positive Review, Project, ...) —
        # confirmed in real use to write an identical "camera error E-17"
        # line to the technical log every single poll tick, forever, while
        # genuinely disconnected, with nothing new for an operator to act
        # on. `_last_error_signature` is cleared on the next success
        # (`_handle_connect`/`_read_and_emit_frame`), so a real state
        # change — reconnected, then dropped again — is still reported.
        signature = (code, tuple(sorted(details.items())))
        if signature == self._last_error_signature:
            return
        self._last_error_signature = signature
        get_logger().warning("camera error %s: %s", code, details)
        self._notify(self._on_error, CameraError(code=code, details=details))
