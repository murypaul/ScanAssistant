"""Formule de nommage : analyse (sans `eval`, sans accès aux attributs) et structure.

Syntaxe (détail dans les notes d'implémentation) :

- `{champ}` ou `{champ:format}` ; `champ` est un identifiant simple. Champs
  particuliers : `{date:Y-m-d}`, `{col:Nom de colonne}` (ou `{col:Nom:format}`).
- Formats : `###` (zéros à gauche), `upper`, `lower` ; pour `date`, les lettres
  `Y y m d H M S` (le reste est littéral).
- `#` répétés hors accolades : compteur dont le nombre donne la largeur minimale.
- Échappements : `\\{`, `\\}`, `\\#`, `\\\\`, ou `{{` et `}}` ; dans une accolade,
  `\\:` et `\\}`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from scanassistant.i18n import msg

from .errors import NamingError, TemplateSyntaxError

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_DATE_LETTERS = {
    "Y": "%Y",
    "y": "%y",
    "m": "%m",
    "d": "%d",
    "H": "%H",
    "M": "%M",
    "S": "%S",
}
DEFAULT_DATE_FORMAT = "Y-m-d"
TEXT_FORMATS = ("upper", "lower")


@dataclass(frozen=True)
class CounterConfig:
    """Réglage d'un compteur (le n-ième `#` de la formule).

    `reset_on` : champ dont le changement ramène le compteur à `start`
    (`inv`, `col:Titre`) ; `None` = jamais remis à zéro.
    """

    start: int = 1
    step: int = 1
    reset_on: str | None = None

    def __post_init__(self) -> None:
        if self.start < 0:
            raise NamingError(msg("msg.naming.counter_start_negative"), code="counter")
        if self.step == 0:
            raise NamingError(msg("msg.naming.counter_step_zero"), code="counter")
        if self.reset_on is not None:
            parse_reference(self.reset_on)


@dataclass(frozen=True)
class Literal:
    text: str
    position: int


@dataclass(frozen=True)
class FieldToken:
    name: str
    column: str | None
    fmt: str | None
    position: int

    @property
    def label(self) -> str:
        """Désignation du champ pour `reset_on` et les transformations ciblées."""
        return f"col:{self.column}" if self.name == "col" else self.name


@dataclass(frozen=True)
class CounterToken:
    index: int
    width: int
    position: int


Token = Literal | FieldToken | CounterToken


def parse_reference(ref: str) -> tuple[str, str | None]:
    """`inv` -> (`inv`, None) ; `col:Titre objet` -> (`col`, `Titre objet`)."""
    if ref.startswith("col:") and ref[4:].strip():
        return "col", ref[4:].strip()
    if ref == "date" or _IDENTIFIER.match(ref):
        return ref, None
    raise NamingError(msg("msg.naming.invalid_reference", ref=ref), code="reference")


def date_to_strftime(fmt: str, *, position: int | None = None, template: str | None = None) -> str:
    """Convertit `Y-m-d` en motif `strftime` ; une lettre inconnue est refusée."""
    out = []
    for char in fmt:
        if char in _DATE_LETTERS:
            out.append(_DATE_LETTERS[char])
        elif char.isalpha():
            raise TemplateSyntaxError(
                msg("msg.naming.date_letter", char=char),
                position=position,
                template=template,
                code="date_format",
            )
        else:
            out.append(char.replace("%", "%%"))
    return "".join(out)


def _split_body(body: list[tuple[str, bool]]) -> list[str]:
    """Découpe le corps d'une accolade sur les `:` non échappés."""
    parts, current = [], []
    for char, escaped in body:
        if char == ":" and not escaped:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return parts


def _check_format(name: str, fmt: str, position: int, template: str) -> None:
    if name == "date":
        date_to_strftime(fmt, position=position, template=template)
    elif not (fmt in TEXT_FORMATS or set(fmt) == {"#"}):
        raise TemplateSyntaxError(
            msg("msg.naming.unknown_format", format=fmt),
            position=position,
            template=template,
            code="format",
        )


def _parse_field(pattern: str, start: int, body: list[tuple[str, bool]]) -> FieldToken:
    parts = _split_body(body)
    name = parts[0].strip()
    if not name:
        raise TemplateSyntaxError(
            msg("msg.naming.empty_field_name"), position=start, template=pattern
        )
    if not _IDENTIFIER.match(name):
        key = (
            "msg.naming.invalid_field_name_access"
            if any(c in name for c in ".[!")
            else "msg.naming.invalid_field_name"
        )
        raise TemplateSyntaxError(msg(key, name=name), position=start, template=pattern)
    column: str | None = None
    fmt_parts = parts[1:]
    if name == "col":
        if not fmt_parts or not fmt_parts[0].strip():
            raise TemplateSyntaxError(
                msg("msg.naming.col_needs_name"), position=start, template=pattern
            )
        column = fmt_parts[0].strip()
        fmt_parts = fmt_parts[1:]
    fmt = ":".join(fmt_parts) if fmt_parts else None
    if fmt is not None:
        if not fmt:
            raise TemplateSyntaxError(
                msg("msg.naming.empty_format"), position=start, template=pattern
            )
        _check_format(name, fmt, start, pattern)
    return FieldToken(name, column, fmt, start)


def parse(pattern: str) -> tuple[Token, ...]:
    """Analyse `pattern` ; lève `TemplateSyntaxError` (position, raison) si invalide."""
    tokens: list[Token] = []
    text: list[str] = []
    text_start = 0
    counters = 0
    i, n = 0, len(pattern)

    def flush() -> None:
        if text:
            tokens.append(Literal("".join(text), text_start))
            text.clear()

    def add_text(char: str, at: int) -> None:
        nonlocal text_start
        if not text:
            text_start = at
        text.append(char)

    while i < n:
        c = pattern[i]
        if c == "\\":
            if i + 1 >= n:
                raise TemplateSyntaxError(
                    msg("msg.naming.dangling_backslash"), position=i, template=pattern
                )
            nxt = pattern[i + 1]
            if nxt not in "{}#\\":
                raise TemplateSyntaxError(
                    msg("msg.naming.unknown_escape", char=nxt),
                    position=i,
                    template=pattern,
                )
            add_text(nxt, i)
            i += 2
        elif c == "{" and pattern[i + 1 : i + 2] == "{":
            add_text("{", i)
            i += 2
        elif c == "}" and pattern[i + 1 : i + 2] == "}":
            add_text("}", i)
            i += 2
        elif c == "}":
            raise TemplateSyntaxError(
                msg("msg.naming.unmatched_brace"),
                position=i,
                template=pattern,
            )
        elif c == "{":
            flush()
            start = i
            i += 1
            body: list[tuple[str, bool]] = []
            while True:
                if i >= n:
                    raise TemplateSyntaxError(
                        msg("msg.naming.unclosed_brace"), position=start, template=pattern
                    )
                ch = pattern[i]
                if ch == "\\":
                    if i + 1 >= n:
                        raise TemplateSyntaxError(
                            msg("msg.naming.dangling_backslash"), position=i, template=pattern
                        )
                    body.append((pattern[i + 1], True))
                    i += 2
                elif ch == "{":
                    raise TemplateSyntaxError(
                        msg("msg.naming.nested_brace"),
                        position=i,
                        template=pattern,
                    )
                elif ch == "}":
                    i += 1
                    break
                else:
                    body.append((ch, False))
                    i += 1
            tokens.append(_parse_field(pattern, start, body))
        elif c == "#":
            flush()
            start = i
            while i < n and pattern[i] == "#":
                i += 1
            tokens.append(CounterToken(counters, i - start, start))
            counters += 1
        else:
            add_text(c, i)
            i += 1
    flush()
    return tuple(tokens)


@dataclass(frozen=True)
class NamingTemplate:
    """Formule analysée, avec le réglage de ses compteurs (dans l'ordre d'apparition).

    Le constructeur lève `TemplateSyntaxError` si la formule est invalide.
    """

    pattern: str
    counters: tuple[CounterConfig, ...] = ()
    allow_empty_fields: bool = False
    tokens: tuple[Token, ...] = field(init=False, repr=False, compare=False, default=())

    def __post_init__(self) -> None:
        tokens = parse(self.pattern)
        object.__setattr__(self, "tokens", tokens)
        count = sum(isinstance(t, CounterToken) for t in tokens)
        if len(self.counters) > count:
            raise NamingError(
                msg("msg.naming.counter_settings", count=len(self.counters), counters=count),
                code="counter",
            )

    @property
    def counter_count(self) -> int:
        return sum(isinstance(t, CounterToken) for t in self.tokens)

    @property
    def field_labels(self) -> tuple[str, ...]:
        """Champs utilisés (sans doublon, dans l'ordre), pour l'interface."""
        seen: dict[str, None] = {}
        for token in self.tokens:
            if isinstance(token, FieldToken):
                seen.setdefault(token.label)
        return tuple(seen)

    def counter_config(self, index: int) -> CounterConfig:
        return self.counters[index] if index < len(self.counters) else CounterConfig()
