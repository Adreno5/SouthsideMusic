from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from core import theme


@dataclass
class _ComboItem:
    text: str
    icon: object = None
    userData: object = None


class _ComboPopup(QWidget):
    def __init__(self, combo: 'ComboBox') -> None:
        super().__init__(combo, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self._combo = combo
        self._hover_index = combo.currentIndex()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setFixedWidth(max(combo.width(), 120))
        self._item_height = 33

    def _items(self) -> list[_ComboItem]:
        return self._combo._items

    def _applyGeometry(self) -> None:
        count = len(self._items())
        height = count * self._item_height + 12
        self.setFixedHeight(height)
        self.move(self._combo.mapToGlobal(QPoint(0, self._combo.height() + 2)))

    def _indexAt(self, pos: QPointF) -> int:
        y = pos.y() - 6
        if y < 0:
            return -1
        index = int(y // self._item_height)
        if 0 <= index < len(self._items()):
            return index
        return -1

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = self._indexAt(event.position())
        if index != self._hover_index:
            self._hover_index = index
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        index = self._indexAt(event.position())
        if event.button() == Qt.MouseButton.LeftButton and index >= 0:
            self._combo._selectFromPopup(index)
            self.close()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: object) -> None:
        self.close()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        is_dark = theme.isDark()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(
            QPen(QColor(0, 0, 0, 30) if not is_dark else QColor(255, 255, 255, 24), 1)
        )
        painter.setBrush(QColor(249, 249, 249) if not is_dark else QColor(43, 43, 43))
        painter.drawRoundedRect(rect, 7, 7)

        font = QFont()
        font.setPixelSize(14)
        painter.setFont(font)
        current = self._combo.currentIndex()
        for index, item in enumerate(self._items()):
            row = QRectF(
                6,
                6 + index * self._item_height,
                self.width() - 12,
                self._item_height - 2,
            )
            if index == self._hover_index:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(
                    QColor(255, 255, 255, 18) if is_dark else QColor(0, 0, 0, 14)
                )
                painter.drawRoundedRect(row, 4, 4)
            if index == current:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(theme.themeColor())
                painter.drawRoundedRect(
                    QRectF(row.left() + 3, row.center().y() - 7, 3, 14), 1.5, 1.5
                )
            painter.setPen(QColor(255, 255, 255) if is_dark else QColor(0, 0, 0))
            text_rect = row.adjusted(12, 0, -8, 0)
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                item.text,
            )
        painter.end()


class ComboBox(QWidget):
    currentIndexChanged = Signal(int)
    currentTextChanged = Signal(str)
    activated = Signal(int)
    textActivated = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[_ComboItem] = []
        self._currentIndex = -1
        self._placeholder = ''
        self._hover = False
        self._pressed = False
        font = QFont()
        font.setPixelSize(14)
        self.setFont(font)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        theme.themeChanged.connect(self._onThemeChanged)

    def _onThemeChanged(self, _theme: object = None) -> None:
        self.update()

    def sizeHint(self) -> QSize:
        metrics = self.fontMetrics()
        width = 60
        for item in self._items:
            width = max(width, metrics.horizontalAdvance(item.text) + 56)
        return QSize(int(width), 32)

    def minimumSizeHint(self) -> QSize:
        return QSize(60, 32)

    def addItem(self, text: str, icon: object = None, userData: object = None) -> None:
        self._items.append(_ComboItem(text, icon, userData))
        if len(self._items) == 1:
            self.setCurrentIndex(0)
        else:
            self.updateGeometry()
            self.update()

    def addItems(self, texts: list[str] | tuple[str, ...]) -> None:
        for text in texts:
            self.addItem(text)

    def removeItem(self, index: int) -> None:
        if not 0 <= index < len(self._items):
            return
        self._items.pop(index)
        if index < self._currentIndex:
            self.setCurrentIndex(self._currentIndex - 1)
        elif index == self._currentIndex:
            if index > 0:
                self.setCurrentIndex(self._currentIndex - 1)
            else:
                self._currentIndex = -1
                self.currentTextChanged.emit('')
                self.currentIndexChanged.emit(-1)
        if not self._items:
            self.clear()
        self.update()

    def currentIndex(self) -> int:
        return self._currentIndex

    def setCurrentIndex(self, index: int) -> None:
        if index == self._currentIndex:
            return
        if index < 0 or index >= len(self._items):
            self._currentIndex = -1
            self.update()
            return
        old_text = self.currentText()
        self._currentIndex = index
        new_text = self.currentText()
        self.update()
        if old_text != new_text:
            self.currentTextChanged.emit(new_text)
        self.currentIndexChanged.emit(index)

    def currentText(self) -> str:
        if 0 <= self._currentIndex < len(self._items):
            return self._items[self._currentIndex].text
        return ''

    def currentData(self) -> object:
        if 0 <= self._currentIndex < len(self._items):
            return self._items[self._currentIndex].userData
        return None

    def itemText(self, index: int) -> str:
        if 0 <= index < len(self._items):
            return self._items[index].text
        return ''

    def itemData(self, index: int) -> object:
        if 0 <= index < len(self._items):
            return self._items[index].userData
        return None

    def count(self) -> int:
        return len(self._items)

    def clear(self) -> None:
        self._items.clear()
        self._currentIndex = -1
        self.updateGeometry()
        self.update()

    def findData(self, data: object) -> int:
        for index, item in enumerate(self._items):
            if item.userData == data:
                return index
        return -1

    def findText(self, text: str) -> int:
        for index, item in enumerate(self._items):
            if item.text == text:
                return index
        return -1

    def setCurrentText(self, text: str) -> None:
        index = self.findText(text)
        if index >= 0:
            self.setCurrentIndex(index)

    def setPlaceholderText(self, text: str) -> None:
        self._placeholder = text
        self.update()

    def placeholderText(self) -> str:
        return self._placeholder

    def setMaxVisibleItems(self, count: int) -> None:
        pass

    def _selectFromPopup(self, index: int) -> None:
        if 0 <= index < len(self._items):
            self.setCurrentIndex(index)
            self.activated.emit(index)
            self.textActivated.emit(self.itemText(index))

    def _showPopup(self) -> None:
        popup = _ComboPopup(self)
        popup._applyGeometry()
        popup.show()

    def enterEvent(self, event: object) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._hover = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        was_pressed = self._pressed
        self._pressed = False
        self.update()
        if (
            was_pressed
            and self.isEnabled()
            and self.rect().contains(event.position().toPoint())
        ):
            self._showPopup()
        event.accept()

    def setEnabled(self, enable: bool) -> None:
        super().setEnabled(enable)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        if not self.isEnabled():
            painter.setOpacity(0.4)
        is_dark = theme.isDark()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)

        if is_dark:
            if self._pressed:
                background = QColor(255, 255, 255, 10)
            elif self._hover:
                background = QColor(255, 255, 255, 30)
            else:
                background = QColor(255, 255, 255, 15)
        else:
            if self._pressed:
                background = QColor(236, 236, 236, 255)
            elif self._hover:
                background = QColor(247, 247, 247, 255)
            else:
                background = QColor(251, 251, 251, 240)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawRoundedRect(rect, 5, 5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(QColor(255, 255, 255, 18) if is_dark else QColor(0, 0, 0, 18), 1)
        )
        painter.drawRoundedRect(rect, 5, 5)

        text = self.currentText() or self._placeholder
        text_color = (
            QColor(255, 255, 255)
            if (is_dark and self.currentText())
            else QColor(255, 255, 255, 130)
            if is_dark
            else QColor(0, 0, 0)
            if self.currentText()
            else QColor(0, 0, 0, 130)
        )
        painter.setPen(text_color)
        painter.setFont(self.font())
        metrics = painter.fontMetrics()
        text_rect = QRectF(12, 0, self.width() - 44, self.height())
        elided = metrics.elidedText(
            text, Qt.TextElideMode.ElideRight, int(text_rect.width())
        )
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided,
        )

        arrow_color = QColor(255, 255, 255) if is_dark else QColor(0, 0, 0)
        pen = QPen(arrow_color, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        cx = self.width() - 20.0
        cy = self.height() / 2.0
        path = QPainterPath()
        path.moveTo(cx - 4.5, cy - 2.2)
        path.lineTo(cx, cy + 2.4)
        path.lineTo(cx + 4.5, cy - 2.2)
        painter.drawPath(path)
        painter.end()
