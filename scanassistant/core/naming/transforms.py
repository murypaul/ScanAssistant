"""Transformations de caractères : liste ordonnée, vide par défaut."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from scanassistant.i18n import msg

from .errors import NamingError
from .validation import NameRules, check_name

MAX_PATTERN_LENGTH = 200


@dataclass(frozen=True)
class CharTransform:
    """Un remplacement `old` -> `new`.

    - `scope="field"` (défaut) : appliqué à la valeur de chaque champ substitué,
      jamais au texte littéral de la formule (écrit exprès par l'opérateur) ni aux
      compteurs ; `fields` limite aux champs nommés (`inv`, `col:Titre`), vide = tous.
    - `scope="name"` : appliqué au nom complet, une fois assemblé.
    - `regex=True` : `old` est une expression régulière (`re.sub`), option avancée.
    """

    old: str
    new: str = ""
    regex: bool = False
    scope: Literal["field", "name"] = "field"
    fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.old:
            raise NamingError(msg("msg.naming.transform_empty"), code="transform")
        if self.scope not in ("field", "name"):
            raise NamingError(msg("msg.naming.transform_scope", scope=self.scope), code="transform")
        if self.regex:
            if len(self.old) > MAX_PATTERN_LENGTH:
                raise NamingError(
                    msg("msg.naming.pattern_too_long", max=MAX_PATTERN_LENGTH), code="transform"
                )
            try:
                re.compile(self.old)
            except re.error as exc:
                raise NamingError(
                    msg("msg.naming.invalid_regex", error=str(exc)), code="transform"
                ) from exc

    def applies_to(self, label: str | None) -> bool:
        return not self.fields or (label is not None and label in self.fields)

    def apply(self, text: str) -> str:
        if self.regex:
            try:
                return re.sub(self.old, self.new, text)
            except (re.error, IndexError) as exc:
                raise NamingError(
                    msg("msg.naming.invalid_replacement", error=str(exc)), code="transform"
                ) from exc
        return text.replace(self.old, self.new)


def apply_field_transforms(
    text: str, label: str, transforms: tuple[CharTransform, ...] | list[CharTransform]
) -> str:
    for transform in transforms:
        if transform.scope == "field" and transform.applies_to(label):
            text = transform.apply(text)
    return text


def apply_name_transforms(
    text: str, transforms: tuple[CharTransform, ...] | list[CharTransform]
) -> str:
    for transform in transforms:
        if transform.scope == "name":
            text = transform.apply(text)
    return text


# Lettres sans décomposition « lettre + accent ».
_PLAIN_LETTERS = str.maketrans(
    {"Œ": "OE", "œ": "oe", "Æ": "AE", "æ": "ae", "ß": "ss", "Ø": "O", "ø": "o", "Ł": "L", "ł": "l"}
)
_ANY_LENGTH = NameRules(max_name_length=10_000, max_bytes=10_000)


def file_safe(text: str) -> str:
    """Nom de fichier tiré d'une cote ; inchangé s'il est déjà accepté par les règles.

    Accents retirés, tout autre caractère refusé (point compris) remplacé par `_`,
    suites réduites à un seul, rien au début ni à la fin.
    """
    if not check_name(text, _ANY_LENGTH):
        return text
    letters = unicodedata.normalize("NFD", text.translate(_PLAIN_LETTERS))
    plain = "".join(c for c in letters if not unicodedata.combining(c))
    return re.sub(r"[^A-Za-z0-9-]+", "_", plain).strip("_")


@dataclass(frozen=True)
class FileSafe(CharTransform):
    """Dernière transformation d'une campagne Livre : `file_safe` sur la cote."""

    old: str = "file-safe"

    def apply(self, text: str) -> str:
        return file_safe(text)
