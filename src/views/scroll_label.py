from __future__ import annotations

import time
from typing import override

from PySide6.QtCore import QEvent, QPointF, QTimer, Qt
from PySide6.QtGui import (
    QFontMetricsF,
    QHideEvent,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget
from qfluentwidgets import SubtitleLabel, TitleLabel


class _ScrollingTextMixin:
    def _initScrolling(self) -> None:
        QLabel.setWordWrap(self, False)
        self.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._scroll_offset = 0.0
        self._scroll_direction = -1
        self._scroll_overflow = 0.0
        self._scroll_pause_until = 0.0
        self._scroll_last_tick = 0.0
        self._scroll_padding = 2.0
        self._scroll_speed = 45.0
        self._scroll_pause = 1.0
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(16)
        self._scroll_timer.timeout.connect(self._advanceScroll)

    @override
    def setWordWrap(self, on: bool) -> None:
        QLabel.setWordWrap(self, False)

    @override
    def setText(self, text: str) -> None:
        super().setText(text)
        self._updateScrollState(reset=True)

    def _updateScrollState(self, reset: bool = False) -> None:
        available = max(
            0.0, float(self.contentsRect().width()) - self._scroll_padding * 2.0
        )
        content = QFontMetricsF(self.font()).horizontalAdvance(self.text())
        overflow = max(0.0, float(content) - available)
        previous = self._scroll_overflow
        self._scroll_overflow = overflow
        if overflow <= 0.5:
            self._scroll_offset = 0.0
            self._scroll_timer.stop()
        elif reset or abs(overflow - previous) > 0.5:
            now = time.perf_counter()
            self._scroll_offset = 0.0
            self._scroll_direction = -1
            self._scroll_pause_until = now + self._scroll_pause
            self._scroll_last_tick = now
            if self.isVisible():
                self._scroll_timer.start()
        elif self.isVisible():
            self._scroll_last_tick = time.perf_counter()
            self._scroll_timer.start()
        self.update()

    def _advanceScroll(self) -> None:
        if not self.isVisible() or self._scroll_overflow <= 0.5:
            self._scroll_timer.stop()
            return
        now = time.perf_counter()
        if now < self._scroll_pause_until:
            self._scroll_last_tick = now
            return
        elapsed = min(max(now - self._scroll_last_tick, 0.0), 0.1)
        self._scroll_last_tick = now
        offset = (
            self._scroll_offset
            + self._scroll_speed * self._scroll_direction * elapsed
        )
        if offset <= -self._scroll_overflow:
            self._scroll_offset = -self._scroll_overflow
            self._scroll_direction = 1
            self._scroll_pause_until = now + self._scroll_pause
        elif offset >= 0.0:
            self._scroll_offset = 0.0
            self._scroll_direction = -1
            self._scroll_pause_until = now + self._scroll_pause
        else:
            self._scroll_offset = offset
        self.update()

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            painter.setPen(self.palette().color(self.foregroundRole()))
            painter.setFont(self.font())
            rect = self.contentsRect()
            metrics = QFontMetricsF(self.font())
            baseline = (
                rect.center().y() + (metrics.ascent() - metrics.descent()) / 2.0
            )
            x = rect.left() + self._scroll_padding + self._scroll_offset
            painter.setClipRect(rect)
            painter.drawText(QPointF(x, baseline), self.text())
        finally:
            painter.end()

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._updateScrollState()

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._updateScrollState()

    @override
    def hideEvent(self, event: QHideEvent) -> None:
        self._scroll_timer.stop()
        super().hideEvent(event)

    @override
    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if not hasattr(self, '_scroll_padding'):
            return
        if event.type() == QEvent.Type.FontChange:
            self._updateScrollState(reset=True)
        elif event.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.StyleChange,
        ):
            self.update()


class ScrollingLabel(_ScrollingTextMixin, QLabel):
    def __init__(self, text: str = '', parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._initScrolling()
        self.setText(text)


class ScrollingTitleLabel(_ScrollingTextMixin, TitleLabel):
    def __init__(self, text: str = '', parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._initScrolling()
        self.setText(text)


class ScrollingSubtitleLabel(_ScrollingTextMixin, SubtitleLabel):
    def __init__(self, text: str = '', parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._initScrolling()
        self.setText(text)
