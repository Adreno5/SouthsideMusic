from __future__ import annotations

from enum import Enum

from PySide6.QtCore import (
    QEventLoop,
    QObject,
    QPoint,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
)
from PySide6.QtWidgets import QWidget

from core import theme
from core.icons import SouthsideIconBase
from views.widgets.ui.base import paintIcon


class MenuAnimationType(Enum):
    NONE = 0
    DROP_DOWN = 1
    PULL_UP = 2
    FADE_IN_DROP_DOWN = 3
    FADE_IN_PULL_UP = 4


class Action(QAction):
    def __init__(self, *args: object) -> None:
        text = ''
        icon: object = None
        parent: QObject | None = None
        for item in args:
            if isinstance(item, str):
                text = item
            elif isinstance(item, (SouthsideIconBase, QIcon)):
                icon = item
            elif isinstance(item, QObject):
                parent = item
        super().__init__(parent)
        self.setText(text)
        if icon is not None:
            self.setIcon(icon)

    def setIcon(self, icon: QIcon | SouthsideIconBase | str) -> None:  # type: ignore[override]
        if isinstance(icon, SouthsideIconBase):
            super().setIcon(icon.qicon())
        elif isinstance(icon, QIcon):
            super().setIcon(icon)
        elif isinstance(icon, str):
            super().setIcon(QIcon(icon))
        else:
            super().setIcon(QIcon())


class RoundMenu(QWidget):
    closedSignal = Signal()

    def __init__(self, title: str = '', parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self._title = title
        self._items: list[QAction | None] = []
        self._hover_index = -1
        self._loop: QEventLoop | None = None
        self._closed = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self._item_height = 32
        self._separator_height = 9
        self._padding = 6

    def title(self) -> str:
        return self._title

    def setTitle(self, title: str) -> None:
        self._title = title
        self.update()

    def addAction(self, action: QAction) -> None:  # type: ignore[override]
        self._items.append(action)
        self._adjustSize()

    def addActions(self, actions: list[QAction]) -> None:
        for action in actions:
            self._items.append(action)
        self._adjustSize()

    def addSeparator(self) -> None:
        self._items.append(None)
        self._adjustSize()

    def _itemRects(self) -> list[tuple[QRectF, QAction | None]]:
        rects: list[tuple[QRectF, QAction | None]] = []
        y = float(self._padding)
        width = float(self.width())
        for action in self._items:
            if action is None:
                rects.append((QRectF(0, y, width, self._separator_height), None))
                y += self._separator_height
            else:
                rects.append((QRectF(0, y, width, self._item_height), action))
                y += self._item_height
        return rects

    def _adjustSize(self) -> None:
        metrics = QFontMetrics(self._menuFont())
        width = 120
        height = self._padding * 2
        for action in self._items:
            if action is None:
                height += self._separator_height
                continue
            height += self._item_height
            text_width = metrics.horizontalAdvance(action.text())
            icon_width = 26 if not action.icon().isNull() else 0
            width = max(width, text_width + icon_width + 42)
        self.resize(int(width), int(height))

    @staticmethod
    def _menuFont():
        from PySide6.QtGui import QFont

        font = QFont()
        font.setPixelSize(14)
        return font

    def _clampPosition(self, pos: QPoint) -> QPoint:
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        if screen is None:
            return pos
        available = screen.availableGeometry()
        x = min(pos.x(), available.right() - self.width())
        y = min(pos.y(), available.bottom() - self.height())
        x = max(x, available.left())
        y = max(y, available.top())
        return QPoint(x, y)

    def exec(
        self,
        pos: QPoint,
        ani: object = None,
        aniType: MenuAnimationType = MenuAnimationType.DROP_DOWN,
    ) -> None:
        self._adjustSize()
        self.move(self._clampPosition(pos))
        loop = QEventLoop(self)
        self._loop = loop
        self._closed = False
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()
        loop.exec()
        self._loop = None

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.close()
        loop = self._loop
        if loop is not None and loop.isRunning():
            loop.quit()
        self.closedSignal.emit()

    def hideEvent(self, event: object) -> None:
        super().hideEvent(event)  # type: ignore[arg-type]
        if not self._closed:
            self._close()

    def focusOutEvent(self, event: object) -> None:
        super().focusOutEvent(event)  # type: ignore[arg-type]
        QTimer.singleShot(0, self._closeIfUnhovered)

    def _closeIfUnhovered(self) -> None:
        if not self.isVisible():
            return
        if not self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            self._close()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._close()
        else:
            super().keyPressEvent(event)

    def _indexAt(self, pos: QPoint) -> int:
        for index, (rect, action) in enumerate(self._itemRects()):
            if action is not None and rect.contains(pos.x(), pos.y()):
                return index
        return -1

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = self._indexAt(event.position().toPoint())
        if index != self._hover_index:
            self._hover_index = index
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            index = self._indexAt(event.position().toPoint())
            if index >= 0:
                action = self._itemRects()[index][1]
                if action is not None and action.isEnabled():
                    action.trigger()
                self._close()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        is_dark = theme.isDark()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(
            QColor(0, 0, 0, 40) if not is_dark else QColor(255, 255, 255, 26)
        )
        painter.setBrush(QColor(249, 249, 249) if not is_dark else QColor(43, 43, 43))
        painter.drawRoundedRect(rect, 7, 7)

        font = self._menuFont()
        painter.setFont(font)
        metrics = painter.fontMetrics()
        text_color = QColor(0, 0, 0) if not is_dark else QColor(255, 255, 255)

        for index, (row_rect, action) in enumerate(self._itemRects()):
            if action is None:
                painter.setPen(
                    QColor(0, 0, 0, 26) if not is_dark else QColor(255, 255, 255, 26)
                )
                y = int(row_rect.center().y())
                painter.drawLine(10, y, self.width() - 10, y)
                continue
            if index == self._hover_index and action.isEnabled():
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(
                    QColor(255, 255, 255, 18) if is_dark else QColor(0, 0, 0, 14)
                )
                painter.drawRoundedRect(row_rect.adjusted(5, 1, -5, -1), 4, 4)
            enabled = action.isEnabled()
            if not enabled:
                painter.setOpacity(0.4)
            x = row_rect.left() + 14
            if not action.icon().isNull():
                icon_rect = QRectF(x, row_rect.center().y() - 8, 16, 16)
                painter.setOpacity(1.0 if enabled else 0.4)
                paintIcon(painter, action.icon(), icon_rect, None)
                x += 24
            painter.setPen(text_color)
            text_rect = QRectF(
                x, row_rect.top(), row_rect.width() - x - 12, row_rect.height()
            )
            elided = metrics.elidedText(
                action.text(), Qt.TextElideMode.ElideRight, int(text_rect.width())
            )
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                elided,
            )
            painter.setOpacity(1.0)
        painter.end()
