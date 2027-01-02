from __future__ import annotations

import time
from collections.abc import Callable, ValuesView
from typing import override

from PySide6.QtCore import QModelIndex, QSize, QTimer
from PySide6.QtGui import QResizeEvent, QShowEvent
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QStyleOptionViewItem
from qfluentwidgets import ListItemDelegate

from core.models import SongStorable
from core.qt_utils import releaseWidget
from views.list_widget import SListWidget
from views.song_card import _SongCardItem

_ROW_HEIGHT = 62


class _SongListDelegate(ListItemDelegate):
    @override
    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(0, _ROW_HEIGHT)


class SongListWidget(SListWidget):
    def __init__(
        self,
        bind_card: Callable[[SongStorable, _SongCardItem | None], _SongCardItem],
    ) -> None:
        super().__init__()
        self._bind_card = bind_card
        self._songs: list[SongStorable] = []
        self._cards: dict[int, _SongCardItem] = {}
        self._card_timer = QTimer(self)
        self._card_timer.setSingleShot(True)
        self._card_timer.timeout.connect(self._syncCards)
        self.setItemDelegate(_SongListDelegate(self))
        self.setUniformItemSizes(True)
        self.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.verticalScrollBar().valueChanged.connect(self._syncCards)

    def setSongs(self, songs: list[SongStorable]) -> None:
        self._card_timer.stop()
        self._songs = []
        for card in self._cards.values():
            releaseWidget(card)
        self._cards.clear()
        self.clear()
        self.addItems([''] * len(songs))
        self.scrollToTop()
        self._songs = songs
        if self.isVisible() and songs:
            self._card_timer.start(0)

    def cards(self) -> ValuesView[_SongCardItem]:
        return self._cards.values()

    @override
    def itemWidget(self, item: QListWidgetItem) -> _SongCardItem | None:
        return self._cards.get(self.row(item))

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._card_timer.start(0)

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self.isVisible():
            self._card_timer.start(0)

    def _syncCards(self) -> None:
        if not self.isVisible() or not self._songs:
            return
        height = self.viewport().height()
        count = min(len(self._songs), (height + _ROW_HEIGHT - 1) // _ROW_HEIGHT + 1)
        start = min(self.verticalOffset() // _ROW_HEIGHT, len(self._songs) - count)
        rows = range(start, start + count)
        spare = [self._cards.pop(i) for i in tuple(self._cards) if i not in rows]
        deadline = time.perf_counter() + 0.006
        for row in rows:
            card = self._cards.get(row)
            if card is None:
                if not spare and time.perf_counter() >= deadline:
                    self._card_timer.start(0)
                    continue
                card = self._bind_card(self._songs[row], spare.pop() if spare else None)
                self._cards[row] = card
            rect = self.visualItemRect(self.item(row)).adjusted(8, 0, 0, 0)
            card.setGeometry(rect)
            if card.isHidden():
                card.show()
            if not card.load and rect.bottom() >= 0 and rect.top() < height:
                card.loadDetailAndImage()
        for card in spare:
            releaseWidget(card)
