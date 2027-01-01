from __future__ import annotations

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter, QPaintEvent
from PySide6.QtWidgets import QWidget

from views.widgets.ui.base import paintIcon


class IconWidget(QWidget):
    def __init__(self, icon: object = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon = icon

    def setIcon(self, icon: object) -> None:
        self._icon = icon
        self.update()

    def icon(self) -> object:
        return self._icon

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._icon is None:
            return
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        paintIcon(painter, self._icon, QRectF(self.rect()))
        painter.end()
