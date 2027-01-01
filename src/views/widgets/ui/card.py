from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainterPath
from PySide6.QtWidgets import QWidget

from core import theme
from views.widgets.ui.base import SWidget, renderBackdrop


class CardWidget(SWidget):
    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._isClickEnabled = False
        self._borderRadius = 5
        self.isPressed = False
        self.isHover = False

    def setClickEnabled(self, enable: bool) -> None:
        self._isClickEnabled = enable
        self.update()

    def isClickEnabled(self) -> bool:
        return self._isClickEnabled

    def getBorderRadius(self) -> int:
        return self._borderRadius

    def setBorderRadius(self, radius: int) -> None:
        self._borderRadius = radius
        self.update()

    def _normalBackgroundColor(self) -> QColor:
        return QColor(255, 255, 255, 13 if theme.isDark() else 170)

    def _hoverBackgroundColor(self) -> QColor:
        return QColor(255, 255, 255, 21 if theme.isDark() else 64)

    def _pressedBackgroundColor(self) -> QColor:
        return QColor(255, 255, 255, 8 if theme.isDark() else 64)

    @property
    def backgroundColor(self) -> QColor:
        if self.isPressed:
            return self._pressedBackgroundColor()
        if self.isHover:
            return self._hoverBackgroundColor()
        return self._normalBackgroundColor()

    def enterEvent(self, event: object) -> None:
        self.isHover = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self.isHover = False
        self.isPressed = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.isPressed = event.button() == Qt.MouseButton.LeftButton
        self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.isPressed = False
        self.update()
        super().mouseReleaseEvent(event)
        self.clicked.emit()

    def paintGL(self) -> None:
        if self.renderingBackdrop:
            return
        painter = self.beginPaint()
        renderBackdrop(painter, self)
        w, h = self.width(), self.height()
        r = self._borderRadius
        d = 2 * r
        isDark = theme.isDark()

        if w > d + 2 and h > d + 2:
            path = QPainterPath()
            path.arcMoveTo(1, h - d - 1, d, d, 240)
            path.arcTo(1, h - d - 1, d, d, 225, -60)
            path.lineTo(1, r)
            path.arcTo(1, 1, d, d, -180, -90)
            path.lineTo(w - r, 1)
            path.arcTo(w - d - 1, 1, d, d, 90, -90)
            path.lineTo(w - 1, h - r)
            path.arcTo(w - d - 1, h - d - 1, d, d, 0, -60)

            topBorderColor = QColor(0, 0, 0, 15)
            if isDark:
                if self.isPressed:
                    topBorderColor = QColor(255, 255, 255, 18)
                elif self.isHover:
                    topBorderColor = QColor(255, 255, 255, 13)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(topBorderColor)
            painter.drawPath(path)

            bottomPath = QPainterPath()
            bottomPath.arcMoveTo(1, h - d - 1, d, d, 240)
            bottomPath.arcTo(1, h - d - 1, d, d, 240, 30)
            bottomPath.lineTo(w - r - 1, h - 1)
            bottomPath.arcTo(w - d - 1, h - d - 1, d, d, 270, 30)

            bottomBorderColor = topBorderColor
            if not isDark and self.isHover and not self.isPressed:
                bottomBorderColor = QColor(0, 0, 0, 27)
            painter.setPen(bottomBorderColor)
            painter.drawPath(bottomPath)

        painter.setPen(Qt.PenStyle.NoPen)
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setBrush(self.backgroundColor)
        painter.drawRoundedRect(rect, r, r)
        painter.end()
