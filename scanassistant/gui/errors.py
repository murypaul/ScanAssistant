"""Formats normative error/warning codes into their catalogued message.

The error catalog defines an exact message per code, but
`core`/`project` never import `scanassistant.i18n` (they only carry a
code + raw `details`, per their own module docstrings) — translating them
into displayable text is this module's job, the only place in the GUI
layer that should ever touch `error.*` catalog keys directly.
"""

from __future__ import annotations

from scanassistant.camera.errors import (
    CODE_CAPTURE_TIMEOUT,
    CODE_LIVE_VIEW_FAILED,
    CODE_NOT_DETECTED,
    CODE_NOT_RAW_ONLY,
    CODE_SEEN_AS_STORAGE,
    CODE_TRIGGER_FAILED,
    CODE_USB_BUSY,
)
from scanassistant.i18n import export_kind_label, localized, t
from scanassistant.project.errors import (
    InvalidCampaignError,
    InvalidCsvError,
    MissingInventoryError,
    ProjectAlreadyOpenError,
    ScanAssistantError,
)

_WARNING_KEYS = {
    "E-01": "error.E-01_warning",
    "E-03": "error.E-03",
    "E-04": "error.E-04",
    "E-08": "error.E-08",
    "E-09": "error.E-09",
    "E-15": "error.E-15",
    # Exiftool failed on a derivative whose pixels were exported fine.
    "A-03": "error.A-03",
    # Camera (remote trigger + live view): always a warning, never critical —
    # a tethering hiccup must never suspend the folder-watching pipeline.
    CODE_NOT_DETECTED: "error.E-17",
    CODE_USB_BUSY: "error.E-18",
    CODE_SEEN_AS_STORAGE: "error.E-19",
    CODE_TRIGGER_FAILED: "error.E-20",
    CODE_LIVE_VIEW_FAILED: "error.E-21",
    CODE_CAPTURE_TIMEOUT: "error.E-22",
    CODE_NOT_RAW_ONLY: "error.A-16",
    # Naming by idno: no file is lost, the banner says what waits or what to do.
    "E-27": "error.E-27",
    "E-28": "error.E-28",
    "E-29": "error.E-29",
    "E-30": "error.E-30",
    "A-10": "error.A-10",
    "A-11": "error.A-11",
    "A-12": "error.A-12",
    # Master mode, obverse + reverse view: the faces are never affected.
    "A-15": "error.A-15",
    "E-31": "error.E-31",
    # A disk trouble, a book.json of a newer version, an unfinished copy kept.
    "E-32": "error.E-32",
    "E-33": "error.E-33",
    "E-34": "error.E-34",
}

_CRITICAL_KEYS = {
    "E-01": "error.E-01_critical",
    "E-02": "error.E-02",
    "E-07": "error.E-07",
    "E-12": "error.E-12",
    "E-13": "error.E-13",
}


def format_warning(code: str, details: dict[str, object]) -> str:
    """A yellow-banner warning event's catalogued message (`core.events.Warning`).

    A-01 (exiftool unavailable) already carries its own pre-formatted text
    in `details["message"]` — used as-is rather than looked up by code.
    """
    if "message" in details:
        return str(details["message"])
    if code == CODE_LIVE_VIEW_FAILED and details.get("fault"):
        return t("error.E-21_fault")
    if code == CODE_LIVE_VIEW_FAILED and details.get("stopped"):
        return t("error.E-21_stopped")
    key = _WARNING_KEYS.get(code)
    if key is None:
        return t("error.generic")
    if "kind" in details:
        details = {**details, "kind": export_kind_label(str(details["kind"]))}
    return t(key, **details)


def format_critical(code: str, details: dict[str, object]) -> str:
    """A red-banner critical event's catalogued message (`core.events.CriticalError`)."""
    key = _CRITICAL_KEYS.get(code)
    if key is None:
        return t("error.generic")
    return t(key, **details)


def format_business_error(exc: ScanAssistantError) -> str:
    """A `project.errors.ScanAssistantError` subclass's catalogued message."""
    if isinstance(exc, InvalidCampaignError):
        return t("error.E-10", **exc.details)
    if isinstance(exc, InvalidCsvError):
        problems = exc.details.get("problems", [])
        assert isinstance(problems, list)
        lines = [t("error.E-11", count=len(problems))]
        lines += [f"• {localized(p)}" for p in problems]
        return "\n".join(lines)
    if isinstance(exc, ProjectAlreadyOpenError):
        return t("error.E-14", **exc.details)
    if isinstance(exc, MissingInventoryError):
        text = t("error.E-16")
        if exc.details.get("has_backup"):
            text += t("error.E-16_backup_hint")
        return text
    return t("error.generic")
