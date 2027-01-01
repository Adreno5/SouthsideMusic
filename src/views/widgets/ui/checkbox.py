from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import QCheckBox

from core import theme
from views.widgets.ui.base import parseLabelArgs


class CheckBox(QCheckBox):
    def __init__(self, *args: object) -> None:
        text, parent = parseLabelArgs(args)
        super().__init__(parent)
        font = QFont()
        font.setPixelSize(14)
        self.setFont(font)
        if text:
            self.setText(text)
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.themeChanged.connect(self._onThemeChanged)

    def _onThemeChanged(self, _theme: object = None) -> None:
        self.update()

    def hitButton(self, pos: QPoint) -> bool:
        return self.rect().contains(pos)

    def sizeHint(self) -> QSize:
        metrics = self.fontMetrics()
        text = self.text()
        width = 18 + (8 + metrics.horizontalAdvance(text) if text else 0)
        height = max(24, metrics.height() + 6)
        return QSize(int(width), int(height))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def enterEvent(self, event: object) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        if not self.isEnabled():
            painter.setOpacity(0.4)

        is_dark = theme.isDark()
        indicator = QRectF(1, (self.height() - 18) / 2, 18, 18)
        radius = 4.0
        checked = self.isChecked()

        if checked:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.themeColor())
            painter.drawRoundedRect(indicator, radius, radius)
            pen_color = QColor(255, 255, 255)
        else:
            border_color = (
                QColor(255, 255, 255, 140) if is_dark else QColor(0, 0, 0, 140)
            )
            if self._hover:
                border_color = theme.themeColor()
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(border_color, 1.4))
            painter.drawRoundedRect(
                indicator.adjusted(0.7, 0.7, -0.7, -0.7), radius, radius
            )
            pen_color = QColor(255, 255, 255) if is_dark else QColor(0, 0, 0)

        if checked:
            check = QPainterPath()
            check.moveTo(indicator.left() + 4.5, indicator.center().y())
            check.lineTo(indicator.left() + 7.5, indicator.center().y() + 3.2)
            check.lineTo(indicator.right() - 4.2, indicator.top() + 5.2)
            pen = QPen(pen_color, 1.8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(check)

        text = self.text()
        if text:
            painter.setFont(self.font())
            painter.setPen(QColor(255, 255, 255) if is_dark else QColor(0, 0, 0))
            text_rect = QRectF(
                indicator.right() + 8,
                0,
                self.width() - indicator.right() - 8,
                self.height(),
            )
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                text,
            )
        painter.end()
