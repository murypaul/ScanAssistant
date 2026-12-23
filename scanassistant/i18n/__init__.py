"""Catalog of user-visible strings.

No user-visible string should be hardcoded anywhere else in the
application: everything goes through `t(key, **kwargs)`. The business
journal is not concerned: it stores codes and raw values, in English.

Core layers that build a sentence the operator will read use `msg()`: the
result is the English text (what gets logged and journaled) and remembers its
key, so that `localized()` can show it in the screen language.
"""

from __future__ import annotations

import logging
import re
from string import Formatter
from typing import Any

from scanassistant.i18n import en as _en
from scanassistant.i18n import fr as _fr

_CATALOGS: dict[str, dict[str, str]] = {"en": _en.STRINGS, "fr": _fr.STRINGS}
LANGUAGES = ("fr", "en")
# The reference catalog: complete by construction, and the fallback of the others.
_REFERENCE_LANGUAGE = "en"
_current_language = _REFERENCE_LANGUAGE
_reported: set[str] = set()


def set_language(lang: str) -> None:
    """Changes the active catalog language."""
    if lang not in _CATALOGS:
        raise ValueError(f"Unknown language catalog: {lang!r}")
    global _current_language
    _current_language = lang


def apply_language(lang: object) -> str:
    """Tolerant `set_language`: anything unknown gives English. Returns the language used."""
    set_language(lang if isinstance(lang, str) and lang in _CATALOGS else _REFERENCE_LANGUAGE)
    return _current_language


def get_language() -> str:
    return _current_language


class _LocalFormatter(Formatter):
    """`str.format` with the decimal comma of French on non-integer numbers."""

    def format_field(self, value: Any, format_spec: str) -> str:
        text = super().format_field(value, format_spec)
        if isinstance(value, float) or (isinstance(value, int) and format_spec.endswith("f")):
            text = text.replace(".", ",")
        return text


def _resolve(lang: str, value: Any) -> Any:
    """A parameter of a sentence, itself in `lang` when it is a message."""
    if isinstance(value, Message):
        return _render(lang, value.key, value.params)
    if isinstance(value, list | tuple) and value and all(isinstance(v, Message) for v in value):
        return "; ".join(_resolve(lang, v) for v in value)
    return value


def _render(lang: str, key: str, params: dict[str, Any]) -> str:
    values = {name: _resolve(lang, value) for name, value in params.items()}
    if lang != _REFERENCE_LANGUAGE:
        template = _CATALOGS[lang].get(key)
        if template:
            try:
                return _LocalFormatter().vformat(template, (), values)
            except Exception as exc:  # a faulty translation must never break a screen
                if key not in _reported:
                    _reported.add(key)
                    logging.getLogger("scanassistant").warning(
                        "translation %s of %s unusable (%r): English shown", lang, key, exc
                    )
    return _CATALOGS[_REFERENCE_LANGUAGE][key].format(**values)


def t(key: str, /, **kwargs: object) -> str:
    """Resolves `key` in the active catalog (falls back to English)."""
    return _render(_current_language, key, kwargs)


class Message(str):
    """English text of a catalog entry that can be shown in the screen language."""

    key: str
    params: dict[str, Any]

    def __new__(cls, key: str, /, **params: Any) -> Message:
        self = super().__new__(cls, _render(_REFERENCE_LANGUAGE, key, params))
        self.key = key
        self.params = params
        return self

    def __reduce__(self) -> tuple[Any, ...]:
        return _rebuild_message, (self.key, self.params)


def _rebuild_message(key: str, params: dict[str, Any]) -> Message:
    return Message(key, **params)


msg = Message


def localized(value: object) -> str:
    """`value` (message, exception carrying one, or anything else) as shown on screen."""
    if isinstance(value, BaseException) and value.args and isinstance(value.args[0], Message):
        value = value.args[0]
    if isinstance(value, Message):
        return _render(_current_language, value.key, value.params)
    return str(value)


def format_number(value: float, spec: str = "") -> str:
    """A number as shown on screen. Never for files, the journal or CSV."""
    return (
        _LocalFormatter().format_field(value, spec)
        if _current_language == "fr"
        else (format(value, spec))
    )


def localize_size(size: str) -> str:
    """A size made for reports (`"3.2 GB"`) as shown on screen."""
    number, _, unit = size.partition(" ")
    if _current_language == "en" or f"unit.{unit}" not in _en.STRINGS:
        return size
    return f"{number.replace('.', ',')}\u00a0{t(f'unit.{unit}')}"


_KEY_WORD = re.compile(r"[A-Za-z]+")


def display_key(key_string: str) -> str:
    """Key names of a shortcut as shown on screen ("Shift+Return" in the screen language).

    The stored and matched sequences stay in Qt's English form."""
    if _current_language == "en":
        return key_string
    return _KEY_WORD.sub(
        lambda m: t(f"key.{m[0]}") if f"key.{m[0]}" in _en.STRINGS else m[0], key_string
    )


def source_text(shown: str) -> str:
    """The English string displayed as `shown`, for traces; `shown` itself if unknown."""
    if _current_language != _REFERENCE_LANGUAGE:
        for key, text in _CATALOGS[_current_language].items():
            if text == shown:
                return _CATALOGS[_REFERENCE_LANGUAGE].get(key, shown)
    return shown


def check_frames_refusal(reason: str) -> str:
    """Readable text for why the frame check cannot open."""
    key = f"check_frames.refused.{reason}"
    if key in _CATALOGS[_REFERENCE_LANGUAGE]:
        return t(key)
    return t("check_frames.refused.other", reason=reason)


def recenter_refusal(reason: str) -> str:
    """Readable text for the code of a refused recentering (`core.recenter.RecenterRefused`)."""
    key = f"recenter.refused.{reason}"
    if key in _CATALOGS[_REFERENCE_LANGUAGE]:
        return t(key)
    return t("recenter.refused.other", reason=reason)


def copy_refusal(reason: str, details: dict[str, object]) -> str:
    """Readable text for a refused campaign copy (`project.campaign_copy.CopyRefused`)."""
    return t(f"copy.refused.{reason}", **details)


def export_kind_label(kind: str) -> str:
    """Name of an export kind (`tiff`, `jpeg_master`...) as shown on screen."""
    key = f"kind.{kind}"
    return t(key) if key in _CATALOGS[_REFERENCE_LANGUAGE] else kind
