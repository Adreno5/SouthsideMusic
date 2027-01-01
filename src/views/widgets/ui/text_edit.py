from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QFrame, QTextBrowser, QTextEdit, QWidget

from core import theme


class TextEdit(QTextEdit):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        font = QFont()
        font.setPixelSize(14)
        self.setFont(font)
        theme.themeChanged.connect(self._onThemeChanged)

    def _onThemeChanged(self, _theme: object = None) -> None:
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self.styleSheet():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(0, 0, -1, -1)
        pen = QPen(
            QColor(255, 255, 255, 26) if theme.isDark() else QColor(0, 0, 0, 26), 1
        )
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 5, 5)
        painter.end()


class TextBrowser(QTextBrowser):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        theme.themeChanged.connect(self._onThemeChanged)

    def _onThemeChanged(self, _theme: object = None) -> None:
        self.update()
