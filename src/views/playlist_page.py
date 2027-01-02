from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from PySide6.QtGui import QColor, QPaintEvent, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import InfoBar, MessageBox, TransparentPushButton

from core import theme
from core.app_context import AppContext
from core.beat_effects import backgroundFlashAmount, flashWhite
from core.color import mixColor
from core.config import cfg
from core.i18n import bindText, tr
from core.icons import bindIcon
from core.models import SongStorable
from services.events import Events, event_bus
from views.song_card import DummyCard, PlaylistSongCard, _SongCardItem
from views.song_list import SongListWidget

if TYPE_CHECKING:
    from core.ws_server import QObjectHandler, WebSocketServer

WHITE = QColor(255, 255, 255, 100)


class PlaylistPage(QWidget):
    def __init__(
        self,
        ctx: AppContext,
    ) -> None:
        super().__init__()
        self._logger = logging.getLogger(__name__)
        self.ctx = ctx
        if ctx.launch_window:
            ctx.launch_window.subtitle(tr('playlist_page.initializing_sidebar'))
            self._launchwindow = ctx.launch_window
        else:
            self._launchwindow = None
        self._ws_server: WebSocketServer = ctx.ws_server  # type: ignore
        self._ws_handler: QObjectHandler = ctx.ws_handler  # type: ignore
        self._app = ctx.app

        self.setObjectName('PlaylistPage')
        self.setFixedWidth(500)

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)

        self.lst_interface = QWidget()
        self.lst_layout = QVBoxLayout()
        self.lst = SongListWidget(self._bindSongCard)
        self.lst_layout.addWidget(self.lst)

        btn_layout = QHBoxLayout()
        self.removeall_btn = TransparentPushButton('')
        bindText(self.removeall_btn, 'playlist_page.remove_all')
        bindIcon(self.removeall_btn, 'clearall')
        self.removeall_btn.clicked.connect(self.removeAllSongs)
        btn_layout.addWidget(self.removeall_btn)
        self.lst_layout.addLayout(btn_layout)
        self.lst_interface.setLayout(self.lst_layout)

        layout.addWidget(self.lst_interface)

        self.setLayout(layout)
        self.hide()

        self.bg_color = QColor(0, 0, 0)
        self._last_beat_flash = 0.0

        event_bus.subscribe(Events.SONG_CHANGED, self._onSongChanged)
        event_bus.subscribe(Events.SONG_CHANGED, self._updateDatas)
        event_bus.subscribe(Events.PLAYLIST_CHANGED, self.refreshPlaylistWidget)
        event_bus.subscribe(Events.POST_THEME_CHANGED, self._updateDatas)
        event_bus.subscribe(Events.BACKGROUND_RATIO_CHANGED, self._updateDatas)
        event_bus.subscribe(Events.REPAINT, self._onBeatEffectTick)

    def _onBeatEffectTick(self, _multiple_factor: float = 1.0) -> None:
        if not self.isVisible():
            return
        flash = backgroundFlashAmount(self.ctx)
        if flash > 0.0 or self._last_beat_flash > 0.0:
            self._last_beat_flash = flash
            self.update()

    @property
    def _dp(self):
        return self.ctx.playing_page

    @property
    def _mwindow(self):
        return self.ctx.main_window

    @property
    def _player(self):
        return self.ctx.player

    @property
    def _pm(self):
        return self.ctx.playing_manager

    def _updateDatas(self, song: SongStorable | None = None):
        if self._mwindow:
            self.bg_color = mixColor(
                QColor(40, 40, 40) if theme.isDark() else QColor(230, 230, 230),
                self._mwindow.song_theme
                if self._mwindow.song_theme
                else QColor(0, 0, 0),
                1 - cfg.background_ratio * 0.5,
            )
        else:
            self.bg_color = (
                QColor(40, 40, 40) if theme.isDark() else QColor(230, 230, 230)
            )

        self.update()

    def _onSongChanged(self, _song_storable: SongStorable) -> None:
        self._syncPlaylistSelection()

    def _syncPlaylistSelection(self) -> None:
        if not self._dp.cur:
            return
        if not hasattr(self._dp.cur, 'storable'):
            return
        storable = self._dp.cur.storable
        for i, song in enumerate(self._pm.playlist):
            if song.id == storable.id:
                self.lst.setCurrentRow(i)
                return

    def removeAllSongs(self) -> None:
        dialog = MessageBox(
            tr('playlist_page.confirm_delete'),
            tr('playlist_page.are_you_sure_you_want_to_remove_all_songs_from_playlist'),
            self._mwindow,
        )
        dialog.cancelButton.setText(tr('playlist_page.cancel'))
        dialog.yesButton.setText(tr('playlist_page.delete'))
        if not dialog.exec():
            return

        self._pm.playlist.clear()
        if isinstance(self._dp.cur, DummyCard) and isinstance(
            self._dp.cur.storable, SongStorable
        ):
            self._pm.playlist.append(self._dp.cur.storable)

        self._pm.current_index = 0 if self._pm.playlist else -1
        event_bus.emit(Events.PLAYLIST_CHANGED)

        InfoBar.success(
            tr('playlist_page.removed'),
            tr('playlist_page.removed_all_songs'),
            duration=1500,
            parent=self._mwindow,
        )

    def _bindSongCard(
        self, song: SongStorable, card: _SongCardItem | None
    ) -> _SongCardItem:
        if card is not None:
            card.setSong(song)
            return card
        card = PlaylistSongCard(
            song,
            self._dp,
            mwindow=self._mwindow,
            plp=self,
            parent=self.lst.viewport(),
            lazy=True,
        )
        card.clicked.connect(self._onSongClicked)
        card.queued.connect(self._onSongClicked)
        return card

    def _onSongClicked(self, storable: SongStorable) -> None:
        event_bus.emit(Events.PLAY_PLAYLIST_STORABLE, storable)

    def refreshPlaylistWidget(self) -> None:
        scrollbar = self.lst.verticalScrollBar()
        value = scrollbar.value()
        self.lst.setSongs(list(self._pm.playlist))
        if value:
            self.lst.doItemsLayout()
            scrollbar.setValue(value)
        self._syncPlaylistSelection()

    def movePlaylistSong(self, song: SongStorable, delta: int):
        playlist = self._pm.playlist
        try:
            old_index = playlist.index(song)
        except ValueError:
            return

        new_index = old_index + delta
        if new_index < 0 or new_index >= len(playlist):
            return

        current_song = None
        if 0 <= self._pm.current_index < len(playlist):
            current_song = playlist[self._pm.current_index]

        playlist[old_index], playlist[new_index] = (
            playlist[new_index],
            playlist[old_index],
        )
        if current_song is not None:
            self._pm.current_index = playlist.index(current_song)

        event_bus.emit(Events.PLAYLIST_CHANGED)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setPen(QPen(WHITE if theme.isDark() else QColor(0, 0, 0, 100), 1))
        painter.setBrush(flashWhite(self.bg_color, backgroundFlashAmount(self.ctx)))
        painter.drawRoundedRect(self.rect(), 10, 10)
        painter.end()
