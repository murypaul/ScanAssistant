"""Production des noms : `render` (pure), `NamingEngine` (état, unicité, aperçu)."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from scanassistant.i18n import msg

from .context import NamingContext
from .errors import NameProblem, NameValidationError, NamingError, RenderError
from .state import CounterState
from .template import (
    DEFAULT_DATE_FORMAT,
    CounterToken,
    FieldToken,
    Literal,
    NamingTemplate,
    date_to_strftime,
    parse_reference,
)
from .transforms import CharTransform, apply_field_transforms, apply_name_transforms
from .validation import NameRules, check_name, fold_all, fold_name

_MAX_LISTED = 8


@dataclass(frozen=True)
class RenderResult:
    """Nom produit et état des compteurs après ce nom (l'état reçu n'est pas modifié)."""

    name: str
    state: CounterState


def _raw_value(
    context: NamingContext, name: str, column: str | None, position: int, template: NamingTemplate
) -> str:
    if name == "date":
        if context.now is None:
            raise RenderError(
                msg("msg.naming.no_date"),
                position=position,
                template=template.pattern,
                code="no_date",
            )
        return context.now.isoformat()
    if name == "col":
        assert column is not None
        value = context.column(column)
        if value is None:
            available = ", ".join(repr(c) for c in list(context.columns)[:_MAX_LISTED])
            raise RenderError(
                msg("msg.naming.unknown_column", column=column, available=available or "none"),
                position=position,
                template=template.pattern,
                code="unknown_column",
            )
        return value
    value = context.get(name)
    if value is None:
        available = ", ".join(sorted({*context.values, *context.columns})[:_MAX_LISTED])
        raise RenderError(
            msg("msg.naming.missing_field", name=name, available=available or "none"),
            position=position,
            template=template.pattern,
            code="missing_field",
        )
    return value


def _format_field(token: FieldToken, context: NamingContext, template: NamingTemplate) -> str:
    if token.name == "date":
        _raw_value(context, "date", None, token.position, template)  # lève si pas de date
        assert context.now is not None
        return context.now.strftime(date_to_strftime(token.fmt or DEFAULT_DATE_FORMAT))
    value = _raw_value(context, token.name, token.column, token.position, template)
    if not value.strip() and not template.allow_empty_fields:
        raise RenderError(
            msg("msg.naming.empty_field", label=token.label),
            position=token.position,
            template=template.pattern,
            code="empty_field",
        )
    fmt = token.fmt
    if fmt is None:
        return value
    if fmt == "upper":
        return value.upper()
    if fmt == "lower":
        return value.lower()
    if not (value.isascii() and value.isdigit()):
        raise RenderError(
            msg("msg.naming.not_a_number", format=fmt, value=value),
            position=token.position,
            template=template.pattern,
            code="not_a_number",
        )
    return value.zfill(len(fmt))


def _reset_key(
    reference: str, context: NamingContext, position: int, template: NamingTemplate
) -> str:
    name, column = parse_reference(reference)
    value = _raw_value(context, name, column, position, template)
    return value[:10] if name == "date" else value  # date : changement de jour


def render(
    template: NamingTemplate,
    context: NamingContext,
    state: CounterState | None = None,
    transforms: Sequence[CharTransform] = (),
) -> RenderResult:
    """Nom pour `context`, sans effet de bord.

    `state` n'est pas modifié ; l'état suivant est dans le résultat et ne doit être
    adopté (`NamingEngine.commit`) que si le nom est finalement retenu.
    """
    state = state or CounterState()
    after = state.copy()
    parts: list[str] = []
    for token in template.tokens:
        if isinstance(token, Literal):
            parts.append(token.text)
        elif isinstance(token, FieldToken):
            text = _format_field(token, context, template)
            parts.append(apply_field_transforms(text, token.label, transforms))
        elif isinstance(token, CounterToken):
            config = template.counter_config(token.index)
            key = str(token.index)
            value = state.next_values.get(key, config.start)
            if config.reset_on is not None:
                current = _reset_key(config.reset_on, context, token.position, template)
                if state.reset_keys.get(key) != current:
                    value = config.start
                after.reset_keys[key] = current
            if value < 0:
                raise RenderError(
                    msg("msg.naming.counter_below_zero"),
                    position=token.position,
                    template=template.pattern,
                    code="counter",
                )
            after.next_values[key] = value + config.step
            parts.append(str(value).zfill(token.width))
    name = unicodedata.normalize("NFC", apply_name_transforms("".join(parts), transforms))
    return RenderResult(name, after)


@dataclass(frozen=True)
class NameCheck:
    """Un nom prévu ou produit, avec ses défauts ; `error` si la formule n'a pas rendu."""

    name: str
    problems: tuple[NameProblem, ...] = ()
    error: NamingError | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and not self.problems


class NamingEngine:
    """Formule + transformations + règles + noms déjà pris + compteurs.

    `existing` : noms déjà utilisés (comparaison insensible à la casse), fournis
    par l'appelant ; le moteur y ajoute chaque nom validé par `commit`.
    """

    def __init__(
        self,
        template: NamingTemplate,
        *,
        transforms: Iterable[CharTransform] = (),
        rules: NameRules | None = None,
        state: CounterState | None = None,
        existing: Iterable[str] = (),
    ) -> None:
        self.template = template
        self.transforms = tuple(transforms)
        self.rules = rules or NameRules()
        self.state = state or CounterState()
        self._taken = set(fold_all(existing))

    def render(self, context: NamingContext) -> str:
        """Nom du prochain `commit` pour ce contexte, sans validation ni effet de bord."""
        return render(self.template, context, self.state, self.transforms).name

    def check(self, context: NamingContext) -> NameCheck:
        """Nom et défauts (validité, unicité) ; une erreur de formule est capturée."""
        try:
            result = render(self.template, context, self.state, self.transforms)
        except NamingError as exc:
            return NameCheck("", error=exc)
        return NameCheck(result.name, check_name(result.name, self.rules, self._taken))

    def commit(self, context: NamingContext) -> str:
        """Produit le nom, le réserve et avance les compteurs.

        Lève `NamingError` (`NameValidationError` pour un nom refusé) sans rien
        modifier : jamais de suffixe ajouté en silence.
        """
        result = render(self.template, context, self.state, self.transforms)
        problems = check_name(result.name, self.rules, self._taken)
        if problems:
            raise NameValidationError(result.name, problems)
        self.state = result.state
        self._taken.add(fold_name(result.name))
        return result.name

    def release(self, name: str) -> None:
        """Libère un nom réservé (prise rejetée) ; les compteurs ne reculent pas."""
        self._taken.discard(fold_name(name))

    def preview(self, n: int, contexts: NamingContext | Iterable[NamingContext]) -> list[NameCheck]:
        """Les `n` prochains noms, sans aucun effet de bord sur le moteur.

        `contexts` : un seul contexte (réutilisé `n` fois, seuls les compteurs
        avancent) ou un itérable (ligne suivante du CSV, etc.) ; l'aperçu s'arrête
        à `n` noms ou à la fin de l'itérable. Comme `commit`, un nom refusé
        n'avance pas les compteurs et ne réserve pas son nom.
        """
        if isinstance(contexts, NamingContext):
            source: Iterable[NamingContext] = (contexts for _ in range(n))
        else:
            source = contexts
        state = self.state.copy()
        taken = set(self._taken)
        items: list[NameCheck] = []
        for index, context in enumerate(source):
            if index >= n:
                break
            try:
                result = render(self.template, context, state, self.transforms)
            except NamingError as exc:
                items.append(NameCheck("", error=exc))
                continue
            problems = check_name(result.name, self.rules, taken)
            items.append(NameCheck(result.name, problems))
            if not problems:
                state = result.state
                taken.add(fold_name(result.name))
        return items
