from __future__ import annotations

import shiboken6
from enum import Enum

from PySide6.QtCore import QPropertyAnimation, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QApplication, QGraphicsOpacityEffect, QWidget

from core import theme


class InfoBarPosition(Enum):
    TOP = 'top'
    BOTTOM = 'bottom'
    TOP_LEFT = 'top_left'
    TOP_RIGHT = 'top_right'
    BOTTOM_LEFT = 'bottom_left'
    BOTTOM_RIGHT = 'bottom_right'
    NONE = 'none'


_active_bars: list['InfoBar'] = []


def _reflowBars() -> None:
    global _active_bars
    alive: list[InfoBar] = []
    for bar in _active_bars:
        try:
            if shiboken6.isValid(bar):
                alive.append(bar)
        except RuntimeError:
            continue
    _active_bars = alive
    counters: dict[tuple[int, InfoBarPosition], int] = {}
    for bar in alive:
        parent = bar.parentWidget()
        if parent is None or not shiboken6.isValid(parent):
            continue
        key = (id(parent), bar.position())
        index = counters.get(key, 0)
        counters[key] = index + 1
        bar.moveToSlot(index)


class InfoBar(QWidget):
    closedSignal = Signal()

    def __init__(
        self,
        kind: str,
        title: str,
        content: str,
        duration: int = 1000,
        parent: QWidget | None = None,
        position: InfoBarPosition = InfoBarPosition.TOP_RIGHT,
        isClosable: bool = True,
    ) -> None:
        super().__init__(parent)
        self._kind = kind
        self._title = title or ''
        self._content = content or ''
        self._duration = max(0, duration)
        self._position = position
        self._isClosable = isClosable
        self._closing = False
        self._closeRect = QRectF()
        self._measure()
        self.setFixedSize(self._width, self._height)
        self.setCursor(Qt.CursorShape.ArrowCursor)

        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._fade = QPropertyAnimation(self._effect, b'opacity', self)
        self._fade.setDuration(160)
        self._fade.finished.connect(self._onFadeFinished)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._startClose)

        _active_bars.append(self)
        _reflowBars()
        self.show()
        self.raise_()
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()
        if self._duration > 0:
            self._timer.start(self._duration)

    def kind(self) -> str:
        return self._kind

    def position(self) -> InfoBarPosition:
        return self._position

    @staticmethod
    def _titleFont() -> QFont:
        font = QFont()
        font.setPixelSize(14)
        font.setWeight(QFont.Weight.DemiBold)
        return font

    @staticmethod
    def _contentFont() -> QFont:
        font = QFont()
        font.setPixelSize(13)
        return font

    def _measure(self) -> None:
        parent = self.parentWidget()
        max_width = 460
        if parent is not None:
            max_width = min(max_width, max(200, parent.width() - 60))
        title_metrics = QFontMetrics(self._titleFont())
        content_metrics = QFontMetrics(self._contentFont())
        text_width = max(
            title_metrics.horizontalAdvance(self._title),
            content_metrics.horizontalAdvance(self._content),
        )
        closing_width = 30 if self._isClosable else 0
        width = min(max_width, max(240, text_width + 16 + 18 + 10 + closing_width + 16))
        self._width = int(width)
        text_avail = self._width - 16 - 18 - 10 - closing_width - 16
        title_height = 0
        if self._title:
            title_height = title_metrics.boundingRect(
                QRectF(0, 0, text_avail, 1000).toRect(),
                Qt.TextFlag.TextWordWrap,
                self._title,
            ).height()
        content_height = 0
        if self._content:
            content_height = content_metrics.boundingRect(
                QRectF(0, 0, text_avail, 1000).toRect(),
                Qt.TextFlag.TextWordWrap,
                self._content,
            ).height()
        spacing = 4 if title_height and content_height else 0
        self._height = int(title_height + spacing + content_height + 24)

    def moveToSlot(self, index: int) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        width, height = parent.width(), parent.height()
        margin = 24
        top_base = 60
        bottom_base = height - 60 - self._height
        position = self._position
        if position in (
            InfoBarPosition.TOP,
            InfoBarPosition.TOP_RIGHT,
            InfoBarPosition.TOP_LEFT,
        ):
            y = top_base + index * (self._height + 8)
        elif position in (
            InfoBarPosition.BOTTOM,
            InfoBarPosition.BOTTOM_RIGHT,
            InfoBarPosition.BOTTOM_LEFT,
        ):
            y = bottom_base - index * (self._height + 8)
        else:
            y = index * (self._height + 8)
        if position in (InfoBarPosition.TOP_RIGHT, InfoBarPosition.BOTTOM_RIGHT):
            x = width - self._width - margin
        elif position in (InfoBarPosition.TOP_LEFT, InfoBarPosition.BOTTOM_LEFT):
            x = margin
        else:
            x = (width - self._width) // 2
        self.move(int(max(0, x)), int(max(0, y)))

    def _startClose(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._timer.stop()
        self._fade.stop()
        self._fade.setStartValue(self._effect.opacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _onFadeFinished(self) -> None:
        if not self._closing:
            return
        self.closedSignal.emit()
        self.hide()
        if self in _active_bars:
            _active_bars.remove(self)
        _reflowBars()
        self.deleteLater()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if (
            self._isClosable
            and event.button() == Qt.MouseButton.LeftButton
            and self._closeRect.contains(event.position())
        ):
            self._startClose()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        is_dark = theme.isDark()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setBrush(QColor(43, 43, 43) if is_dark else QColor(249, 249, 249))
        painter.setPen(
            QPen(QColor(255, 255, 255, 26) if is_dark else QColor(0, 0, 0, 30), 1)
        )
        painter.drawRoundedRect(rect, 8, 8)

        icon_center = (16 + 9, self._height / 2)
        icon_color = theme.themeColor()
        if self._kind == 'success':
            icon_color = QColor(15, 123, 15)
        elif self._kind == 'warning':
            icon_color = QColor(157, 93, 0)
        elif self._kind == 'error':
            icon_color = QColor(196, 43, 28)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(icon_color)
        painter.drawEllipse(QRectF(icon_center[0] - 8, icon_center[1] - 8, 16, 16))

        glyph_pen = QPen(QColor(255, 255, 255), 1.8)
        glyph_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        glyph_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(glyph_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        cx, cy = icon_center
        if self._kind == 'success':
            path = QPainterPath()
            path.moveTo(cx - 4, cy)
            path.lineTo(cx - 1, cy + 3)
            path.lineTo(cx + 4, cy - 3)
            painter.drawPath(path)
        elif self._kind == 'info':
            painter.drawLine(int(cx), int(cy - 1), int(cx), int(cy + 4))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255))
            painter.drawEllipse(QRectF(cx - 1.2, cy - 4.6, 2.4, 2.4))
        else:
            painter.drawLine(int(cx), int(cy - 4), int(cx), int(cy + 1))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255))
            painter.drawEllipse(QRectF(cx - 1.2, cy + 2.2, 2.4, 2.4))

        text_x = 16 + 18 + 10
        closing_width = 30 if self._isClosable else 0
        text_width = self._width - text_x - closing_width - 16
        y = 12.0
        text_color = QColor(255, 255, 255) if is_dark else QColor(0, 0, 0)
        if self._title:
            painter.setFont(self._titleFont())
            metrics = QFontMetrics(self._titleFont())
            height = metrics.boundingRect(
                QRectF(0, 0, text_width, 1000).toRect(),
                Qt.TextFlag.TextWordWrap,
                self._title,
            ).height()
            painter.setPen(text_color)
            painter.drawText(
                QRectF(text_x, y, text_width, height),
                Qt.AlignmentFlag.AlignLeft
                | Qt.AlignmentFlag.AlignTop
                | Qt.TextFlag.TextWordWrap,
                self._title,
            )
            y += height
            if self._content:
                y += 4
        if self._content:
            painter.setFont(self._contentFont())
            painter.setPen(
                QColor(255, 255, 255, 200) if is_dark else QColor(0, 0, 0, 200)
            )
            painter.drawText(
                QRectF(text_x, y, text_width, self._height - y - 10),
                Qt.AlignmentFlag.AlignLeft
                | Qt.AlignmentFlag.AlignTop
                | Qt.TextFlag.TextWordWrap,
                self._content,
            )

        if self._isClosable:
            close_x = self._width - 16 - 12
            close_y = 16.0
            self._closeRect = QRectF(close_x - 4, close_y - 4, 24, 24)
            close_pen = QPen(
                QColor(255, 255, 255, 170) if is_dark else QColor(0, 0, 0, 170), 1.5
            )
            close_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(close_pen)
            painter.drawLine(
                int(close_x - 4), int(close_y - 4), int(close_x + 4), int(close_y + 4)
            )
            painter.drawLine(
                int(close_x - 4), int(close_y + 4), int(close_x + 4), int(close_y - 4)
            )
        painter.end()

    @classmethod
    def new(
        cls,
        kind: str,
        title: str,
        content: str,
        duration: int = 1000,
        position: InfoBarPosition = InfoBarPosition.TOP_RIGHT,
        parent: QWidget | None = None,
        isClosable: bool = True,
    ) -> 'InfoBar | None':
        target = parent if parent is not None else QApplication.activeWindow()
        if target is None:
            return None
        bar = cls(
            kind,
            title,
            content,
            duration=duration,
            parent=target,
            position=position,
            isClosable=isClosable,
        )
        return bar

    @classmethod
    def info(
        cls,
        title: str,
        content: str,
        duration: int = 1000,
        position: InfoBarPosition = InfoBarPosition.TOP_RIGHT,
        parent: QWidget | None = None,
        isClosable: bool = True,
    ) -> 'InfoBar | None':
        return cls.new('info', title, content, duration, position, parent, isClosable)

    @classmethod
    def success(
        cls,
        title: str,
        content: str,
        duration: int = 1000,
        position: InfoBarPosition = InfoBarPosition.TOP_RIGHT,
        parent: QWidget | None = None,
        isClosable: bool = True,
    ) -> 'InfoBar | None':
        return cls.new(
            'success', title, content, duration, position, parent, isClosable
        )

    @classmethod
    def warning(
        cls,
        title: str,
        content: str,
        duration: int = 1000,
        position: InfoBarPosition = InfoBarPosition.TOP_RIGHT,
        parent: QWidget | None = None,
        isClosable: bool = True,
    ) -> 'InfoBar | None':
        return cls.new(
            'warning', title, content, duration, position, parent, isClosable
        )

    @classmethod
    def error(
        cls,
        title: str,
        content: str,
        duration: int = 1000,
        position: InfoBarPosition = InfoBarPosition.TOP_RIGHT,
        parent: QWidget | None = None,
        isClosable: bool = True,
    ) -> 'InfoBar | None':
        return cls.new('error', title, content, duration, position, parent, isClosable)
