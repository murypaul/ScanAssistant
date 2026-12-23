"""Erreurs du moteur de nommage : toujours explicites, jamais une exception Python brute."""

from __future__ import annotations

from dataclasses import dataclass

from scanassistant.i18n import msg


class NamingError(ValueError):
    """Formule ou valeur inexploitable.

    `reason` est la phrase seule ; `position` est le décalage (base 0) dans la
    formule quand il est connu ; `code` est un identifiant stable pour l'interface.
    """

    def __init__(
        self,
        reason: str,
        *,
        position: int | None = None,
        template: str | None = None,
        code: str = "invalid",
    ) -> None:
        self.reason = reason
        self.position = position
        self.template = template
        self.code = code
        super().__init__(
            reason
            if position is None
            else msg("msg.naming.at_position", reason=reason, position=position, template=template)
        )


class TemplateSyntaxError(NamingError):
    """La formule ne se lit pas : accolade non fermée, champ invalide, format inconnu."""


class RenderError(NamingError):
    """La formule est valide mais le contexte ne permet pas de produire un nom."""


@dataclass(frozen=True)
class NameProblem:
    """Un défaut d'un nom produit ; `code` est stable, `message` est en anglais."""

    code: str
    message: str


class NameValidationError(NamingError):
    """Le nom produit est refusé ; `problems` les liste toutes."""

    def __init__(self, name: str, problems: tuple[NameProblem, ...]) -> None:
        self.name = name
        self.problems = problems
        reasons = tuple(p.message for p in problems)
        super().__init__(
            msg("msg.naming.invalid_name", name=name, reasons=reasons), code=problems[0].code
        )
