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
from .series import (
    FREE_NUMBER_CEILING,
    MAX_IDNO_LENGTH,
    chart_name,
    first_free_name,
    idno_text_problem,
    is_series_name,
    name_base,
    normalize_idno,
    series_names,
    series_regex,
)
from .state import CounterState
from .template import CounterConfig, NamingTemplate
from .transforms import CharTransform, FileSafe, file_safe
from .validation import NameRules, check_name, fold_all, fold_name

__all__ = [
    "FREE_NUMBER_CEILING",
    "MAX_IDNO_LENGTH",
    "CharTransform",
    "CounterConfig",
    "CounterState",
    "FileSafe",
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
    "chart_name",
    "check_name",
    "contexts_from_rows",
    "file_safe",
    "first_free_name",
    "fold_all",
    "fold_name",
    "idno_text_problem",
    "is_series_name",
    "name_base",
    "normalize_idno",
    "read_csv_rows",
    "render",
    "series_names",
    "series_regex",
]
