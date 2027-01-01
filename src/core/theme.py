import logging
import os
import sys

from darkdetect import isDark as isDarkDarkdetect
import darkdetect
from qfluentwidgets import ThemeColor, qconfig, setFontFamilies, setThemeColor

from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetrics, QPalette
from PySide6.QtWidgets import QApplication

if sys.platform == 'win32':
    import winreg

_logger = logging.getLogger(__name__)
_is_dark = isDarkDarkdetect()
_system_theme_color = QColor(0, 120, 212)


def _primaryColor() -> QColor:
    return QColor(qconfig.get(qconfig.themeColor))


setattr(ThemeColor.PRIMARY, 'color', _primaryColor)


def loadUiFont(app: QApplication, family: str) -> str:
    path = os.path.join(
        os.path.dirname(__file__), '..', '..', 'fonts', 'HARMONYOS_SANS_SC_REGULAR.ttf'
    )
    bundled = QFontDatabase.applicationFontFamilies(
        QFontDatabase.addApplicationFont(path)
    )
    if not bundled:
        _logger.warning('failed to load %s, using the system font', path)
    default = bundled[0] if bundled else app.font().family()
    if not family or not QFontDatabase.hasFamily(family):
        family = default
    applyUiFont(app, family, default)
    return default


def applyUiFont(app: QApplication, family: str, default: str) -> None:
    families = [family]
    if family != default:
        sample = QFont(family)
        sample.setStyleStrategy(QFont.StyleStrategy.NoFontMerging)
        if not QFontMetrics(sample).inFont('你'):
            families.append(default)
    setFontFamilies(families)
    font = app.font()
    font.setFamilies(families)
    app.setFont(font)
    for widget in app.allWidgets():
        font = widget.font()
        if font.families() != families:
            font.setFamilies(families)
            widget.setFont(font)


def uiFont(size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    font = QApplication.font()
    font.setPointSize(size)
    font.setWeight(weight)
    return font


def readSystemThemeColor() -> QColor | None:
    if sys.platform == 'win32':
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\DWM'
            ) as key:
                value, _ = winreg.QueryValueEx(key, 'AccentColor')
        except OSError as e:
            _logger.exception(e)
            return None
        return QColor(value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFF)

    app = QApplication.instance()
    if app is None:
        return None
    color = app.palette().color(QPalette.ColorRole.Highlight)
    return color if color.isValid() else None


def applySystemThemeColor(color: QColor | None) -> None:
    global _system_theme_color
    if color is None or color == _system_theme_color:
        return
    _system_theme_color = QColor(color)
    if color != qconfig.get(qconfig.themeColor):
        setThemeColor(color)


def syncSystemThemeColor() -> None:
    applySystemThemeColor(readSystemThemeColor())


def getSystemThemeColor() -> QColor:
    return QColor(_system_theme_color)


def isDark() -> bool:
    return bool(_is_dark)


def isLight() -> bool:
    return not bool(_is_dark)


def getDarkdetect():
    return darkdetect
