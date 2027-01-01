from __future__ import annotations

import logging
from collections.abc import Iterator

from shiboken6 import isValid

from core.app_context import AppContext
from PySide6.QtCore import QSize, Signal
from qfluentwidgets import ComboBox
from core.i18n import tr
from services.events import Events, event_bus
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from views.folder_card import SearchCloudFolderCard
from views.list_widget import SListWidget

from core.downloader import asyncTask
from core.models import SearchCloudFolderInfo, SearchSongInfo
from core.backend import getBackend
from core.qt_utils import clearListWidget

from views.song_card import SearchSongCard


class SearchPage(QWidget):
    fetchedSongs = Signal(list)
    fetchedPlaylists = Signal(list)

    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self._logger = logging.getLogger(__name__)
        self.ctx = ctx
        lw = ctx.launch_window
        if lw:
            lw.subtitle('Initializing search page...')
        self.setObjectName('search_page')
        self.img_card_map: dict[str, SearchSongCard] = {}

        self.searching = False
        self.can_load_more = True
        self.curr_offset = 0
        self.last_search = ''
        self._search_seq = 0
        global_layout = QVBoxLayout()

        if self.ctx.config.search_type not in ('Songs', 'Playlists'):
            self.ctx.config.search_type = 'Songs'
        self.search_type = ComboBox()
        self._refreshSearchTypeBox()
        self.search_type.currentIndexChanged.connect(self.searchTypeChanged)
        global_layout.addWidget(self.search_type)

        if lw:
            lw.subtitle('  creating search input')

        if lw:
            lw.subtitle('  creating results list')
        self.lst = SListWidget()
        self.lst.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.lst.verticalScrollBar().setSingleStep(14)
        self.lst.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.lst.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        global_layout.addWidget(self.lst)
        self.setLayout(global_layout)
        self.fetchedSongs.connect(self.addSongs)
        self.fetchedPlaylists.connect(self.addPlaylists)

        if lw:
            lw.subtitle('  starting scroll monitor')
        event_bus.subscribe(Events.TICK_50MS, self.checkRect)

        self.cards: list[SearchSongCard | SearchCloudFolderCard] = []
        event_bus.subscribe(Events.LANGUAGE_CHANGED, self._refreshSearchTypeBox)

    @property
    def _mwindow(self):
        return self.ctx.main_window

    def checkRect(self) -> None:
        if not self.cards or not self.isVisible():
            return

        start = 0
        end = self.lst.count()
        viewport_rect = self.lst.viewport().rect()
        while start < end:
            middle = (start + end) // 2
            item = self.lst.item(middle)
            if item is None:
                break
            if self.lst.visualItemRect(item).bottom() < viewport_rect.top():
                start = middle + 1
            else:
                end = middle
        for index in range(start, self.lst.count()):
            item = self.lst.item(index)
            if item is None or index >= len(self.cards):
                continue
            item_rect = self.lst.visualItemRect(item)
            if item_rect.top() > viewport_rect.bottom():
                break
            card = self.cards[index]
            if viewport_rect.intersects(item_rect) and not card.load:
                card.loadDetailAndImage()

        bar = self.lst.verticalScrollBar()
        if (
            self.ctx.main_window
            and bar.value() >= bar.maximum() - 5
            and not self.searching
            and self.ctx.main_window.contents_widget.currentWidget() == self
            and self.can_load_more
        ):
            self._logger.info('load more')
            self.search(self.last_search, self.curr_offset)

    def setImage_(self, byte: bytes, ca: SearchSongCard):
        ca.img_label.setPixmap(QPixmap(byte))

    def _refreshSearchTypeBox(self) -> None:
        current = self.ctx.config.search_type
        data = self.search_type.currentData()
        if data in ('Songs', 'Playlists'):
            current = data
        self.search_type.blockSignals(True)
        self.search_type.clear()
        label_keys = {
            'Songs': 'search_page.search_type.songs',
            'Playlists': 'search_page.search_type.playlists',
        }
        for search_type in ('Songs', 'Playlists'):
            self.search_type.addItem(tr(label_keys[search_type]), userData=search_type)
        index = self.search_type.findData(current)
        self.search_type.setCurrentIndex(max(index, 0))
        self.search_type.blockSignals(False)

    def searchTypeChanged(self, *_args: object) -> None:
        search_type = self.search_type.currentData()
        if search_type not in ('Songs', 'Playlists'):
            return
        self.ctx.config.search_type = search_type
        if self.last_search:
            self.search(self.last_search)

    def search(self, keywords: str, offset: int = 0) -> None:
        self._search_seq += 1
        search_seq = self._search_seq
        self.last_search = keywords
        self.searching = True
        search_type = self.ctx.config.search_type

        if offset == 0:
            self.lst.scrollToTop()
            self.curr_offset = 0
            clearListWidget(self.lst)
            self.cards.clear()
            self.img_card_map.clear()

        def _do() -> None:
            result: list[SearchSongInfo] | list[SearchCloudFolderInfo]
            try:
                if search_type == 'Songs':
                    result = getBackend().searchSong(keywords, offset=offset)
                else:
                    result = getBackend().searchPlaylist(keywords, offset=offset)
            except Exception as error:
                self._logger.exception(error)
                result = []
            self.ctx.addScheduledSteps(_show(result))

        def _show(
            results: list[SearchSongInfo] | list[SearchCloudFolderInfo],
        ) -> Iterator[None]:
            for item in results:
                if search_seq != self._search_seq or not isValid(self):
                    return
                if isinstance(item, SearchSongInfo):
                    self._addSongResult(item)
                else:
                    self._addPlaylistResult(item)
                yield
            if search_seq != self._search_seq or not isValid(self):
                return
            self.can_load_more = bool(results)
            self.curr_offset = offset + len(results)
            self.searching = False
            self.checkRect()

        asyncTask(_do, (), self._mwindow)

    def addPlaylists(self, result: list[SearchCloudFolderInfo]) -> None:
        for playlist in result:
            self._addPlaylistResult(playlist)

    def addSongs(self, result: list[SearchSongInfo]) -> None:
        for song in result:
            self._addSongResult(song)

    def _addPlaylistResult(self, playlist: SearchCloudFolderInfo) -> None:
        item = QListWidgetItem()
        item.setSizeHint(QSize(0, 150))
        self.lst.addItem(item)
        content_widget = SearchCloudFolderCard(playlist, self.lst.width(), self.ctx)
        self.lst.setItemWidget(item, content_widget)
        self.cards.append(content_widget)

    def _addSongResult(self, song: SearchSongInfo) -> None:
        item = QListWidgetItem()
        content_widget = SearchSongCard(song, lambda c: self._mwindow.play(c), self.ctx)
        item.setSizeHint(QSize(0, content_widget.sizeHint().height()))
        self.lst.addItem(item)
        self.lst.setItemWidget(item, content_widget)
        self.cards.append(content_widget)
        content_widget.load = False
