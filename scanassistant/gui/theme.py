"""Single dark theme."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

# Warm neutral base (not cool blue-grey): the app runs in a fully dark room
# with the screen as the only light source, where a warm base is easier on
# the eyes over a long session than a blue-tinted one.
BACKGROUND = "#211f1d"
SURFACE = "#2a2724"
BORDER = "#3a352e"  # decorative dividers only (panes, menu separators) — no
# contrast requirement, not the boundary of an interactive control.
BORDER_STRONG = "#8f8168"  # QLineEdit/QComboBox/QSpinBox/QPushButton borders:
# checked at 3.5:1+ against SURFACE, BORDER alone measures under 2:1 there.
TEXT_PRIMARY = "#ece7df"
TEXT_SECONDARY = "#998d7d"  # checked at 4.5:1+ against BACKGROUND and SURFACE
TEXT_DISABLED = "#655d52"  # unavailable menu entries: well under the secondary text
ACCENT = "#5f9bd6"  # focus/selection/primary actions — deliberately not a
# status color: ACCENT_OK must mean "reliable framing", nothing else.
ACCENT_OK = "#7cc47f"
ACCENT_WARNING = "#e0a458"
ACCENT_CRITICAL = "#e2685c"
PREVIEW_BACKGROUND = "#171310"
# Centering symbol drawn over the live view: bright, saturated colours that
# read on the camera image, not on the app surface (hence no relation to ACCENT_*).
LIVE_VIEW_GUIDE_COLORS = {
    "red": "#ff2a2a",
    "yellow": "#ffe83a",
    "green": "#3aff5c",
    "cyan": "#3af0ff",
    "white": "#ffffff",
}
LIVE_VIEW_GUIDE_ALPHA_FULL = 150  # the light full cross (0-255)
LIVE_VIEW_GUIDE_HALO_ALPHA = 170  # dark halo under the other styles
LIVE_VIEW_GUIDE_HALO_ALPHA_FULL = 55
ACCENT_WARNING_BG = "#3a2f1f"  # dark amber banner
ACCENT_CRITICAL_BG = "#3a231f"  # dark red banner


def _rgb(color: str) -> str:
    """Composantes décimales d'une couleur `#rrggbb`, pour un `rgba()` de feuille de style."""
    return ", ".join(str(int(color[i : i + 2], 16)) for i in (1, 3, 5))


_MIN_TARGET_PX = 32
_RESOURCES_DIR = Path(__file__).resolve().parent.parent / "resources"

# ui.brightness: dims text/surfaces uniformly — never the preview
# (PREVIEW_BACKGROUND is never passed to _scaled) nor the semantic accent
# colors (RELIABLE/WARNING/CRITICAL must stay recognizable at any setting).
_BRIGHTNESS_FACTORS = {"normal": 1.0, "dimmed": 0.75, "minimal": 0.5}


def _scaled(hex_color: str, brightness: str) -> str:
    factor = _BRIGHTNESS_FACTORS[brightness]
    if factor >= 1.0:
        return hex_color
    color = QColor(hex_color)
    hue, saturation, lightness, alpha = cast("tuple[float, float, float, float]", color.getHslF())
    color.setHslF(hue, saturation, lightness * factor, alpha)
    return color.name()


def apply_theme(app: QApplication, brightness: str = "normal") -> None:
    """Applies the standard dark palette to the whole application."""
    app.setStyle("Fusion")
    app.setPalette(_build_palette(brightness))
    app.setStyleSheet(_build_qss(brightness))


def _build_palette(brightness: str) -> QPalette:
    palette = QPalette()
    background = QColor(_scaled(BACKGROUND, brightness))
    surface = QColor(_scaled(SURFACE, brightness))
    text = QColor(_scaled(TEXT_PRIMARY, brightness))
    disabled_text = QColor(_scaled(TEXT_SECONDARY, brightness))

    palette.setColor(QPalette.ColorRole.Window, background)
    palette.setColor(QPalette.ColorRole.WindowText, text)
    palette.setColor(QPalette.ColorRole.Base, surface)
    palette.setColor(QPalette.ColorRole.AlternateBase, background)
    palette.setColor(QPalette.ColorRole.ToolTipBase, surface)
    palette.setColor(QPalette.ColorRole.ToolTipText, text)
    palette.setColor(QPalette.ColorRole.Text, text)
    palette.setColor(QPalette.ColorRole.Button, surface)
    palette.setColor(QPalette.ColorRole.ButtonText, text)
    palette.setColor(QPalette.ColorRole.BrightText, QColor(ACCENT_CRITICAL))
    palette.setColor(QPalette.ColorRole.Link, QColor(ACCENT))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT))
    palette.setColor(QPalette.ColorRole.HighlightedText, background)

    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, disabled_text)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, disabled_text)
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, disabled_text)
    return palette


def _build_qss(brightness: str) -> str:
    background = _scaled(BACKGROUND, brightness)
    surface = _scaled(SURFACE, brightness)
    border = _scaled(BORDER, brightness)
    border_strong = _scaled(BORDER_STRONG, brightness)
    text_primary = _scaled(TEXT_PRIMARY, brightness)
    text_secondary = _scaled(TEXT_SECONDARY, brightness)
    text_disabled = _scaled(TEXT_DISABLED, brightness)
    warning_bg = _scaled(ACCENT_WARNING_BG, brightness)
    critical_bg = _scaled(ACCENT_CRITICAL_BG, brightness)
    return f"""
    QWidget {{
        background-color: {background};
        color: {text_primary};
        font-size: 12pt;
    }}
    QMainWindow, QDialog {{
        background-color: {background};
    }}
    QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
        background-color: {surface};
        border: 1px solid {border_strong};
        border-radius: 3px;
        padding: 4px;
        selection-background-color: {ACCENT};
        selection-color: {background};
    }}
    QSpinBox, QDoubleSpinBox {{
        padding-right: 26px;
    }}
    QSpinBox::up-button, QDoubleSpinBox::up-button {{
        subcontrol-origin: border;
        subcontrol-position: top right;
        width: 22px;
        border-left: 1px solid {border_strong};
        border-bottom: 1px solid {border};
    }}
    QSpinBox::down-button, QDoubleSpinBox::down-button {{
        subcontrol-origin: border;
        subcontrol-position: bottom right;
        width: 22px;
        border-left: 1px solid {border_strong};
    }}
    QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
        image: url({_RESOURCES_DIR.joinpath("spin_up.png").as_posix()});
        width: 10px;
        height: 6px;
    }}
    QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
        image: url({_RESOURCES_DIR.joinpath("spin_down.png").as_posix()});
        width: 10px;
        height: 6px;
    }}
    QListView, QTreeView, QTableView {{
        background-color: {surface};
        /* Softer than an editable field's border: these are read-only
        display panels (history, export queue, CSV/log viewers), not
        controls the operator types into — the strong tan boundary made
        them read as a big editable box and drew the eye more than the
        rows inside it. */
        border: 1px solid {border};
        border-radius: 3px;
        padding: 4px;
        gridline-color: {border};
        alternate-background-color: {background};
        selection-background-color: {ACCENT};
        selection-color: {background};
    }}
    QHeaderView::section {{
        background-color: {surface};
        color: {text_secondary};
        border: none;
        border-bottom: 1px solid {border};
        padding: 4px;
    }}
    QPushButton {{
        background-color: {surface};
        border: 1px solid {border_strong};
        border-radius: 3px;
        padding: 6px 14px;
        min-height: {_MIN_TARGET_PX}px;
    }}
    QPushButton:hover {{
        border-color: {ACCENT};
    }}
    QPushButton:pressed {{
        background-color: {border};
    }}
    QPushButton:default {{
        border-color: {ACCENT};
    }}
    QPushButton[role="primary-action"] {{
        background-color: {surface};
        color: {text_primary};
        border: 2px solid {ACCENT};
        font-weight: 600;
        padding: 6px 14px;
    }}
    QPushButton[role="primary-action"]:hover {{
        background-color: {border};
    }}
    QPushButton[role="primary-action"]:pressed {{
        background-color: {border};
        border-color: {text_secondary};
    }}
    QPushButton[role="primary-action"]:disabled {{
        border-color: {border_strong};
        color: {text_secondary};
    }}
    QPushButton[role="destructive"] {{
        background-color: {surface};
        color: {ACCENT_CRITICAL};
        border: 1px solid {ACCENT_CRITICAL};
    }}
    QPushButton[role="destructive"]:hover {{
        background-color: {ACCENT_CRITICAL_BG};
    }}
    QPushButton[role="destructive"]:pressed {{
        background-color: {ACCENT_CRITICAL_BG};
    }}
    QPushButton[role="live-view-icon"] {{
        background-color: {surface};
        border: 1px solid {border_strong};
        border-radius: 3px;
        padding: 2px;
    }}
    QPushButton[role="live-view-icon"]:hover {{
        border-color: {ACCENT};
    }}
    QTabWidget::pane {{
        border: 1px solid {border};
    }}
    QTabBar::tab {{
        background-color: {background};
        color: {text_secondary};
        padding: 8px 16px;
        min-height: {_MIN_TARGET_PX}px;
    }}
    QTabBar::tab:selected {{
        background-color: {surface};
        color: {text_primary};
        border-bottom: 2px solid {ACCENT};
    }}
    QMenuBar {{
        background-color: {background};
        border-bottom: 1px solid {border};
    }}
    QMenuBar::item:selected {{
        background-color: {surface};
    }}
    QMenu {{
        background-color: {surface};
        border: 1px solid {border};
    }}
    QMenu::item:selected {{
        background-color: {border};
    }}
    QMenu::item:disabled {{
        color: {text_disabled};
    }}
    QLabel[role="secondary"] {{
        color: {text_secondary};
    }}
    QLabel[role="warning"] {{
        color: {ACCENT_WARNING};
    }}
    QLabel[role="critical"] {{
        color: {ACCENT_CRITICAL};
    }}
    QLabel[role="ok"] {{
        color: {ACCENT_OK};
    }}
    QFrame#previewArea {{
        background-color: {PREVIEW_BACKGROUND};
    }}
    QWidget[role="stage-header"] {{
        background-color: {background};
        border-bottom: 1px solid {border};
    }}
    QWidget[role="info-panel"] {{
        background-color: {surface};
        border-left: 1px solid {border};
    }}
    QWidget[role="report-page"] {{
        background-color: {PREVIEW_BACKGROUND};
    }}
    QWidget[role="report-bar"] {{
        background-color: {background};
        border-bottom: 1px solid {border};
    }}
    QTextBrowser[role="report-view"] {{
        background-color: {PREVIEW_BACKGROUND};
        border: 0;
        border-radius: 0;
        padding: 18px 28px;
    }}
    QWidget[role="info-panel"] QLabel {{
        background-color: transparent;
    }}
    QWidget[role="info-panel"] QCheckBox {{
        background-color: transparent;
        spacing: 8px;
    }}
    QWidget[role="info-panel"] QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        border: 1px solid {border_strong};
        border-radius: 3px;
        background-color: {background};
    }}
    QWidget[role="info-panel"] QCheckBox::indicator:checked {{
        background-color: {ACCENT};
        border-color: {ACCENT};
    }}
    QPushButton[role="compact"] {{
        padding: 6px 6px;
    }}
    QWidget[role="panel-section"] {{
        background-color: transparent;
        border-top: 1px solid {border};
    }}
    QLabel[role="metric"] {{
        font-size: 22pt;
        font-weight: 600;
    }}
    QLabel[role="hint"] {{
        background-color: transparent;
        color: {text_secondary};
        font-size: 10pt;
    }}
    QLabel[role="hint-overlay"] {{
        background-color: rgba({_rgb(PREVIEW_BACKGROUND)}, 178);
        color: {text_secondary};
        font-size: 10pt;
        padding: 3px 8px;
        border-radius: 3px;
    }}
    QPushButton[role="step-tab"] {{
        background-color: transparent;
        border: none;
        border-bottom: 2px solid transparent;
        border-radius: 0;
        color: {text_secondary};
        padding: 0 2px;
        min-height: 0;
    }}
    QPushButton[role="step-tab"][current="true"] {{
        color: {text_primary};
        font-weight: 600;
        border-bottom-color: {ACCENT};
    }}
    QPushButton[role="header-link"] {{
        background-color: transparent;
        border: none;
        color: {text_secondary};
        padding: 4px 6px;
        min-height: 0;
    }}
    QPushButton[role="header-link"]:hover {{
        color: {text_primary};
        border: none;
    }}
    QWidget[role="segmented"] {{
        background-color: transparent;
        border: 1px solid {border_strong};
        border-radius: 3px;
    }}
    QPushButton[role="segment"] {{
        background-color: transparent;
        border: none;
        border-radius: 0;
        padding: 5px 4px;
    }}
    QPushButton[role="segment"]:checked {{
        background-color: {ACCENT};
        color: {background};
        font-weight: 600;
    }}
    QPushButton[role="segment"]:disabled {{
        color: {text_secondary};
    }}
    QPushButton[role="link"] {{
        background-color: transparent;
        border: none;
        color: {ACCENT};
        text-align: left;
        text-decoration: underline;
        padding: 2px 0;
        min-height: 0;
    }}
    QProgressBar[role="step-progress"], QProgressBar[role="tool-progress"] {{
        background-color: {background};
        border: none;
        border-radius: 3px;
        max-height: 6px;
        text-align: center;
    }}
    QProgressBar[role="step-progress"]::chunk, QProgressBar[role="tool-progress"]::chunk {{
        background-color: {ACCENT};
        border-radius: 3px;
    }}
    QStatusBar {{
        border-top: 1px solid {border};
    }}
    QStatusBar::item {{
        border: none;
    }}
    QWidget[role="tool-column"] {{
        background-color: {surface};
        border-right: 1px solid {border};
    }}
    QWidget[role="tool-column"] QLabel {{
        background-color: transparent;
    }}
    QLabel[role="tool-column-title"] {{
        color: {text_secondary};
        padding: 12px 12px 6px 15px;
    }}
    QPushButton[role="tool-button"] {{
        background-color: {surface};
        border: none;
        border-left: 3px solid transparent;
        border-radius: 0;
        text-align: left;
        padding: 6px 12px;
    }}
    QPushButton[role="tool-button"]:hover {{
        border-left-color: transparent;
    }}
    QPushButton[role="tool-button"]:checked {{
        background-color: {border};
        border-left-color: {ACCENT};
    }}
    QLabel[role="step-title"] {{
        font-size: 16pt;
        font-weight: bold;
    }}
    QLabel[role="mode-indicator"] {{
        color: {text_primary};
        padding: 0 8px;
    }}
    QWidget[role="console"] {{
        background-color: {background};
        border-top: 1px solid {border};
    }}
    QWidget[role="progress-row"] {{
        background-color: {background};
        border-top: 1px solid {border};
    }}
    QWidget[role="aside-strip"] {{
        background-color: {PREVIEW_BACKGROUND};
        border-left: 1px solid {border};
    }}
    QWidget[role="aside-strip"] QLabel {{
        background-color: transparent;
    }}
    QProgressBar[role="tool-progress"] {{
        max-height: 3px;
        margin: 0 12px 6px 15px;
    }}
    QPushButton[role="warning-banner"] {{
        background-color: {warning_bg};
        color: {text_primary};
        border: none;
        border-radius: 0px;
        text-align: left;
        padding: 8px 12px;
    }}
    QPushButton[role="warning-banner"]:hover {{
        background-color: {warning_bg};
        border: none;
    }}
    QPushButton[role="warning-banner-close"] {{
        background-color: {warning_bg};
        color: {text_primary};
        border: none;
        border-radius: 0px;
        font-size: 16px;
        padding: 8px 10px;
    }}
    QPushButton[role="warning-banner-close"]:hover {{
        background-color: {critical_bg};
    }}
    QWidget[role="critical-banner"] {{
        background-color: {critical_bg};
    }}
    QWidget[role="warning-bar"] {{
        background-color: {warning_bg};
    }}
    QWidget[role="warning-bar"] QLabel {{
        background-color: transparent;
    }}
    QPushButton[role="warning-banner-action"] {{
        background-color: {warning_bg};
        color: {text_primary};
        border: 1px solid {border_strong};
        border-radius: 3px;
        padding: 4px 10px;
        margin: 4px;
    }}
    QLineEdit[role="idno"] {{
        font-size: 15pt;
        padding: 6px 8px;
    }}
    QLineEdit[role="idno"][attention="true"] {{
        border: 2px solid {ACCENT_WARNING};
        padding: 5px 7px;
    }}
    QPushButton[role="chart"]:checked {{
        background-color: {ACCENT_WARNING};
        color: {background};
        border: 1px solid {ACCENT_WARNING};
    }}
    """
