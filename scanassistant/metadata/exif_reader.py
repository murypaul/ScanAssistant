"""Lecture des réglages de prise de vue d'un fichier (EXIF), sans exiftool.

Pillow lit l'EXIF des RAW à base TIFF (NEF et autres) comme des TIFF, PNG et
JPEG. Toute valeur absente ou illisible reste `None` : un réglage n'est jamais
exigé ni tenu pour vrai.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

_EXIF_IFD = 0x8769
_TAG_MAKE, _TAG_MODEL = 0x010F, 0x0110
_TAG_EXPOSURE, _TAG_FNUMBER, _TAG_ISO = 0x829A, 0x829D, 0x8827
_TAG_FOCAL, _TAG_LENS, _TAG_WB_MODE = 0x920A, 0xA434, 0xA403
_TAG_DATETIME, _TAG_SUBSEC = 0x9003, 0x9291


@dataclass(frozen=True)
class CaptureSettings:
    """Réglages de prise de vue lus dans l'EXIF."""

    exposure_s: float | None = None
    f_number: float | None = None
    iso: int | None = None
    focal_mm: float | None = None
    lens: str | None = None
    camera: str | None = None
    white_balance_mode: int | None = None
    captured_at: str | None = None  # horodatage EXIF, centièmes compris quand ils existent


def read_capture_settings(path: Path) -> CaptureSettings:
    """Réglages du fichier ; `CaptureSettings()` vide si l'EXIF est illisible."""
    try:
        with Image.open(path) as image:
            exif = image.getexif()
            ifd = exif.get_ifd(_EXIF_IFD)
    except (OSError, ValueError, SyntaxError):
        return CaptureSettings()
    model = _text(exif.get(_TAG_MODEL))
    make = _text(exif.get(_TAG_MAKE))
    camera = model if not make or (model and model.startswith(make)) else _join(make, model)
    stamp = _text(ifd.get(_TAG_DATETIME))
    sub = _text(ifd.get(_TAG_SUBSEC))
    if stamp and sub:
        stamp = f"{stamp}.{sub}"
    iso = _number(ifd.get(_TAG_ISO))
    return CaptureSettings(
        exposure_s=_number(ifd.get(_TAG_EXPOSURE)),
        f_number=_number(ifd.get(_TAG_FNUMBER)),
        iso=int(iso) if iso is not None else None,
        focal_mm=_number(ifd.get(_TAG_FOCAL)),
        lens=_text(ifd.get(_TAG_LENS)),
        camera=camera,
        white_balance_mode=_int(ifd.get(_TAG_WB_MODE)),
        captured_at=stamp,
    )


def _join(make: str | None, model: str | None) -> str | None:
    parts = [p for p in (make, model) if p]
    return " ".join(parts) if parts else None


def _number(value: Any) -> float | None:
    if isinstance(value, (tuple, list)):
        value = value[0] if value else None
    try:
        number = float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return number if number == number else None  # écarte NaN


def _int(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def _text(value: Any) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str):
        return None
    cleaned = value.strip().strip("\x00").strip()
    return cleaned or None
