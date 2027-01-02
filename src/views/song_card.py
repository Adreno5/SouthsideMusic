from __future__ import annotations

import logging

import os
import threading
import weakref
from typing import Callable, TYPE_CHECKING, Literal, override

from shiboken6 import isValid

if TYPE_CHECKING:
    from views.main_window import MainWindow
    from views.playlist_page import PlaylistPage
    from views.playing_page import PlayingPage

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtGui import Qt
from PySide6.QtWidgets import QSizePolicy, QSpacerItem
from core.i18n import bindText, tr
from services.events import Events, event_bus
from PySide6.QtGui import (
    QContextMenuEvent,
    QHideEvent,
    QImage,
    QMouseEvent,
    QPixmap,
    QPixmapCache,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CheckBox,
    FluentIcon,
    IndeterminateProgressRing,
    InfoBar,
    MenuAnimationType,
    MessageBoxBase,
    PrimaryToolButton,
    RoundMenu,
    SubtitleLabel,
    TransparentPushButton,
    TransparentToolButton,
)

from core.cache_cleanup import touchCacheFile
from core.models import (
    MUSIC_DATA_DIR,
    CloudFolderInfo,
    SearchSongInfo,
    SongDetail,
    SongInfo,
    SongStorable,
    getCachedHashes,
)
from core.icons import bindIcon, getQIcon
from core.image import loadImageFromBytes, submitImageTask
from core.downloader import (
    asyncTask,
)
import requests
from core.favorites import favorites_manager
from core.backend import getBackend
from core.app_context import AppContext
from core.qt_utils import PlaybackPressFilter
from core import theme
from views.list_widget import SListWidget
from views.folder_card import CloudFolderCard, LocalFolderCard
from views.scroll_label import ScrollingLabel, ScrollingSubtitleLabel
from views.song_export import exportSong


_image_download_locks: dict[str, threading.Lock] = {}


def _artist_names_text(storable: SongStorable) -> str:
    return '、'.join(artist.name for artist in storable.artists)


def _export_default_path(storable: SongStorable, fmt: str) -> str:
    artists_text = _artist_names_text(storable)
    if artists_text:
        return f'./{storable.name} - {artists_text}{fmt}'
    return f'./{storable.name}{fmt}'


def _get_image_download_lock(song_id: str) -> threading.Lock:
    if song_id not in _image_download_locks:
        _image_download_locks[song_id] = threading.Lock()
    return _image_download_locks[song_id]


class DummyCard:
    def __init__(self, storable: SongStorable):
        self.info: SongInfo = SongInfo(
            name=storable.name,
            artists=storable.artists,
            id=storable.id,
            privilege=-1,
            duration=storable.duration,
        )
        self.detail: SongDetail = SongDetail(image_url='')
        self.storable: SongStorable = storable


class FolderSelectDialog(MessageBoxBase):
    def __init__(self, parent, mwindow, song_id: str | list[str]):
        super().__init__(parent)
        self._mwindow = mwindow
        self._cloud_playlists: list[CloudFolderInfo] = []
        song_ids = [song_id] if isinstance(song_id, str) else song_id

        self.title_label = SubtitleLabel()
        bindText(self.title_label, 'song_card.add_to_folder')
        self.viewLayout.addWidget(self.title_label)

        self.list_widget = SListWidget()
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.list_widget.setFixedWidth(int(parent.width() * 0.6))
        self.viewLayout.addWidget(self.list_widget)

        local_folders = [
            f
            for f in favorites_manager.folders
            if any(
                not any(s.id == selected_id for s in f.songs)
                for selected_id in song_ids
            )
        ]

        if local_folders:
            self.list_widget.addItem(QListWidgetItem(tr('song_card.local')))
            for folder in local_folders:
                card = LocalFolderCard(
                    folder,
                    self.list_widget.width(),
                    self._mwindow.ctx,
                )
                card.clicked.connect(
                    lambda f=folder: self._select('local', f.folder_name, None)
                )
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, folder)
                item.setSizeHint(card.sizeHint())
                self.list_widget.addItem(item)
                self.list_widget.setItemWidget(item, card)

        create_item = QListWidgetItem()
        create_btn = TransparentPushButton(FluentIcon.ADD_TO, '')
        bindText(create_btn, 'song_card.create_new_folder')
        create_btn.clicked.connect(self._selectCreateNew)
        create_item.setSizeHint(create_btn.sizeHint())
        self.list_widget.addItem(create_item)
        self.list_widget.setItemWidget(create_item, create_btn)

        logged = getBackend().loggedIn()
        if logged:
            self.list_widget.addItem(QListWidgetItem(tr('song_card.cloud')))
            self._cloud_section_idx = self.list_widget.count()
            loading_item = QListWidgetItem(tr('song_card.loading'))
            self.list_widget.addItem(loading_item)
            threading.Thread(target=self._loadCloudPlaylists, daemon=True).start()

        self.yesButton.hide()
        self._selected: tuple[Literal['local', 'cloud'], str, str | None] | None = None

    def _select(self, sel_type: Literal['local', 'cloud'], name, cloud_id):
        self._selected = (sel_type, name, cloud_id)
        self.accept()

    def _selectCreateNew(self):
        self._selected = ('local', '+ Create New Folder...', None)
        self.accept()

    def _loadCloudPlaylists(self):
        try:
            playlists = getBackend().getUserPlaylists()
            self._mwindow.ctx.addScheduledTask(lambda: self._onCloudLoaded(playlists))
        except Exception:
            self._mwindow.ctx.addScheduledTask(
                lambda: self.list_widget.addItem(
                    QListWidgetItem(tr('song_card.failed_to_load'))
                )
            )

    def _onCloudLoaded(self, playlists: list[CloudFolderInfo]):
        self._cloud_playlists = playlists
        for _ in range(self.list_widget.count() - self._cloud_section_idx):
            self.list_widget.takeItem(self._cloud_section_idx)
        width = self.list_widget.width()
        ctx = self._mwindow.ctx
        for pl in playlists:
            card = CloudFolderCard(pl, width, ctx)
            card.clicked.connect(
                lambda f=pl: self._select('cloud', f.folder_name, str(f.id))
            )
            item = QListWidgetItem()
            item.setSizeHint(card.sizeHint())
            item.setData(Qt.ItemDataRole.UserRole, pl)
            self.list_widget.addItem(item)
            self.list_widget.setItemWidget(item, card)

    def getSelectedFolderInfo(
        self,
    ) -> tuple[Literal['local', 'cloud'], str, str | None] | None:
        return self._selected


class SearchSongCard(QWidget):
    imageLoaded = Signal(str, QImage)

    def __init__(
        self, info: SearchSongInfo, play_callback: Callable, ctx: AppContext
    ) -> None:
        super().__init__()
        self.info = info
        self._play_callback = play_callback
        self.ctx = ctx
        self._mwindow = self.ctx.main_window

        self.detail = SongDetail(image_url='')

        global_layout = QVBoxLayout()
        top_layout = QHBoxLayout()

        self.img_label = QLabel()
        self.img_label.setFixedSize(100, 100)
        top_layout.addWidget(self.img_label)
        self.img_label.hide()
        self.ring = IndeterminateProgressRing(start=False)
        self.ring.setFixedSize(100, 100)
        top_layout.addWidget(self.ring)
        artists_text = '、'.join(a.name for a in info.artists)
        title_label = ScrollingSubtitleLabel(info.name)

        topright_layout = QVBoxLayout()
        topright_layout.addSpacerItem(
            QSpacerItem(
                0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
            )
        )
        topright_layout.addWidget(title_label)
        artists_label = ScrollingLabel(artists_text)
        topright_layout.addWidget(artists_label)
        topright_layout.addSpacerItem(
            QSpacerItem(
                0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
            )
        )

        top_layout.addLayout(topright_layout)

        bottom_layout = QHBoxLayout()

        self.playbtn = PrimaryToolButton(FluentIcon.SEND)
        self.playbtn.setEnabled(True)
        bottom_layout.addWidget(self.playbtn)
        self.playbtn.installEventFilter(PlaybackPressFilter(self.playbtn))
        self.playbtn.pressed.connect(self.play)

        self.favbtn = TransparentToolButton()
        bindIcon(self.favbtn, 'fav')
        self.favbtn.setEnabled(True)
        bottom_layout.addWidget(self.favbtn)
        self.favbtn.clicked.connect(self.addToFavorites)

        bottom_layout.addSpacerItem(
            QSpacerItem(
                0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
            )
        )

        global_layout.addLayout(top_layout)
        global_layout.addLayout(bottom_layout)

        self.setLayout(global_layout)

        self.load = False
        self._released = False
        self.imageLoaded.connect(self.onImageLoaded)

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._released and not self.ring.isHidden():
            self.ring.start()

    @override
    def hideEvent(self, event: QHideEvent) -> None:
        self.ring.stop()
        super().hideEvent(event)

    def releaseResources(self) -> None:
        if self._released:
            return
        self._released = True
        self.load = False
        try:
            self.ring.stop()
            self.img_label.clear()
        except RuntimeError:
            pass

    def play(self):
        self._play_callback(self)

    def addToFavorites(self):
        song_id = str(self.info.id)
        logged = getBackend().loggedIn()
        all_local_have = bool(favorites_manager.folders) and all(
            any(s.id == song_id for s in f.songs) for f in favorites_manager.folders
        )
        if all_local_have and not logged:
            InfoBar.info(
                tr('song_card.already_saved'),
                tr('song_card.this_song_is_already_in_all_folders'),
                parent=self._mwindow,
                duration=3000,
            )
            return

        dialog = FolderSelectDialog(self._mwindow, self._mwindow, song_id)
        reply = dialog.exec()
        if not reply:
            return
        selection = dialog.getSelectedFolderInfo()
        if selection is None:
            return

        folder_type, folder_name, cloud_id = selection

        if folder_type == 'cloud' and cloud_id:
            result: dict[str, bool] = {}

            def _addCloud() -> None:
                result['added'] = getBackend().editPlaylist(
                    'add', [str(self.info.id)], cloud_id
                )

            def _finishCloud() -> None:
                if not result.get('added', False):
                    InfoBar.warning(
                        tr('song_card.session_expired'),
                        tr('song_card.please_re_login_to_perform_this_action'),
                        parent=self._mwindow,
                        duration=5000,
                    )
                    return
                event_bus.emit(Events.MWINDOW_REFRESH_FOLDERS)
                InfoBar.success(
                    tr('song_card.favorited'),
                    tr(
                        'song_card.added_song_name_to_cloud_playlist_folder_name',
                        song_name=self.info.name,
                        folder_name=folder_name,
                    ),
                    parent=self._mwindow,
                    duration=3000,
                )

            asyncTask(_addCloud, (), self._mwindow, _finishCloud)
            return

        if folder_name == '+ Create New Folder...':
            from core.dialogs import getTextLineedit

            folder_name = getTextLineedit(
                tr('song_card.create_new_folder_2'),
                tr('song_card.my_first_folder'),
                tr('song_card.my_first_folder'),
                self._mwindow,
            )
            if not folder_name:
                return
            favorites_manager.addFolder(folder_name)

        cached = getCachedHashes(song_id)
        storable = SongStorable(
            info=SongInfo(
                name=self.info.name,
                artists=self.info.artists,
                id=str(self.info.id),
                privilege=-1,
                duration=self.info.duration,
            ),
            image=None,
            image_cache_hash=cached.get('image_cache_hash', ''),
            content_cache_hash=cached.get('content_cache_hash', ''),
        )
        if not favorites_manager.addSong(folder_name, storable):
            InfoBar.warning(
                tr('song_card.folder_not_found'),
                tr(
                    'song_card.folder_folder_name_may_have_been_removed',
                    folder_name=folder_name,
                ),
                parent=self._mwindow,
                duration=3000,
            )
            return

        event_bus.emit(Events.FAVORITES_CHANGED, folder_name)
        event_bus.emit(Events.MWINDOW_REFRESH_FOLDERS)

        InfoBar.success(
            tr('song_card.favorited'),
            tr(
                'song_card.added_song_name_to_folder_name',
                song_name=self.info.name,
                folder_name=folder_name,
            ),
            parent=self._mwindow,
            duration=3000,
        )

    def loadDetailAndImage(self) -> None:
        if self.load or self._released:
            return
        self.load = True
        card_ref = weakref.ref(self)
        info_id = str(self.info.id)
        album_cover = self.info.album.cover_url
        ctx = self.ctx
        target = self.img_label.size()

        def _do() -> None:
            card = card_ref()
            if card is None or card._released:
                return
            try:
                img_url = album_cover or getBackend().getTrackDetail(info_id).cover_url
                img_bytes = requests.get(img_url, timeout=(3.05, 8)).content
                image = loadImageFromBytes(img_bytes, target)
            except Exception as error:
                logging.getLogger(__name__).warning(
                    'failed to load search cover for %s: %s', info_id, error
                )
                ctx.addScheduledTask(_applyImage, album_cover, QImage())
                return
            ctx.addScheduledTask(_applyImage, img_url, image)

        def _applyImage(img_url: str, image: QImage) -> None:
            card = card_ref()
            if card is None or card._released or not isValid(card):
                return
            card.detail.image_url = img_url
            card.imageLoaded.emit(img_url, image)

        submitImageTask(_do)

    def onImageLoaded(self, image_url: str, image: QImage) -> None:
        if self._released:
            return
        self.detail.image_url = image_url
        self.ring.stop()
        self.ring.hide()
        self.img_label.show()
        if not image.isNull():
            self.img_label.setPixmap(QPixmap.fromImage(image))
        self.playbtn.setEnabled(True)


class _SongCardItem(QWidget):
    clicked = Signal(object)
    queued = Signal(object)
    selectionChanged = Signal(object, bool)

    def __init__(
        self,
        storable: SongStorable,
        dp: PlayingPage | None = None,
        mwindow: MainWindow | None = None,
        plp: PlaylistPage | None = None,
        parent: QWidget | None = None,
        lazy: bool = False,
        sortable: bool = True,
    ) -> None:
        super().__init__(parent)
        self._logger = logging.getLogger(__name__)
        self._dp: PlayingPage = dp  # type: ignore
        self._mwindow: MainWindow = mwindow  # type: ignore
        self._plp: PlaylistPage = plp  # type: ignore
        self.load = False
        self.selection_mode = False
        self._released = False
        self._image_event_subscribed = False
        self._storable_event_subscribed = False
        self._load_image_seq = 0
        self._sortable = sortable

        self.setWindowOpacity(0)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)

        self.select_box = CheckBox()
        self.select_box.hide()
        self.select_box.setFixedSize(24, 24)
        self.select_box.stateChanged.connect(self._onSelectionChanged)
        layout.addWidget(self.select_box)

        if sortable:
            order_layout = QVBoxLayout()
            order_layout.setContentsMargins(0, 0, 0, 0)
            order_layout.setSpacing(0)
            self.move_up_btn = TransparentToolButton()
            self.move_down_btn = TransparentToolButton()
            self._refreshMoveIcons()
            self.move_up_btn.setFixedSize(24, 24)
            self.move_down_btn.setFixedSize(24, 24)
            self.move_up_btn.clicked.connect(lambda: self.moveRequested(-1))
            self.move_down_btn.clicked.connect(lambda: self.moveRequested(1))
            order_layout.addWidget(self.move_up_btn)
            order_layout.addWidget(self.move_down_btn)
            layout.addLayout(order_layout)

        self.img_label = QLabel()
        self.img_label.setFixedSize(50, 50)
        self.img_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.img_label)
        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(2)
        text_layout.addSpacerItem(
            QSpacerItem(0, 0, QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        )
        self.title_label = ScrollingSubtitleLabel()
        text_layout.addWidget(self.title_label)
        self.artists_label = ScrollingLabel()
        text_layout.addWidget(self.artists_label)
        text_layout.addSpacerItem(
            QSpacerItem(0, 0, QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        )
        layout.addLayout(text_layout, 1)

        layout.addSpacerItem(
            QSpacerItem(0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        )

        self.count_label = SubtitleLabel()
        suffix_label = QLabel()
        bindText(suffix_label, 'song_card.played_times')

        layout.addWidget(self.count_label)
        layout.addWidget(suffix_label)

        self.setSong(storable)
        if not lazy:
            self.loadDetailAndImage()

        self._subscribeStorableCount()
        if self._sortable:
            event_bus.subscribe(Events.POST_THEME_CHANGED, self._refreshMoveIcons)

    def setSong(self, storable: SongStorable, selected: bool = False) -> None:
        self._load_image_seq += 1
        self.load = False
        self.select_box.setDown(False)
        if self._sortable:
            self.move_up_btn.setDown(False)
            self.move_down_btn.setDown(False)
        self.storable = storable
        self.img_label.clear()
        self.title_label.setText(storable.name)
        self.title_label.setToolTip(storable.name)
        artists = '、'.join(obj.name for obj in storable.artists if obj.name)
        self.artists_label.setText(artists)
        self.artists_label.setToolTip(artists)
        self.count_label.setText(str(storable.count))
        with QSignalBlocker(self.select_box):
            self.setSelected(selected)

    def _refreshMoveIcons(self) -> None:
        icon_theme: Literal['dark', 'light'] = 'dark' if theme.isDark() else 'light'
        self.move_up_btn.setIcon(getQIcon('drop_up', icon_theme))
        self.move_down_btn.setIcon(getQIcon('drop_down', icon_theme))

    def _subscribeImageAsset(self) -> None:
        if self._image_event_subscribed:
            return
        event_bus.subscribe(
            Events.IMAGE_ASSET_PERSISTED, self._on_image_asset_persisted
        )
        self._image_event_subscribed = True

    def _subscribeStorableCount(self) -> None:
        if self._storable_event_subscribed:
            return
        event_bus.subscribe(
            Events.STORABLE_COUNT_CHANGED, self._on_storable_count_changed
        )
        self._storable_event_subscribed = True

    def releaseResources(self) -> None:
        if self._released:
            return
        self._released = True
        self.load = False
        self._load_image_seq += 1
        if self._sortable:
            event_bus.unsubscribe(Events.POST_THEME_CHANGED, self._refreshMoveIcons)
        if self._image_event_subscribed:
            event_bus.unsubscribe(
                Events.IMAGE_ASSET_PERSISTED, self._on_image_asset_persisted
            )
            self._image_event_subscribed = False
        if self._storable_event_subscribed:
            event_bus.unsubscribe(
                Events.STORABLE_COUNT_CHANGED, self._on_storable_count_changed
            )
            self._storable_event_subscribed = False
        try:
            self.img_label.clear()
        except RuntimeError:
            pass

    def _on_storable_count_changed(self, storable: SongStorable) -> None:
        if self._released:
            return
        if storable != self.storable:
            return

        self.storable.count = storable.count
        self.count_label.setText(str(storable.count))

    def loadDetailAndImage(self) -> None:
        if self.load or self._released:
            return
        self.load = True
        if self._dp:
            self._subscribeImageAsset()
        self.loadImage()

    def _on_image_asset_persisted(self, storable: SongStorable) -> None:
        if self._released or not self.load:
            return
        if storable is self.storable:
            self.loadImage()

    def moveRequested(self, delta: int):
        pass

    def setSelectionMode(self, state: bool) -> None:
        self.selection_mode = state
        self.select_box.setVisible(state)
        if not state:
            self.select_box.setChecked(False)

    def isSelected(self) -> bool:
        return self.select_box.isChecked()

    def setSelected(self, state: bool) -> None:
        self.select_box.setChecked(state)

    def _onSelectionChanged(self, state: int) -> None:
        self.selectionChanged.emit(self.storable, self.select_box.isChecked())

    def _auto_download_missing_image(self, storable: SongStorable) -> None:
        if self._released or not self.load or self.storable is not storable:
            return
        if storable.imageCached():
            return

        lock = _get_image_download_lock(storable.id)
        if not lock.acquire(blocking=False):
            return
        try:
            if storable.imageCached():
                return
            try:
                detail = getBackend().getTrackDetail(storable.id)
                storable.ensureDetails(detail)
                image_url = detail.cover_url
                image_bytes = requests.get(image_url, timeout=(3.05, 8)).content
            except Exception as e:
                self._logger.warning(
                    f'failed to auto-download image for {storable.id}: {e}'
                )
                return

            if not image_bytes:
                return
            storable.cacheImage(image_bytes)
            favorites_manager._saveAsync()
            event_bus.emitInMainThread(Events.IMAGE_ASSET_PERSISTED, storable)
        finally:
            lock.release()

    def loadImage(self) -> None:
        if self._mwindow is None:
            return
        if self._released or not self.load:
            return

        self._load_image_seq += 1
        load_image_seq = self._load_image_seq
        card_ref = weakref.ref(self)
        storable = self.storable
        ctx = self._mwindow.ctx
        image_size = self.img_label.size()
        cache_key = (
            f'southside-song-cover:{storable.image_cache_hash}:'
            f'{image_size.width()}x{image_size.height()}'
            if storable.image_cache_hash
            else ''
        )
        if cache_key:
            pixmap = QPixmapCache.find(cache_key)
            if pixmap is not None:
                self.img_label.setPixmap(pixmap)
                return

        def _decode() -> None:
            card = card_ref()
            if card is None or card._released or card._load_image_seq != load_image_seq:
                return
            try:
                image_bytes = storable.getImageBytes()
            except FileNotFoundError:
                card._auto_download_missing_image(storable)
                return
            except PermissionError:
                return
            image = loadImageFromBytes(image_bytes, image_size)
            if not image.isNull():
                ctx.addScheduledTask(_finish, image)

        def _finish(image: QImage) -> None:
            card = card_ref()
            if card is None or card._released or not isValid(card):
                return
            if card._load_image_seq != load_image_seq or not card.load:
                return
            pixmap = QPixmap.fromImage(image)
            if cache_key:
                QPixmapCache.insert(cache_key, pixmap)
            card.img_label.setPixmap(pixmap)

        submitImageTask(_decode)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            if self.selection_mode:
                self.setSelected(not self.isSelected())
                return super().mousePressEvent(event)
            cover_rect = self.img_label.geometry()
            if cover_rect.contains(event.pos()):
                self.queued.emit(self.storable)
            else:
                self.clicked.emit(self.storable)
        return super().mousePressEvent(event)

    def _addTo(self, song: SongStorable) -> None:
        song_id = str(song.id)
        logged = getBackend().loggedIn()
        all_local_have = bool(favorites_manager.folders) and all(
            any(s.id == song_id for s in f.songs) for f in favorites_manager.folders
        )
        if all_local_have and not logged:
            InfoBar.info(
                tr('song_card.already_saved'),
                tr('song_card.this_song_is_already_in_all_folders'),
                parent=self._mwindow,
                duration=3000,
            )
            return

        dialog = FolderSelectDialog(self._mwindow, self._mwindow, song_id)
        reply = dialog.exec()
        if not reply:
            return
        selection = dialog.getSelectedFolderInfo()
        if selection is None:
            return

        folder_type, folder_name, cloud_id = selection

        if folder_type == 'local':
            favorites_manager.addSong(folder_name, song)
        elif folder_type == 'cloud':
            result: dict[str, bool] = {}

            def _addCloud() -> None:
                result['added'] = getBackend().editPlaylist(
                    'add', [song_id], str(cloud_id)
                )

            def _finishCloud() -> None:
                if not result.get('added', False):
                    InfoBar.warning(
                        tr('song_card.session_expired'),
                        tr('song_card.please_re_login_to_perform_this_action'),
                        parent=self._mwindow,
                        duration=5000,
                    )
                    return
                self._showAdded(folder_name, song)

            asyncTask(_addCloud, (), self._mwindow, _finishCloud)
            return

        self._showAdded(folder_name, song)

    def _showAdded(self, folder_name: str, song: SongStorable) -> None:
        InfoBar.info(
            tr('song_card.added'),
            tr(
                'song_card.song_song_name_has_been_added_to_folder_name',
                song_name=song.name,
                folder_name=folder_name,
            ),
            parent=self._mwindow,
            duration=3000,
        )
        event_bus.emit(Events.MWINDOW_REFRESH_FOLDERS)

    def _exportSongAsync(self, song: SongStorable) -> None:
        if not self._dp.playing_manager.ensureAssets(song):
            return
        cache_path = os.path.join(MUSIC_DATA_DIR, song.content_cache_hash)
        result: dict[str, object] = {}

        def _read() -> None:
            try:
                from core.soundfile import getSongFormat

                with open(cache_path, 'rb') as file:
                    music_bytes = file.read()
                touchCacheFile(cache_path)
                result['format'] = getSongFormat(music_bytes)
            except Exception as error:
                result['error'] = error

        def _choose() -> None:
            error = result.get('error')
            if error is not None:
                self._logger.exception(error)
                InfoBar.error(
                    tr('song_card.export_song'),
                    str(error),
                    parent=self._mwindow,
                    duration=5000,
                )
                return
            export_path, _format = QFileDialog.getSaveFileName(
                self._mwindow,
                tr('song_card.export_song'),
                _export_default_path(song, str(result.get('format', ''))),
                tr('song_card.song_files_mp3_m4a_flac_wav_ogg_opus'),
            )
            if export_path:
                exportSong(song, cache_path, export_path, self._mwindow)

        asyncTask(_read, (), self._mwindow, _choose)


class PlaylistSongCard(_SongCardItem):
    def moveRequested(self, delta: int):
        self._plp.movePlaylistSong(self.storable, delta)

    @override
    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        song = self.storable
        menu = RoundMenu(parent=self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        export = Action(tr('song_card.export'), menu)
        export.setIcon(getQIcon('export'))
        rm = Action(tr('song_card.remove'), menu)
        rm.setIcon(getQIcon('remove'))
        addto = Action(tr('song_card.add_to'), menu)
        addto.setIcon(getQIcon('add'))
        addto.triggered.connect(lambda: self._addTo(song))

        export.triggered.connect(lambda: self._exportSongAsync(song))
        rm.triggered.connect(lambda: self._removeSong(song))

        menu.addActions([export, rm, addto])

        menu.exec(event.globalPos(), aniType=MenuAnimationType.DROP_DOWN)

    def _removeSong(self, song: SongStorable) -> None:
        playlist = self._dp.playing_manager.playlist
        for i, storable in enumerate(playlist):
            if storable.id == song.id:
                playlist.remove(playlist[i])
                break

        event_bus.emit(Events.PLAYLIST_CHANGED)

        if self._dp.cur:
            if song.id == self._dp.cur.storable.id:
                event_bus.emit(Events.PLAY_SONG_AT_INDEX, self._dp.current_index)


class FavoriteSongCard(_SongCardItem):
    def __init__(
        self,
        storable,
        dp,
        mwindow,
        plp,
        remove_callback=None,
        move_callback=None,
        parent=None,
        lazy=False,
        sortable=True,
    ):
        super().__init__(
            storable, dp, mwindow, plp, parent, lazy=lazy, sortable=sortable
        )
        self._remove_callback = remove_callback
        self._move_callback = move_callback

    def moveRequested(self, delta: int):
        if self._move_callback:
            self._move_callback(self.storable, delta)

    @override
    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        song = self.storable
        menu = RoundMenu(parent=self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        export = Action(tr('song_card.export'), menu)
        export.setIcon(getQIcon('export'))
        export.triggered.connect(lambda: self._exportSongAsync(song))

        remove = Action(tr('song_card.remove'), menu)
        remove.setIcon(getQIcon('remove'))
        if self._remove_callback:
            remove.triggered.connect(lambda: self._remove_callback(song))

        addto = Action(tr('song_card.add_to'), menu)
        addto.setIcon(getQIcon('add'))
        addto.triggered.connect(lambda: self._addTo(song))

        menu.addActions([export, addto, remove])

        menu.exec(event.globalPos(), aniType=MenuAnimationType.DROP_DOWN)


class CloudFavoriteSongCard(FavoriteSongCard):
    def __init__(
        self,
        storable: SongStorable,
        dp: PlayingPage | None,
        mwindow: MainWindow | None,
        plp: PlaylistPage | None,
        remove_callback: Callable[[SongStorable], None] | None = None,
        parent: QWidget | None = None,
        lazy: bool = False,
    ) -> None:
        super().__init__(
            storable,
            dp,
            mwindow,
            plp,
            remove_callback,
            parent=parent,
            lazy=lazy,
            sortable=False,
        )
