"""Mode Livre : construire et relire le nom d'une vue.

`COTE-045` (page), `COTE-045-001` (vue de la page), `COTE-045_1` (pièce jointe),
`COTE-045_1-001` (vue de la pièce). La lecture inverse part de la cote, connue :
ses tirets, soulignés et chiffres ne la rendent donc pas ambiguë.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

DIGIT_CHOICES = (3, 4)


@dataclass(frozen=True)
class ParsedName:
    page: int
    piece: int = 0
    view: int | None = None  # None : nom sans numéro de vue


def exceeds_digits(number: int, digits: int) -> bool:
    """Vrai si `number` demande plus de chiffres que prévu (il n'est pas tronqué)."""
    return number >= 10**digits


def build_name(
    base: str, page: int, piece: int = 0, view: int | None = None, digits: int = 3
) -> str:
    """Nom sans extension ; les numéros trop grands gardent tous leurs chiffres."""
    name = f"{base}-{page:0{digits}d}"
    if piece:
        name += f"_{piece}"
    if view is not None:
        name += f"-{view:0{digits}d}"
    return name


def _number(digits: int) -> str:
    # Exactement `digits` chiffres, ou davantage sans zéro en tête (limite dépassée).
    return rf"(?:[0-9]{{{digits}}}|[1-9][0-9]{{{digits},}})"


@lru_cache(maxsize=256)
def _pattern(base: str, digits: int) -> re.Pattern[str]:
    number = _number(digits)
    return re.compile(
        rf"{re.escape(base)}-({number})(?:_([1-9][0-9]*))?(?:-({number}))?", re.IGNORECASE
    )


def parse_name(name: str, base: str, digits: int = 3) -> ParsedName | None:
    """Relit un nom de la cote `base` ; None s'il n'en est pas un."""
    match = _pattern(base, digits).fullmatch(name)
    if match is None:
        return None
    page, piece, view = match.groups()
    parsed = ParsedName(int(page), int(piece or 0), None if view is None else int(view))
    if parsed.page < 1 or parsed.view == 0:
        return None
    return parsed


def guess_base(name: str, digits: int = 3) -> str | None:
    """Cote probable d'un nom quand aucune n'est connue (dernier recours, ambigu)."""
    exact = rf"[0-9]{{{digits}}}"
    viewed = re.fullmatch(rf"(.+?)-{exact}(?:_[1-9][0-9]*)?-{exact}", name)
    match = viewed or re.fullmatch(rf"(.+)-{_number(digits)}(?:_[1-9][0-9]*)?", name)
    if match is None or parse_name(name, match.group(1), digits) is None:
        return None
    return match.group(1)
