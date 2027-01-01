from __future__ import annotations

from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QLabel

from core import theme
from views.widgets.ui.base import parseLabelArgs


class _SLabel(QLabel):
    _pixelSize = 14
    _weight = QFont.Weight.Normal

    def __init__(self, *args: object) -> None:
        text, parent = parseLabelArgs(args)
        super().__init__(parent)
        self._lightColor = QColor(0, 0, 0)
        self._darkColor = QColor(255, 255, 255)
        font = self.font()
        font.setPixelSize(self._pixelSize)
        font.setWeight(self._weight)
        self.setFont(font)
        if text:
            self.setText(text)
        self._applyColor()
        theme.themeChanged.connect(self._onThemeChanged)

    def _onThemeChanged(self, _theme: object = None) -> None:
        self._applyColor()

    def _applyColor(self) -> None:
        color = self._darkColor if theme.isDark() else self._lightColor
        palette = self.palette()
        palette.setColor(palette.ColorRole.WindowText, color)
        self.setPalette(palette)

    def setTextColor(self, light: QColor | str, dark: QColor | str) -> None:
        self._lightColor = QColor(light)
        self._darkColor = QColor(dark)
        self._applyColor()


class CaptionLabel(_SLabel):
    _pixelSize = 12


class BodyLabel(_SLabel):
    _pixelSize = 14


class SubtitleLabel(_SLabel):
    _pixelSize = 20


class TitleLabel(_SLabel):
    _pixelSize = 28
