"""Qt's own strings (dialog buttons, wizard, text field menus) and number format."""

from __future__ import annotations

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtWidgets import QApplication

from scanassistant.journal.techlog import get_logger

_LOCALES = {
    "fr": QLocale(QLocale.Language.French, QLocale.Country.France),
    "en": QLocale(QLocale.Language.English, QLocale.Country.UnitedStates),
}
_installed: list[QTranslator] = []


def apply_qt_language(app: QApplication, language: str) -> None:
    """Sets Qt to `language`; a missing translation file only leaves Qt's buttons in English."""
    QLocale.setDefault(_LOCALES.get(language, _LOCALES["en"]))
    while _installed:
        app.removeTranslator(_installed.pop())
    if language == "en":
        return
    translator = QTranslator(app)
    folder = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if not translator.load(f"qtbase_{language}", folder):
        get_logger().warning("Qt translation %s not found in %s", language, folder)
        return
    app.installTranslator(translator)
    _installed.append(translator)
