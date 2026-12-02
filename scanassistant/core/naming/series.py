"""Motif de série : reconnaît sur disque les noms qu'une formule produit pour un idno."""

from __future__ import annotations

import re
from collections.abc import Sequence

from .context import NamingContext
from .engine import render
from .template import CounterToken, FieldToken, Literal, NamingTemplate
from .transforms import CharTransform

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
