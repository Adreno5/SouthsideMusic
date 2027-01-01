from __future__ import annotations

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPropertyAnimation,
    QRectF,
    Qt,
)
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QWidget

from core import theme
from views.widgets.ui.base import SGLWidget, renderBackdrop


class ProgressBar(SGLWidget):
    def __init__(self, parent: QWidget | None = None, useAni: bool = True) -> None:
        super().__init__(parent)
        self._minimum = 0
        self._maximum = 100
        self._value = 0
        self._displayValue = 0.0
        self._useAni = useAni
        self._error = False
        self._barColor: QColor | None = None
        self._background = QColor(0, 0, 0, 0)
        self._animation = QPropertyAnimation(self, b'displayValue', self)
        self._animation.setDuration(150)
        self._animation.setEasingCurve(QEasingCurve.Type.Linear)

    def getDisplayValue(self) -> float:
        return self._displayValue

    def setDisplayValue(self, value: float) -> None:
        self._displayValue = value
        self.update()

    displayValue = Property(float, getDisplayValue, setDisplayValue)

    def minimum(self) -> int:
        return self._minimum

    def maximum(self) -> int:
        return self._maximum

    def value(self) -> int:
        return self._value

    def setMinimum(self, minimum: int) -> None:
        self.setRange(minimum, self._maximum)

    def setMaximum(self, maximum: int) -> None:
        self.setRange(self._minimum, maximum)

    def setRange(self, minimum: int, maximum: int) -> None:
        if maximum < minimum:
            maximum = minimum
        self._minimum = minimum
        self._maximum = maximum
        self.setValue(self._value)

    def setValue(self, value: int) -> None:
        value = max(self._minimum, min(int(value), self._maximum))
        if value == self._value:
            return
        self._value = value
        if self._useAni:
            self._animation.stop()
            self._animation.setStartValue(self._displayValue)
            self._animation.setEndValue(float(value))
            self._animation.start()
        else:
            self._displayValue = float(value)
            self.update()

    def setCustomBarColor(
        self, light: QColor | str, dark: QColor | str | None = None
    ) -> None:
        self._barColor = QColor(
            dark if (dark is not None and theme.isDark()) else light
        )
        self.update()

    def setError(self, error: bool) -> None:
        self._error = error
        self.update()

    def isError(self) -> bool:
        return self._error

    def pause(self) -> None:
        self._animation.pause()

    def resume(self) -> None:
        self._animation.resume()

    def sizeHint(self):
        from PySide6.QtCore import QSize

        return QSize(120, 4)

    def paintGL(self) -> None:
        if self.renderingBackdrop:
            return
        painter = self.beginPaint()
        renderBackdrop(painter, self)
        width = float(self.width())
        height = float(self.height())
        bar_height = min(4.0, height)
        top = (height - bar_height) / 2
        radius = bar_height / 2

        painter.setPen(Qt.PenStyle.NoPen)
        track = QColor(255, 255, 255, 26) if theme.isDark() else QColor(0, 0, 0, 26)
        painter.setBrush(track)
        painter.drawRoundedRect(QRectF(0, top, width, bar_height), radius, radius)

        span = max(self._maximum - self._minimum, 1)
        ratio = max(0.0, min((self._displayValue - self._minimum) / span, 1.0))
        if ratio > 0.0:
            color = self._barColor if self._barColor is not None else theme.themeColor()
            if self._error:
                color = QColor(196, 43, 28)
            painter.setBrush(color)
            painter.drawRoundedRect(
                QRectF(0, top, max(width * ratio, bar_height), bar_height),
                radius,
                radius,
            )
        painter.end()


class ProgressRing(ProgressBar):
    def __init__(self, parent: QWidget | None = None, useAni: bool = True) -> None:
        super().__init__(parent, useAni)
        self._strokeWidth = 4.5

    def sizeHint(self):
        from PySide6.QtCore import QSize

        return QSize(100, 100)

    def setStrokeWidth(self, width: int) -> None:
        self._strokeWidth = max(1.0, float(width))
        self.update()

    def strokeWidth(self) -> float:
        return self._strokeWidth

    def paintGL(self) -> None:
        if self.renderingBackdrop:
            return
        painter = self.beginPaint()
        renderBackdrop(painter, self)
        rect = QRectF(self.rect()).adjusted(
            self._strokeWidth / 2,
            self._strokeWidth / 2,
            -self._strokeWidth / 2,
            -self._strokeWidth / 2,
        )
        track = QColor(255, 255, 255, 22) if theme.isDark() else QColor(0, 0, 0, 22)
        painter.setPen(
            QPen(
                track, self._strokeWidth, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap
            )
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(rect)

        span = max(self._maximum - self._minimum, 1)
        ratio = max(0.0, min((self._displayValue - self._minimum) / span, 1.0))
        color = self._barColor if self._barColor is not None else theme.themeColor()
        pen = QPen(
            color, self._strokeWidth, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap
        )
        painter.setPen(pen)
        painter.drawArc(rect, 90 * 16, int(-360 * 16 * ratio))
        painter.end()


class _IndeterminateBase(SGLWidget):
    def __init__(self, parent: QWidget | None = None, start: bool = True) -> None:
        super().__init__(parent)
        self._started = False
        self._paused = False
        self._phase = 0.0
        self._animation = QPropertyAnimation(self, b'phase', self)
        self._animation.setLoopCount(-1)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setDuration(1600)
        self._animation.setEasingCurve(QEasingCurve.Type.Linear)
        if start:
            self.start()

    def getPhase(self) -> float:
        return self._phase

    def setPhase(self, phase: float) -> None:
        self._phase = phase
        self.update()

    phase = Property(float, getPhase, setPhase)

    def start(self) -> None:
        self._started = True
        if self.isVisible():
            self._animation.start()

    def stop(self) -> None:
        self._started = False
        self._animation.stop()

    def isStarted(self) -> bool:
        return self._started

    def pause(self) -> None:
        self._paused = True
        self._animation.pause()

    def resume(self) -> None:
        self._paused = False
        self._animation.resume()

    def isPaused(self) -> bool:
        return self._paused

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        if self._started and not self._paused:
            self._animation.start()

    def hideEvent(self, event: object) -> None:
        super().hideEvent(event)  # type: ignore[arg-type]
        self._animation.stop()


class IndeterminateProgressBar(_IndeterminateBase):
    def sizeHint(self):
        from PySide6.QtCore import QSize

        return QSize(120, 4)

    def paintGL(self) -> None:
        if self.renderingBackdrop:
            return
        painter = self.beginPaint()
        renderBackdrop(painter, self)
        width = float(self.width())
        height = float(self.height())
        bar_height = min(4.0, height)
        top = (height - bar_height) / 2

        first = self._phase
        second = (self._phase + 0.6) % 1.0
        start = min(first, second) * width
        end = max(first, second) * width
        if end - start < bar_height * 4:
            end = min(width, start + bar_height * 4)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.themeColor())
        painter.drawRoundedRect(
            QRectF(start, top, end - start, bar_height), bar_height / 2, bar_height / 2
        )
        painter.end()


class IndeterminateProgressRing(_IndeterminateBase):
    def __init__(self, parent: QWidget | None = None, start: bool = True) -> None:
        super().__init__(parent, start)
        self._strokeWidth = 4.5

    def sizeHint(self):
        from PySide6.QtCore import QSize

        return QSize(80, 80)

    def setStrokeWidth(self, width: int) -> None:
        self._strokeWidth = max(1.0, float(width))
        self.update()

    def strokeWidth(self) -> float:
        return self._strokeWidth

    def paintGL(self) -> None:
        if self.renderingBackdrop:
            return
        painter = self.beginPaint()
        renderBackdrop(painter, self)
        stroke = self._strokeWidth
        rect = QRectF(self.rect()).adjusted(
            stroke / 2, stroke / 2, -stroke / 2, -stroke / 2
        )
        track = QColor(255, 255, 255, 22) if theme.isDark() else QColor(0, 0, 0, 22)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(track, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        )
        painter.drawEllipse(rect)

        pen = QPen(
            theme.themeColor(), stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap
        )
        painter.setPen(pen)
        painter.drawArc(rect, int(self._phase * 360 * 16), int(-120 * 16))
        painter.end()
