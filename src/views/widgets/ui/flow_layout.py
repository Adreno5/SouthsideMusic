from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QLayoutItem, QWidget


class FlowLayout(QLayout):
    def __init__(
        self,
        parent: QWidget | None = None,
        needAni: bool = False,
        isTight: bool = False,
    ) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._hSpacing = 10
        self._vSpacing = 10
        if parent is not None and self.contentsMargins().isNull():
            self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._doLayout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._doLayout(rect, False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(
            margins.left() + margins.right(), margins.top() + margins.bottom()
        )
        return size

    def horizontalSpacing(self) -> int:
        return self._hSpacing

    def verticalSpacing(self) -> int:
        return self._vSpacing

    def setHorizontalSpacing(self, spacing: int) -> None:
        self._hSpacing = spacing

    def setVerticalSpacing(self, spacing: int) -> None:
        self._vSpacing = spacing

    def _doLayout(self, rect: QRect, testOnly: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        x = effective.x()
        y = effective.y()
        lineHeight = 0
        for item in self._items:
            hint = item.sizeHint()
            nextX = x + hint.width() + self._hSpacing
            if nextX - self._hSpacing > effective.right() and lineHeight > 0:
                x = effective.x()
                y += lineHeight + self._vSpacing
                nextX = x + hint.width() + self._hSpacing
                lineHeight = 0
            if not testOnly:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = nextX
            lineHeight = max(lineHeight, hint.height())
        return y + lineHeight - rect.y() + margins.bottom()
