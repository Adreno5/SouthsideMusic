from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QWidget
from qframelesswindow import FramelessWindow

from core import theme


class SBaseWindow(FramelessWindow):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.hBoxLayout = QHBoxLayout(self)
        self.hBoxLayout.setContentsMargins(0, 0, 0, 0)
        self.hBoxLayout.setSpacing(0)
        theme.themeChanged.connect(self._onThemeChanged)

    def _onThemeChanged(self, _theme: object = None) -> None:
        self.update()

    @property
    def backgroundColor(self) -> QColor:
        return QColor(32, 32, 32) if theme.isDark() else QColor(240, 244, 249)

    def setMicaEffectEnabled(self, enable: bool) -> None:
        pass
