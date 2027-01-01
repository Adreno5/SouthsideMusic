from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPen
from PySide6.QtWidgets import QWidget

from core import theme
from views.widgets.ui.base import SGLWidget, renderBackdrop


class Slider(SGLWidget):
    valueChanged = Signal(int)
    sliderPressed = Signal()
    sliderReleased = Signal()
    sliderMoved = Signal(int)

    def __init__(self, *args: object) -> None:
        orientation = Qt.Orientation.Horizontal
        parent: QWidget | None = None
        for item in args:
            if isinstance(item, Qt.Orientation):
                orientation = item
            elif isinstance(item, QWidget):
                parent = item
        super().__init__(parent)
        self._orientation = orientation
        self._minimum = 0
        self._maximum = 100
        self._value = 0
        self._singleStep = 1
        self._pageStep = 10
        self._pressed = False
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(24)
        theme.themeChanged.connect(self._onThemeChanged)

    def _onThemeChanged(self, _theme: object = None) -> None:
        self.update()

    def sizeHint(self) -> QSize:
        if self._orientation == Qt.Orientation.Horizontal:
            return QSize(120, 24)
        return QSize(24, 120)

    def orientation(self) -> Qt.Orientation:
        return self._orientation

    def setOrientation(self, orientation: Qt.Orientation) -> None:
        self._orientation = orientation
        self.updateGeometry()
        self.update()

    def minimum(self) -> int:
        return self._minimum

    def maximum(self) -> int:
        return self._maximum

    def value(self) -> int:
        return self._value

    def singleStep(self) -> int:
        return self._singleStep

    def pageStep(self) -> int:
        return self._pageStep

    def setMinimum(self, minimum: int) -> None:
        self.setRange(minimum, self._maximum)

    def setMaximum(self, maximum: int) -> None:
        self.setRange(self._minimum, maximum)

    def setRange(self, minimum: int, maximum: int) -> None:
        if maximum < minimum:
            maximum = minimum
        self._minimum = minimum
        self._maximum = maximum
        self.setValue(
            min(self._value, maximum)
            if self._value > maximum
            else max(self._value, minimum)
        )

    def setSingleStep(self, step: int) -> None:
        if step >= 1:
            self._singleStep = step

    def setPageStep(self, step: int) -> None:
        if step >= 1:
            self._pageStep = step

    def setValue(self, value: int) -> None:
        value = max(self._minimum, min(int(value), self._maximum))
        step = max(self._singleStep, 1)
        value = self._minimum + round((value - self._minimum) / step) * step
        value = max(self._minimum, min(value, self._maximum))
        if value == self._value:
            return
        self._value = value
        self.update()
        self.valueChanged.emit(value)

    def _handleRadius(self) -> float:
        return 8.0 if (self._hover or self._pressed) else 7.0

    def _metrics(self) -> tuple[float, float, float]:
        radius = self._handleRadius()
        margin = radius + 1.0
        if self._orientation == Qt.Orientation.Horizontal:
            usable = max(self.width() - 2 * margin, 1.0)
            return margin, usable, self.height() / 2.0
        usable = max(self.height() - 2 * margin, 1.0)
        return margin, usable, self.width() / 2.0

    def _ratio(self) -> float:
        span = max(self._maximum - self._minimum, 1)
        return max(0.0, min((self._value - self._minimum) / span, 1.0))

    def _valueAt(self, x: float, y: float) -> int:
        margin, usable, _ = self._metrics()
        position = x if self._orientation == Qt.Orientation.Horizontal else y
        ratio = max(0.0, min((position - margin) / usable, 1.0))
        return self._minimum + round(ratio * (self._maximum - self._minimum))

    def enterEvent(self, event: object) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._pressed = True
            self.sliderPressed.emit()
            position = event.position()
            self.setValue(self._valueAt(position.x(), position.y()))
            self.update()
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._pressed and self.isEnabled():
            position = event.position()
            self.setValue(self._valueAt(position.x(), position.y()))
            self.sliderMoved.emit(self._value)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._pressed:
            self._pressed = False
            self.sliderReleased.emit()
            self.update()
        event.accept()

    def wheelEvent(self, event: object) -> None:
        delta = event.angleDelta().y()  # type: ignore[attr-defined]
        if delta:
            self.setValue(
                self._value + (self._singleStep if delta > 0 else -self._singleStep)
            )
            event.accept()  # type: ignore[attr-defined]
        else:
            event.ignore()  # type: ignore[attr-defined]

    def keyPressEvent(self, event: object) -> None:
        key = event.key()  # type: ignore[attr-defined]
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Down):
            self.setValue(self._value - self._singleStep)
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Up):
            self.setValue(self._value + self._singleStep)
        elif key == Qt.Key.Key_PageDown:
            self.setValue(self._value - self._pageStep)
        elif key == Qt.Key.Key_PageUp:
            self.setValue(self._value + self._pageStep)
        else:
            super().keyPressEvent(event)  # type: ignore[arg-type]

    def paintGL(self) -> None:
        if self.renderingBackdrop:
            return
        painter = self.beginPaint()
        renderBackdrop(painter, self)
        if not self.isEnabled():
            painter.setOpacity(0.4)

        margin, usable, center = self._metrics()
        radius = self._handleRadius()
        ratio = self._ratio()
        is_dark = theme.isDark()
        track_color = QColor(255, 255, 255, 22) if is_dark else QColor(0, 0, 0, 22)
        track_thickness = 4.0

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        if self._orientation == Qt.Orientation.Horizontal:
            painter.drawRoundedRect(
                QRectF(margin, center - track_thickness / 2, usable, track_thickness),
                track_thickness / 2,
                track_thickness / 2,
            )
            position = margin + usable * ratio
            painter.setBrush(theme.themeColor())
            painter.drawRoundedRect(
                QRectF(
                    margin,
                    center - track_thickness / 2,
                    max(usable * ratio, track_thickness),
                    track_thickness,
                ),
                track_thickness / 2,
                track_thickness / 2,
            )
            handle_center = (position, center)
        else:
            painter.drawRoundedRect(
                QRectF(center - track_thickness / 2, margin, track_thickness, usable),
                track_thickness / 2,
                track_thickness / 2,
            )
            position = margin + usable * ratio
            painter.setBrush(theme.themeColor())
            painter.drawRoundedRect(
                QRectF(
                    center - track_thickness / 2,
                    margin,
                    track_thickness,
                    max(usable * ratio, track_thickness),
                ),
                track_thickness / 2,
                track_thickness / 2,
            )
            handle_center = (center, position)

        handle_rect = QRectF(
            handle_center[0] - radius,
            handle_center[1] - radius,
            2 * radius,
            2 * radius,
        )
        painter.setBrush(QColor(255, 255, 255) if not is_dark else QColor(50, 50, 50))
        painter.setPen(
            QPen(QColor(0, 0, 0, 30) if not is_dark else QColor(255, 255, 255, 26), 1)
        )
        painter.drawEllipse(handle_rect)
        inner = handle_rect.adjusted(
            radius * 0.45, radius * 0.45, -radius * 0.45, -radius * 0.45
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.themeColor())
        painter.drawEllipse(inner)
        painter.end()
