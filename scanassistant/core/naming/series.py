"""Motif de série : reconnaît sur disque les noms qu'une formule produit pour un idno."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence

from scanassistant.i18n import msg

from .context import NamingContext
from .engine import NamingEngine, render
from .errors import NameValidationError, NamingError
from .template import CounterToken, FieldToken, Literal, NamingTemplate
from .transforms import CharTransform
from .validation import NameRules

IDNO_FIELD = "idno"


def name_base(idno: str, transforms: Sequence[CharTransform] = ()) -> str:
    """Base de nom d'un idno : l'idno après transformations de caractères."""
    return render(
        NamingTemplate("{" + IDNO_FIELD + "}"),
        NamingContext(values={IDNO_FIELD: idno}),
        transforms=transforms,
    ).name


def series_regex(template: NamingTemplate, base: str) -> re.Pattern[str]:
    """Expression régulière des noms de la série `base`.

    Texte littéral échappé, `base` pour `{idno}`, un groupe `n<i>` de chiffres par
    compteur. Insensible à la casse, comme le système de fichiers de Windows.
    """
    parts: list[str] = []
    for token in template.tokens:
        if isinstance(token, Literal):
            parts.append(re.escape(token.text))
        elif isinstance(token, FieldToken):
            if token.name != IDNO_FIELD:
                parts.append(".+")
            elif token.fmt == "upper":
                parts.append(re.escape(base.upper()))
            elif token.fmt == "lower":
                parts.append(re.escape(base.lower()))
            else:
                parts.append(re.escape(base))
        elif isinstance(token, CounterToken):
            parts.append(f"(?P<n{token.index}>\\d+)")
    return re.compile("".join(parts), re.IGNORECASE)


def is_series_name(template: NamingTemplate, base: str, name: str) -> bool:
    """Vrai si `name` est un nom que la formule peut produire pour `base`.

    Le motif doit être satisfait et aucun compteur ne doit être sous son départ :
    un nom en dessous (la photo de charte `-000`) n'est jamais attribué par le
    compteur.
    """
    match = series_regex(template, base).fullmatch(name)
    if match is None:
        return False
    return all(
        int(match.group(f"n{i}")) >= template.counter_config(i).start
        for i in range(template.counter_count)
    )


FREE_NUMBER_CEILING = 100000
MAX_IDNO_LENGTH = 100


def first_free_name(
    template: NamingTemplate,
    transforms: Sequence[CharTransform],
    rules: NameRules,
    idno: str,
    taken: Iterable[str],
    *,
    ceiling: int = FREE_NUMBER_CEILING,
) -> str:
    """Plus petit nom libre de la série de `idno`, trous compris.

    Part du compteur de départ et avance tant que le seul défaut du nom est
    `duplicate` (pris dans `taken`, sans tenir compte de la casse). Tout autre
    défaut lève `NameValidationError`, une erreur de formule lève `NamingError` ;
    au-delà de `ceiling` numéros essayés : `NamingError` de code `no_free_number`.
    """
    engine = NamingEngine(template, transforms=transforms, rules=rules, existing=taken)
    context = NamingContext(values={IDNO_FIELD: idno})
    start = template.counter_config(0).start
    for number in range(start, start + ceiling + 1):
        engine.state = engine.state.with_next(0, number)
        check = engine.check(context)
        if check.error is not None:
            raise check.error
        if not check.problems:
            return check.name
        if any(problem.code != "duplicate" for problem in check.problems):
            raise NameValidationError(check.name, check.problems)
    raise NamingError(
        msg("msg.naming.no_free_number", ceiling=ceiling, base=name_base(idno, transforms)),
        code="no_free_number",
    )


def chart_name(
    template: NamingTemplate,
    transforms: Sequence[CharTransform],
    rules: NameRules,
    idno: str,
    taken: Iterable[str],
) -> str:
    """Nom de la photo de charte de `idno` ; `NameValidationError` s'il est refusé ou pris."""
    engine = NamingEngine(template, transforms=transforms, rules=rules, existing=taken)
    return engine.commit(NamingContext(values={IDNO_FIELD: idno}))


def series_names(template: NamingTemplate, base: str, names: Iterable[str]) -> list[str]:
    """Les noms de `names` qui sont des noms de série de `base`, triés."""
    return sorted({n for n in names if is_series_name(template, base, n)})


def idno_text_problem(idno: str) -> str | None:
    """Raison du refus d'un idno déjà rogné et normalisé NFC, ou `None`."""
    if any(unicodedata.category(c) == "Cc" for c in idno):
        return msg("msg.naming.idno_control_characters")
    if len(idno) > MAX_IDNO_LENGTH:
        return msg("msg.naming.idno_too_long", max=MAX_IDNO_LENGTH)
    return None


def normalize_idno(text: str) -> str:
    """Idno saisi ou lu : NFC puis espaces de bord retirés."""
    return unicodedata.normalize("NFC", text).strip()
