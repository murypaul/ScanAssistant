"""Linux only: frees the camera from gvfs and checks it is on the USB bus.

GNOME/Nemo mount any PTP camera as soon as it appears; that exclusive USB
claim is what `libgphoto2` then reports as "Could not claim the USB device",
identically to a camera that is genuinely absent. Killing the gvfs gphoto2
daemons frees it. Asking gvfs whether anything is still mounted (`gio mount
-l`) must never be done: that call is itself a D-Bus activation of
`gvfs-gphoto2-volume-monitor`, so it relaunches the very service it was
meant to get rid of (1102 activations in one real session).
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
import time
from pathlib import Path

from scanassistant.journal.techlog import get_logger

_GVFS_GPHOTO2_PROCESSES = ("gvfs-gphoto2-volume-monitor", "gvfsd-gphoto2")
# `pgrep -x` compares against the kernel process name, cut to 15 characters:
# a longer name never matches (procps even refuses it), so the daemons are
# looked up under their truncated names.
_PGREP_PATTERN = "|".join(name[:15] for name in _GVFS_GPHOTO2_PROCESSES)
_RELEASE_TIMEOUT_S = 5
_GVFS_RELEASE_ATTEMPTS = 3
_GVFS_RELEASE_RETRY_DELAY_S = 0.3

_USB_DEVICES_DIR = Path("/sys/bus/usb/devices")
_NIKON_USB_VENDOR_ID = "04b0"
_STILL_IMAGE_USB_CLASS = "06"  # PTP cameras of other makes


def _gvfs_gphoto2_running() -> bool | None:
    """Whether a gvfs gphoto2 daemon is running; `None` when `pgrep` cannot tell."""
    try:
        result = subprocess.run(
            ["pgrep", "-x", _PGREP_PATTERN],
            capture_output=True,
            timeout=_RELEASE_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode == 0:
        return True
    return False if result.returncode == 1 else None


def _kill_gvfs_gphoto2() -> None:
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["killall", *_GVFS_GPHOTO2_PROCESSES],
            capture_output=True,
            timeout=_RELEASE_TIMEOUT_S,
        )


def release_gvfs_claim() -> None:
    """Menu action (Capture > Release camera from file manager) and first
    step of every `connect()` attempt. Does nothing when no gvfs gphoto2
    daemon runs (the usual case), so it never spawns anything itself.
    Never raises: a release that fails only means the `camera.init()` right
    after is the one that fails and takes the normal E-17/E-21 path."""
    if sys.platform != "linux":
        return
    running = _gvfs_gphoto2_running()
    if running is False:
        return
    for attempt in range(1, _GVFS_RELEASE_ATTEMPTS + 1):
        _kill_gvfs_gphoto2()
        if running is None:  # `pgrep` unavailable: one blind kill, no verification
            return
        time.sleep(_GVFS_RELEASE_RETRY_DELAY_S)
        if _gvfs_gphoto2_running() is not True:
            return
        get_logger().warning(
            "gvfs re-claimed the camera (attempt %d of %d)", attempt, _GVFS_RELEASE_ATTEMPTS
        )


def camera_on_usb_bus(devices_dir: Path | None = None) -> bool:
    """Whether the kernel lists a camera on the USB bus (Nikon vendor id, or
    a Still Image interface). Reads sysfs only: no USB traffic.

    Answers `True` whenever it cannot tell (not Linux, sysfs missing or
    unreadable): the caller then tries to connect, as it always did."""
    if sys.platform != "linux":
        return True
    root = _USB_DEVICES_DIR if devices_dir is None else devices_dir
    try:
        entries = list(root.iterdir())
    except OSError:
        return True
    if not entries:
        return True
    for entry in entries:
        if _sysfs_text(entry / "idVendor") == _NIKON_USB_VENDOR_ID:
            return True
        if _sysfs_text(entry / "bInterfaceClass") == _STILL_IMAGE_USB_CLASS:
            return True
    return False


def camera_usb_devices(devices_dir: Path | None = None) -> dict[str, str] | None:
    """Cameras listed on the USB bus: bus and device number, mapped to the
    identity of the body (vendor, product, serial). A camera switched off and on
    again, or replugged, comes back with the same identity under a new number: a
    session opened on the old number is dead. Reads sysfs only.

    `None` when it cannot tell (not Linux, sysfs missing or unreadable)."""
    if sys.platform != "linux":
        return None
    root = _USB_DEVICES_DIR if devices_dir is None else devices_dir
    try:
        entries = list(root.iterdir())
    except OSError:
        return None
    if not entries:
        return None
    found: dict[str, str] = {}
    for entry in entries:
        if _sysfs_text(entry / "idVendor") == _NIKON_USB_VENDOR_ID:
            device = entry
        elif _sysfs_text(entry / "bInterfaceClass") == _STILL_IMAGE_USB_CLASS:
            device = root / entry.name.split(":")[0]  # interface -> its device
        else:
            continue
        number = f"{_sysfs_text(device / 'busnum')}.{_sysfs_text(device / 'devnum')}"
        identity = ":".join(
            _sysfs_text(device / name) for name in ("idVendor", "idProduct", "serial")
        )
        found[device.name if number == "." else number] = identity
    return found


def _sysfs_text(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii").strip().lower()
    except (OSError, ValueError):
        return ""
