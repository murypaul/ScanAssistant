"""Validité d'un nom sous Windows et Linux, et unicité insensible à la casse."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Set
from dataclasses import dataclass

from scanassistant.i18n import msg
from scanassistant.project.inventory import MAX_NAME_LENGTH, validate_name

from .errors import NameProblem

_FORBIDDEN = set('<>:"/\\|?*')
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
_RESERVED |= {f"COM{c}" for c in "123456789¹²³"} | {f"LPT{c}" for c in "123456789¹²³"}


@dataclass(frozen=True)
class NameRules:
    """Règles de validité d'un nom (sans extension).

    - `legacy_rules` : applique d'abord les règles de l'inventaire existant (ASCII
      `A-Za-z0-9._-`, aucun point d'extension, longueur `max_name_length`). À
      désactiver pour des noms accentués ou pointés.
    - `max_bytes` : taille UTF-8 maximale du nom, en laissant de la marge pour
      l'extension et les suffixes (`-POS`, `_BIS`) sous la limite de 255 octets.
    """

    legacy_rules: bool = True
    max_name_length: int = MAX_NAME_LENGTH
    max_bytes: int = 240


def fold_name(name: str) -> str:
    """Clé de comparaison d'unicité : NFC puis `casefold` (Windows ignore la casse)."""
    return unicodedata.normalize("NFC", name).casefold()


def fold_all(names: Iterable[str]) -> frozenset[str]:
    return frozenset(fold_name(n) for n in names)


def check_name(
    name: str, rules: NameRules | None = None, existing_folded: Set[str] = frozenset()
) -> tuple[NameProblem, ...]:
    """Tous les défauts de `name` ; vide si le nom est valable.

    `existing_folded` : noms déjà pris, fournis par l'appelant et passés par
    `fold_all` (le calcul est fait une fois, pas à chaque nom).
    """
    rules = rules or NameRules()
    problems: list[NameProblem] = []
    if rules.legacy_rules:
        try:
            validate_name(name, max_name_length=rules.max_name_length)
        except ValueError as exc:
            problems.append(NameProblem("legacy_rules", exc.args[0] if exc.args else str(exc)))
    if not name:
        problems.append(NameProblem("empty", msg("msg.name.empty")))
        return tuple(_dedupe(problems))
    bad = sorted({c for c in name if c in _FORBIDDEN or ord(c) < 32 or c == "\x7f"})
    if bad:
        shown = "".join(c if ord(c) >= 32 else f"\\x{ord(c):02x}" for c in bad)
        problems.append(
            NameProblem(
                "forbidden_character", msg("msg.naming.forbidden_characters", characters=shown)
            )
        )
    stem = name.split(".", 1)[0].rstrip(" ").upper()
    if stem in _RESERVED:
        problems.append(NameProblem("reserved_name", msg("msg.naming.reserved_name", name=stem)))
    if name.endswith((".", " ")):
        problems.append(
            NameProblem("trailing_dot_or_space", msg("msg.naming.trailing_dot_or_space"))
        )
    size = len(name.encode("utf-8"))
    if size > rules.max_bytes:
        problems.append(
            NameProblem(
                "too_long", msg("msg.naming.too_many_bytes", size=size, max=rules.max_bytes)
            )
        )
    if fold_name(name) in existing_folded:
        problems.append(NameProblem("duplicate", msg("msg.naming.duplicate", name=name)))
    return tuple(_dedupe(problems))


def _dedupe(problems: list[NameProblem]) -> list[NameProblem]:
    seen: set[str] = set()
    result = []
    for problem in problems:
        if problem.code not in seen:
            seen.add(problem.code)
            result.append(problem)
    return result
