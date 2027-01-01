from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QLineEdit

from core import theme
from views.widgets.ui.base import parseLabelArgs


class LineEdit(QLineEdit):
    def __init__(self, *args: object) -> None:
        text, parent = parseLabelArgs(args)
        super().__init__(parent)
        self.setFrame(False)
        font = QFont()
        font.setPixelSize(14)
        self.setFont(font)
        if text:
            self.setText(text)
        self._hover = False
        theme.themeChanged.connect(self._onThemeChanged)

    def _onThemeChanged(self, _theme: object = None) -> None:
        self.update()

    def enterEvent(self, event: object) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def _underlineColor(self) -> QColor:
        if self.hasFocus():
            return theme.themeColor()
        is_dark = theme.isDark()
        base = QColor(255, 255, 255, 45) if is_dark else QColor(0, 0, 0, 45)
        if self._hover:
            return QColor(255, 255, 255, 90) if is_dark else QColor(0, 0, 0, 90)
        return base

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self.styleSheet():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = self._underlineColor()
        width = 2.0 if self.hasFocus() else 1.0
        painter.setPen(QPen(color, width))
        y = self.height() - width / 2
        painter.drawLine(1, int(y), self.width() - 1, int(y))
        painter.end()


class PasswordLineEdit(LineEdit):
    def __init__(self, *args: object) -> None:
        super().__init__(*args)
        self.setEchoMode(QLineEdit.EchoMode.Password)


class SearchLineEdit(LineEdit):
    def __init__(self, *args: object) -> None:
        super().__init__(*args)
        self.setTextMargins(30, 0, 28, 0)

    def _clearRect(self) -> QRectF:
        return QRectF(self.width() - 26, (self.height() - 20) / 2, 20, 20)

    def mouseReleaseEvent(self, event: object) -> None:
        position = event.position()  # type: ignore[attr-defined]
        if self.text() and self._clearRect().contains(position):
            self.clear()
            return
        super().mouseReleaseEvent(event)  # type: ignore[arg-type]

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self.styleSheet():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        is_dark = theme.isDark()
        color = QColor(255, 255, 255, 150) if is_dark else QColor(0, 0, 0, 150)

        pen = QPen(color, 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        cx = 14.0
        cy = self.height() / 2.0
        painter.drawEllipse(QRectF(cx - 5, cy - 6, 10, 10))
        painter.drawLine(int(cx + 3.5), int(cy + 2.5), int(cx + 7), int(cy + 6))

        if self.text():
            rect = self._clearRect()
            center = rect.center()
            painter.drawLine(
                int(center.x() - 4),
                int(center.y() - 4),
                int(center.x() + 4),
                int(center.y() + 4),
            )
            painter.drawLine(
                int(center.x() - 4),
                int(center.y() + 4),
                int(center.x() + 4),
                int(center.y() - 4),
            )
        painter.end()
