"""Decimal fields that take both the point and the comma, whatever the screen language.

Qt drops the separator that is not the language's own: "0.4" typed in French would
silently become 4.
"""

from __future__ import annotations

from PySide6.QtGui import QDoubleValidator, QValidator
from PySide6.QtWidgets import QDoubleSpinBox


def _with_local_separator(text: str, decimal_point: str) -> str:
    return text.replace("," if decimal_point == "." else ".", decimal_point)


class DecimalSpinBox(QDoubleSpinBox):
    def validate(self, text: str, pos: int) -> object:
        return super().validate(_with_local_separator(text, self.locale().decimalPoint()), pos)

    def valueFromText(self, text: str) -> float:
        return super().valueFromText(_with_local_separator(text, self.locale().decimalPoint()))


class DecimalValidator(QDoubleValidator):
    def validate(self, text: str, pos: int) -> tuple[QValidator.State, str, int]:
        local = _with_local_separator(text, self.locale().decimalPoint())
        return super().validate(local, pos)
