"""Moteur de nommage : formule, compteurs, transformations, validation.

Module pur (sans Qt, sans accès disque hors lecture d'un CSV passé en argument).
"""

from .context import NamingContext, contexts_from_rows, read_csv_rows
from .engine import NameCheck, NamingEngine, RenderResult, render
from .errors import (
    NameProblem,
    NameValidationError,
    NamingError,
    RenderError,
    TemplateSyntaxError,
)
from .series import is_series_name, name_base, series_regex
from .state import CounterState
from .template import CounterConfig, NamingTemplate
from .transforms import CharTransform
from .validation import NameRules, check_name, fold_all, fold_name

__all__ = [
    "CharTransform",
    "CounterConfig",
    "CounterState",
    "NameCheck",
    "NameProblem",
    "NameRules",
    "NameValidationError",
    "NamingContext",
    "NamingEngine",
    "NamingError",
    "NamingTemplate",
    "RenderError",
    "RenderResult",
    "TemplateSyntaxError",
    "check_name",
    "contexts_from_rows",
    "fold_all",
    "fold_name",
    "is_series_name",
    "name_base",
    "read_csv_rows",
    "render",
    "series_regex",
]
