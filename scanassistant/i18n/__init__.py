"""Catalog of user-visible strings.

No user-visible string should be hardcoded anywhere else in the
application: everything goes through `t(key, **kwargs)`. The business
journal is not concerned: it stores codes and raw values.
"""

from __future__ import annotations

from scanassistant.i18n import en as _en

_CATALOGS: dict[str, dict[str, str]] = {"en": _en.STRINGS}
_DEFAULT_LANGUAGE = "en"
_current_language = _DEFAULT_LANGUAGE


def set_language(lang: str) -> None:
    """Changes the active catalog language (only `en` exists for now)."""
    if lang not in _CATALOGS:
        raise ValueError(f"Unknown language catalog: {lang!r}")
    global _current_language
    _current_language = lang


def get_language() -> str:
    return _current_language


def t(key: str, **kwargs: object) -> str:
    """Resolves `key` in the active catalog (falls back to English)."""
    catalog = _CATALOGS[_current_language]
    template = catalog.get(key) or _CATALOGS[_DEFAULT_LANGUAGE][key]
    return template.format(**kwargs)


def check_frames_refusal(reason: str) -> str:
    """Readable text for why the frame check cannot open."""
    key = f"check_frames.refused.{reason}"
    if key in _CATALOGS[_DEFAULT_LANGUAGE]:
        return t(key)
    return t("check_frames.refused.other", reason=reason)


def recenter_refusal(reason: str) -> str:
    """Readable text for the code of a refused recentering (`core.recenter.RecenterRefused`)."""
    key = f"recenter.refused.{reason}"
    if key in _CATALOGS[_current_language] or key in _CATALOGS[_DEFAULT_LANGUAGE]:
        return t(key)
    return t("recenter.refused.other", reason=reason)


def copy_refusal(reason: str, details: dict[str, object]) -> str:
    """Readable text for a refused campaign copy (`project.campaign_copy.CopyRefused`)."""
    return t(f"copy.refused.{reason}", **details)
