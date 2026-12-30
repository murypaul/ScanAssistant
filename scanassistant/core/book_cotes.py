"""Mode Livre : accepter une cote tapée sans jamais mêler deux registres.

La cote est gardée telle qu'elle est tapée ; le nom de fichier en est tiré par les
transformations de la campagne. Deux cotes qui donneraient des noms confondus sont
refusées, et une cote qui ne diffère que par la casse ou les espaces reprend le
registre déjà commencé.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from scanassistant.core.book import BookRecord
from scanassistant.core.book_names import build_name, parse_name
from scanassistant.core.naming import (
    MAX_IDNO_LENGTH,
    CharTransform,
    NameRules,
    NamingError,
    check_name,
    name_base,
    normalize_idno,
)
from scanassistant.i18n import Message, msg

_MAX_PIECE = 99


@dataclass(frozen=True)
class CoteCheck:
    cote: str  # la cote à adopter (celle déjà commencée si elle ne diffère que par la casse)
    note: Message | None = None  # à dire à l'opérateur, sans rien bloquer


def used_cotes(rows: Iterable[Mapping[str, str]], records: Iterable[BookRecord]) -> list[str]:
    """Cotes qui ont des photos (ou une photo demandée ou à refaire).

    Une cote tapée par erreur, sans photo, ne bloque aucune autre.
    """
    used = [row.get("idno", "") for row in rows]
    used += [
        record.idno
        for record in records
        if record.pending
        or record.redo
        or any(item.views for page in record.pages for item in (page, *page.pieces))
    ]
    return [cote for cote in dict.fromkeys(used) if cote]


def check_cote(
    typed: str,
    used: Iterable[str],
    transforms: Sequence[CharTransform],
    *,
    digits: int,
    max_name_length: int,
) -> CoteCheck:
    """Cote à adopter pour le texte `typed`, ou `NamingError` qui dit quoi faire.

    `used` : les cotes déjà photographiées (`used_cotes`). Une cote qui en fait partie
    est reprise sans contrôle : les campagnes commencées ne changent pas.
    """
    cote = normalize_idno(typed)
    used = list(used)
    if cote in used:
        return CoteCheck(cote)
    if not cote.isprintable():
        raise _refusal("msg.book.cote_invisible")
    same = next((other for other in used if _spoken(other) == _spoken(cote)), None)
    if same is not None:
        return CoteCheck(same, msg("msg.book.cote_resumed", cote=same))
    base = _base(cote, transforms)
    if not base:
        raise _refusal("msg.book.cote_unusable")
    top = 10**digits - 1
    longest = build_name(base, top, _MAX_PIECE, top, digits)
    room = max_name_length - (len(longest) - len(base))
    if len(cote) > MAX_IDNO_LENGTH or len(base) > room:
        raise _refusal("msg.book.cote_too_long", max=min(room, MAX_IDNO_LENGTH))
    if check_name(longest, NameRules(max_name_length=max_name_length)):
        raise _refusal("msg.book.cote_unusable")  # remplacement de l'opérateur qui gêne
    note = near = None
    for other in used:
        other_base = _base(other, transforms)
        if not other_base:
            continue
        if base.casefold() == other_base.casefold():
            raise _refusal("msg.book.cote_same_name", other=other)
        if _reads_as(other_base, base, digits) or _reads_as(base, other_base, digits):
            raise _refusal("msg.book.cote_mixed", other=other)
        if _looks_like(base, other_base):
            note = msg("msg.book.cote_close", cote=cote, other=other)
        if _letters(cote) and _letters(cote) == _letters(other):
            near = msg("msg.book.cote_near", other=other)  # dit, sans rien fusionner
    return CoteCheck(cote, near or note)


def _refusal(key: str, **params: object) -> NamingError:
    return NamingError(msg(key, **params), code="cote")


def _spoken(cote: str) -> str:
    """La cote telle qu'on la dit : ni casse ni nombre d'espaces."""
    return " ".join(cote.split()).casefold()


def _letters(cote: str) -> str:
    """La cote sans espaces ni ponctuation."""
    return "".join(char for char in cote.casefold() if char.isalnum())


def _base(cote: str, transforms: Sequence[CharTransform]) -> str:
    try:
        return name_base(cote, transforms)
    except NamingError:
        return ""


def _reads_as(base: str, other: str, digits: int) -> bool:
    """Vrai si la base `other` se lit comme une page de `base` (`A-001` pour `A`) :
    les vues de l'une porteraient les noms de l'autre."""
    parsed = parse_name(other, base, digits)
    return parsed is not None and parsed.view is None


def _looks_like(first: str, second: str) -> bool:
    """`A` et `A-1` : proches à l'œil, sans confusion possible."""
    short, long = sorted((first.casefold(), second.casefold()), key=len)
    head = f"{short}-"
    return long.startswith(head) and long[len(head) : len(head) + 1].isdigit()
