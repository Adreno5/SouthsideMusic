from __future__ import annotations

from typing import override

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import (
    QFontMetricsF,
    QHideEvent,
    QPainter,
    QPaintEvent,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from core import theme
from core.app_context import AppContext
from core.smooth import EaseOutTimer
from services.events import Events, event_bus


class NumberViewer(QWidget):
    def __init__(
        self,
        ctx: AppContext,
        point_size: int = 14,
        animation_time: float = 0.3,
        power_number: int = 3,
    ) -> None:
        super().__init__()
        self._point_size = point_size
        self.ctx = ctx

        self.animation_time = animation_time
        self.power_number = power_number

        self.cur_text: str = ''
        self.numbers = '1234567890'
        self.y_map: dict[int, EaseOutTimer] = {}
        self.width_map: dict[str, float] = {}

        self.width_timer = EaseOutTimer(0.3, 2)

        self._updateFont()
        ctx.app.fontChanged.connect(self._updateFont)
        event_bus.subscribe(Events.REPAINT, self.updateDatas)

    def _updateFont(self) -> None:
        self.ft = theme.uiFont(self._point_size)
        self.metri = QFontMetricsF(self.ft)
        self.full_height = self.metri.height()
        self.width_map.clear()
        self._text_dirty = True
        self.updateGeometry()
        self.update()

    def updateDatas(self, _: float) -> None:
        if not self.isVisible():
            return

        if self._text_dirty:
            for i, char in enumerate(self.cur_text):
                if not self.width_map.get(char):
                    self.width_map[char] = self.metri.horizontalAdvance(char)
                if char not in self.numbers:
                    continue
                digit = int(char)
                if not self.y_map.get(i):
                    self.y_map[i] = EaseOutTimer(self.animation_time, self.power_number)
                self.y_map[i].target_value = self.full_height * digit
            self.width_timer.target_value = self.metri.horizontalAdvance(self.cur_text)
            self._text_dirty = False

        if self.width_timer.is_animating:
            self.updateGeometry()

        if not self.width_timer.is_animating and not any(
            self.y_map[i].is_animating
            for i in range(len(self.cur_text))
            if i in self.y_map
        ):
            return

        self.update()

    @override
    def showEvent(self, event: QShowEvent) -> None:
        self.updateGeometry()
        return super().showEvent(event)

    @override
    def hideEvent(self, event: QHideEvent) -> None:
        self.updateGeometry()
        return super().hideEvent(event)

    def setText(self, text: str) -> None:
        self.cur_text = text
        self._text_dirty = True

    @override
    def sizeHint(self) -> QSize:
        return QSize(int(self.width_timer.current_value), int(self.full_height))

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setPen(Qt.GlobalColor.white if theme.isDark() else Qt.GlobalColor.black)
        painter.setRenderHints(
            QPainter.RenderHint.TextAntialiasing | QPainter.RenderHint.Antialiasing
        )
        painter.setFont(self.ft)

        text_top = max(0.0, (self.height() - self.full_height) / 2)
        baseline = text_top + self.metri.ascent()
        x = 0.0
        for pos, char in enumerate(self.cur_text):
            if char not in self.width_map:
                self.width_map[char] = self.metri.horizontalAdvance(char)
            width = self.width_map[char]
            painter.setClipRect(
                int(x),
                int(text_top),
                int(width),
                int(self.full_height + 1),
            )
            if char not in self.numbers:
                painter.drawText(int(x), int(baseline), char)
                x += width
                continue
            if pos not in self.y_map:
                self.y_map[pos] = EaseOutTimer(0.3, 3)
            for digit in range(10):
                painter.drawText(
                    int(x),
                    int(
                        baseline
                        + self.y_map[pos].current_value
                        + -digit * self.full_height
                    ),
                    str(digit),
                )
            x += width

        painter.end()


class SettableNumberViewer(NumberViewer):
    valueChanged = Signal(float)

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx, 22)

    def setRange(self, min: float, max: float) -> None:
        self.min = min
        self.max = max

    def setValue(self, value: float) -> None:
        self.value = self.clamp(value)
        self.setText(self._format_value(self.value))

    def setSingleStep(self, step: float) -> None:
        self.step = step

    def clamp(self, value: float) -> float:
        return max(self.min, min(self.max, round(value / self.step) * self.step))

    def _decimal_places(self) -> int:
        step_str = str(self.step)
        if '.' in step_str:
            return len(step_str.split('.')[1])
        return 0

    def _format_value(self, value: float) -> str:
        return f'{value:.{self._decimal_places()}f}'

    @override
    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = self.step if event.angleDelta().y() > 0 else -self.step
        self.setValue(self.value + delta)
        self.valueChanged.emit(self.value)
        event.accept()
