from __future__ import annotations

from PySide6.QtCore import QModelIndex, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QListView,
    QListWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from core import theme


class ListItemDelegate(QStyledItemDelegate):
    def __init__(self, parent: QListView) -> None:
        super().__init__(parent)
        self.hoverRow = -1
        self.pressedRow = -1
        self.selectedRows: set[int] = set()

    def setHoverRow(self, row: int) -> None:
        self.hoverRow = row

    def setPressedRow(self, row: int) -> None:
        self.pressedRow = row

    def setSelectedRows(self, indexes: list[QModelIndex]) -> None:
        self.selectedRows = {index.row() for index in indexes}

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        size = super().sizeHint(option, index)
        return QSize(size.width(), max(size.height(), 24))

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        row = index.row()
        is_dark = theme.isDark()
        selected = row in self.selectedRows or bool(
            option.state & QStyle.StateFlag.State_Selected
        )
        background: QColor | None = None
        if row == self.pressedRow:
            background = QColor(255, 255, 255, 10) if is_dark else QColor(0, 0, 0, 18)
        elif row == self.hoverRow:
            background = QColor(255, 255, 255, 15) if is_dark else QColor(0, 0, 0, 12)
        elif selected:
            background = QColor(255, 255, 255, 21) if is_dark else QColor(0, 0, 0, 20)
        if background is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(background)
            painter.drawRoundedRect(option.rect.adjusted(2, 1, -2, -1), 5, 5)
        painter.restore()

        plain = QStyleOptionViewItem(option)
        plain.state &= ~QStyle.StateFlag.State_Selected
        plain.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, plain, index)


class ListWidget(QListWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.delegate = ListItemDelegate(self)
        self.setItemDelegate(self.delegate)
        self.setMouseTracking(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self._applyTransparentPalette()
        theme.themeChanged.connect(self._onThemeChanged)
        self.entered.connect(self._onEntered)
        self.pressed.connect(self._onPressed)
        self.selectionModel().selectionChanged.connect(self._onSelectionChanged)

    def _applyTransparentPalette(self) -> None:
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Base, QColor(0, 0, 0, 0))
        palette.setColor(QPalette.ColorRole.Window, QColor(0, 0, 0, 0))
        self.setPalette(palette)
        self.viewport().setAutoFillBackground(False)
        self.setAutoFillBackground(False)

    def _onThemeChanged(self, _theme: object = None) -> None:
        self.viewport().update()

    def _onEntered(self, index: QModelIndex) -> None:
        self.delegate.setHoverRow(index.row())
        self.viewport().update()

    def _onPressed(self, index: QModelIndex) -> None:
        if self.selectionMode() == QAbstractItemView.SelectionMode.NoSelection:
            return
        self.delegate.setPressedRow(index.row())
        self.viewport().update()

    def _onSelectionChanged(self, *_args: object) -> None:
        self.delegate.setSelectedRows(
            self.selectionModel().selectedIndexes() if self.selectionModel() else []
        )
        self.viewport().update()

    def leaveEvent(self, event: object) -> None:
        self.delegate.setHoverRow(-1)
        self.viewport().update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mouseReleaseEvent(self, event: object) -> None:
        self.delegate.setPressedRow(-1)
        self.viewport().update()
        super().mouseReleaseEvent(event)  # type: ignore[arg-type]

    def setCurrentItem(self, item: QListWidget | None, command: object = None) -> None:
        self.setCurrentRow(self.row(item), command)  # type: ignore[arg-type]

    def setCurrentRow(self, row: int, command: object = None) -> None:
        if command is None:
            super().setCurrentRow(row)
        else:
            super().setCurrentRow(row)  # type: ignore[arg-type]
        self.viewport().update()
