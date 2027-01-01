from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, Property, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QResizeEvent
from PySide6.QtWidgets import QAbstractScrollArea, QWidget

from core import theme


class _HandleBox(QWidget):
    pass


class ScrollBar(QWidget):
    valueChanged = Signal(int)
    rangeChanged = Signal(int, int)
    sliderPressed = Signal()
    sliderReleased = Signal()
    sliderMoved = Signal()

    def __init__(
        self, orient: Qt.Orientation, parent: QAbstractScrollArea | None = None
    ) -> None:
        super().__init__(parent)
        self._orientation = orient
        self._singleStep = 1
        self._pageStep = 50
        self._padding = 14
        self._minimum = 0
        self._maximum = 0
        self._value = 0
        self._isPressed = False
        self._isEnter = False
        self._isForceHidden = False
        self._pressedPos = QPoint()
        self.handle = _HandleBox(self)
        self.handle.setFixedSize(6, 30)
        self.setVisible(False)

        if parent is not None:
            if orient == Qt.Orientation.Vertical:
                self.partnerBar = parent.verticalScrollBar()
                QAbstractScrollArea.setVerticalScrollBarPolicy(
                    parent, Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                )
            else:
                self.partnerBar = parent.horizontalScrollBar()
                QAbstractScrollArea.setHorizontalScrollBarPolicy(
                    parent, Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                )
            self.partnerBar.rangeChanged.connect(self.setRange)
            self.partnerBar.valueChanged.connect(self._onValueChanged)
            self.valueChanged.connect(self.partnerBar.setValue)
            parent.installEventFilter(self)
            self.setRange(self.partnerBar.minimum(), self.partnerBar.maximum())
            self._adjustPos(parent.size())

    def _onValueChanged(self, value: int) -> None:
        self.val = value

    def value(self) -> int:
        return self._value

    def val(self) -> int:
        return self._value

    def setVal(self, value: int) -> None:
        if value == self._value:
            return
        value = max(self._minimum, min(int(value), self._maximum))
        self._value = value
        self._adjustHandlePos()
        self.update()
        self.valueChanged.emit(value)

    val = Property(int, val, setVal, notify=valueChanged)

    def minimum(self) -> int:
        return self._minimum

    def maximum(self) -> int:
        return self._maximum

    def orientation(self) -> Qt.Orientation:
        return self._orientation

    def pageStep(self) -> int:
        return self._pageStep

    def singleStep(self) -> int:
        return self._singleStep

    def isSliderDown(self) -> bool:
        return self._isPressed

    def setValue(self, value: int) -> None:
        self.setVal(value)

    def setMinimum(self, minimum: int) -> None:
        if minimum == self._minimum:
            return
        self._minimum = minimum
        self.rangeChanged.emit(self._minimum, self._maximum)

    def setMaximum(self, maximum: int) -> None:
        if maximum == self._maximum:
            return
        self._maximum = maximum
        self._adjustHandleSize()
        self._adjustHandlePos()
        self.rangeChanged.emit(self._minimum, self._maximum)

    def setRange(self, minimum: int, maximum: int) -> None:
        if minimum > maximum or (
            minimum == self._minimum and maximum == self._maximum
        ):
            return
        self._minimum = minimum
        self._maximum = maximum
        if self._value > maximum:
            self._value = maximum
        self._adjustHandleSize()
        self._adjustHandlePos()
        self.setVisible(maximum > 0 and not self._isForceHidden)
        self.rangeChanged.emit(minimum, maximum)

    def setPageStep(self, step: int) -> None:
        if step >= 1:
            self._pageStep = step
            self._adjustHandleSize()
            self._adjustHandlePos()

    def setSingleStep(self, step: int) -> None:
        if step >= 1:
            self._singleStep = step

    def setSliderDown(self, isDown: bool) -> None:
        self._isPressed = isDown
        if isDown:
            self.sliderPressed.emit()
        else:
            self.sliderReleased.emit()

    def setForceHidden(self, isHidden: bool) -> None:
        self._isForceHidden = isHidden
        self.setVisible(self.maximum() > 0 and not isHidden)

    def _adjustPos(self, size) -> None:
        if self.orientation() == Qt.Orientation.Vertical:
            self.resize(12, max(size.height() - 2, 1))
            self.move(size.width() - 13, 1)
        else:
            self.resize(max(size.width() - 2, 1), 12)
            self.move(1, size.height() - 13)
        self._adjustHandleSize()
        self._adjustHandlePos()

    def _adjustHandleSize(self) -> None:
        p = self.parentWidget()
        if p is None:
            return
        if self.orientation() == Qt.Orientation.Vertical:
            total = self.maximum() - self._minimum + p.height()
            length = int(self._grooveLength() * p.height() / max(total, 1))
            self.handle.setFixedHeight(max(30, length))
            self.handle.setFixedWidth(6)
        else:
            total = self.maximum() - self._minimum + p.width()
            length = int(self._grooveLength() * p.width() / max(total, 1))
            self.handle.setFixedWidth(max(30, length))
            self.handle.setFixedHeight(6)

    def _adjustHandlePos(self) -> None:
        total = max(self.maximum() - self._minimum, 1)
        delta = int(self.value() / total * self._slideLength())
        if self.orientation() == Qt.Orientation.Vertical:
            x = self.width() - self.handle.width() - 3
            self.handle.move(x, self._padding + delta)
        else:
            y = self.height() - self.handle.height() - 3
            self.handle.move(self._padding + delta, y)
        self.update()

    def _grooveLength(self) -> float:
        if self.orientation() == Qt.Orientation.Vertical:
            return max(self.height() - 2 * self._padding, 1.0)
        return max(self.width() - 2 * self._padding, 1.0)

    def _slideLength(self) -> float:
        if self.orientation() == Qt.Orientation.Vertical:
            return self._grooveLength() - self.handle.height()
        return self._grooveLength() - self.handle.width()

    def _isSlideResion(self, pos: QPoint) -> bool:
        if self.orientation() == Qt.Orientation.Vertical:
            return self._padding <= pos.y() <= self.height() - self._padding
        return self._padding <= pos.x() <= self.width() - self._padding

    def eventFilter(self, obj, e: QEvent) -> bool:
        if obj is not self.parentWidget():
            return super().eventFilter(obj, e)
        if e.type() == QEvent.Type.Resize:
            self._adjustPos(e.size())  # type: ignore[attr-defined]
        return super().eventFilter(obj, e)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._adjustHandleSize()
        self._adjustHandlePos()

    def enterEvent(self, event: object) -> None:
        self._isEnter = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._isEnter = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mousePressEvent(self, e: QMouseEvent) -> None:
        super().mousePressEvent(e)
        self._isPressed = True
        self._pressedPos = e.pos()
        if self.childAt(e.pos()) is self.handle or not self._isSlideResion(e.pos()):
            self.update()
            return
        if self.orientation() == Qt.Orientation.Vertical:
            if e.pos().y() > self.handle.geometry().bottom():
                value = e.pos().y() - self.handle.height() - self._padding
            else:
                value = e.pos().y() - self._padding
        else:
            if e.pos().x() > self.handle.geometry().right():
                value = e.pos().x() - self.handle.width() - self._padding
            else:
                value = e.pos().x() - self._padding
        self.setValue(int(value / max(self._slideLength(), 1) * self.maximum()))
        self.sliderPressed.emit()
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        super().mouseReleaseEvent(e)
        self._isPressed = False
        self.sliderReleased.emit()
        self.update()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        if self.orientation() == Qt.Orientation.Vertical:
            dv = e.pos().y() - self._pressedPos.y()
        else:
            dv = e.pos().x() - self._pressedPos.x()
        dv = int(dv / max(self._slideLength(), 1) * (self.maximum() - self.minimum()))
        ScrollBar.setValue(self, self.value() + dv)
        self._pressedPos = e.pos()
        self.sliderMoved.emit()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        is_dark = theme.isDark()
        alpha = 139 if is_dark else 114
        if self._isPressed:
            alpha = min(alpha + 40, 255)
        elif self._isEnter:
            alpha = min(alpha + 20, 255)
        color = QColor(255, 255, 255, alpha) if is_dark else QColor(0, 0, 0, alpha)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        rect = self.handle.geometry()
        radius = min(rect.width(), rect.height()) / 2
        painter.drawRoundedRect(rect, radius, radius)
        painter.end()
