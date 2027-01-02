from __future__ import annotations

import logging
import sys
import threading
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast, override
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from PySide6.QtCore import (
    QAbstractAnimation,
    QBuffer,
    QCoreApplication,
    QEvent,
    QIODevice,
    QPoint,
    QSize,
    Qt,
)
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QImage,
    QImageReader,
    QPaintEvent,
    QPixmap,
    QPixmapCache,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget
from qfluentwidgets import RoundMenu, ScrollBar, TransparentToolButton

from core.app_context import AppContext
from core.config import cfg
from core.favorites import favorites_manager
from core.image import encodePng, loadImageFromBytes, submitImageTask
from core.qt_utils import PlaybackPressFilter
from core.models import (
    AlbumInfo,
    ArtistInfo,
    BeReplyComment,
    CloudFolderInfo,
    Comment,
    CommentInfo,
    LocalFolderInfo,
    PrivilegeInfo,
    SearchCloudFolderInfo,
    SearchSongInfo,
    SongInfo,
    SongStorable,
    UserInfo,
)
from services.events import EventBus, Events
from views.comments_page import CommentCard, CommentsPage
from views.favorites_page import FavoritesPage
from views.folder_card import SearchCloudFolderCard
from views.main_window import MainWindow
from views.lyrics_viewer import LyricsViewer
from views.playing_page import PlayingPage
from views.playlist_page import PlaylistPage
from views.search_page import SearchPage
from views.song_card import SearchSongCard, _SongCardItem
from views.list_widget import SListWidget


class SongListViewTests(unittest.TestCase):
    @classmethod
    @override
    def setUpClass(cls) -> None:
        cls.app = cast(QApplication, QApplication.instance()) or QApplication([])

    @override
    def setUp(self) -> None:
        self.ctx = AppContext()
        self.songs = [
            SongStorable(SongInfo(name=f'Song {i}', artists=[], id=str(i), privilege=0))
            for i in range(300)
        ]
        patcher = patch.object(_SongCardItem, 'loadDetailAndImage', autospec=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def preparePage(self, page: QWidget) -> None:
        page.resize(680, 450)
        page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)

        def close() -> None:
            page.close()
            page.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        self.addCleanup(close)

    def waitForCard(self, view: SListWidget, row: int) -> _SongCardItem:
        for _ in range(100):
            card = view.itemWidget(view.item(row))
            if isinstance(card, _SongCardItem):
                return card
            QTest.qWait(10)
        self.fail(f'No song card for row {row}')

    def testHiddenPlaylistDoesNotBuildCards(self) -> None:
        self.ctx.playing_manager = SimpleNamespace(
            playlist=self.songs, clearPreload=lambda: None
        )
        self.ctx.playing_page = SimpleNamespace(cur=None)
        page = PlaylistPage(self.ctx)
        self.preparePage(page)

        page.refreshPlaylistWidget()
        QTest.qWait(30)
        self.assertEqual(len(page.findChildren(_SongCardItem)), 0)

        page.show()
        self.assertEqual(page.lst.count(), len(self.songs))
        self.assertIs(self.waitForCard(page.lst, 0).storable, self.songs[0])
        self.assertLessEqual(len(page.findChildren(_SongCardItem)), 12)

        page.lst.scrollToBottom()
        bottom_card = self.waitForCard(page.lst, 299)
        self.assertIs(bottom_card.storable, self.songs[-1])
        self.assertIsNone(page.lst.itemWidget(page.lst.item(0)))
        self.assertLessEqual(len(page.findChildren(_SongCardItem)), 12)

        page.hide()
        page.show()
        self.assertIs(self.waitForCard(page.lst, 299), bottom_card)

        page.hide()
        page.refreshPlaylistWidget()
        QTest.qWait(30)
        self.assertEqual(len(page.findChildren(_SongCardItem)), 0)

    def testFolderCanJumpToLastSongWithBatchSelection(self) -> None:
        page = FavoritesPage(self.ctx)
        self.preparePage(page)
        page.show()
        folder = LocalFolderInfo(folder_name='Large folder', songs=self.songs)
        with patch.object(favorites_manager, 'folders', [folder]):
            page.setDisplayFolder(folder)
            self.assertEqual(page.song_viewer.count(), len(self.songs))
            page.setBatchMode(True)
            page.selectAllSongs()
            page.song_viewer.scrollToBottom()
            card = self.waitForCard(page.song_viewer, 299)
            self.assertIs(card.storable, self.songs[-1])
            self.assertTrue(card.isSelected())
            self.assertLessEqual(len(page.findChildren(_SongCardItem)), 12)

            page.search_input.setText('Song 29')
            self.assertEqual(page.song_viewer.count(), 11)
            self.assertIs(
                self.waitForCard(page.song_viewer, 0).storable,
                self.songs[29],
            )

    def testRapidScrollFillsVisibleRowsWithoutReplacingWidgets(self) -> None:
        page = FavoritesPage(self.ctx)
        self.preparePage(page)
        self.songs[-1].artists = [ArtistInfo(1, 'Last artist')]
        self.songs[-1].count = 456
        removed = []
        page.deleteSong = removed.append
        page.setDisplayFolder(LocalFolderInfo('Scrolling', self.songs))
        page.setBatchMode(True)
        page.show()
        view = page.song_viewer
        self.waitForCard(view, 0).setSelected(True)
        self.waitForCard(view, (view.viewport().height() + 61) // 62)
        initial = set(view.cards())
        bar = view.verticalScrollBar()
        for offset in (bar.maximum(), 7051, 63, 0, bar.maximum()):
            bar.setValue(offset)
            first = view.indexAt(QPoint(4, 0)).row()
            last = view.indexAt(QPoint(4, view.viewport().height() - 1)).row()
            self.assertGreaterEqual(first, 0)
            self.assertGreaterEqual(last, first)
            for row in range(first, last + 1):
                item = view.item(row)
                card = view.itemWidget(item)
                self.assertIn(card, initial)
                self.assertIs(card.storable, self.songs[row])
                self.assertEqual(card.geometry().top(), view.visualItemRect(item).top())
                self.assertEqual(card.isSelected(), row == 0)
        self.assertEqual(page._selectedSongs(), [self.songs[0]])
        last_card = view.itemWidget(view.item(299))
        self.assertEqual(last_card.count_label.text(), '456')
        self.assertEqual(last_card.title_label.toolTip(), 'Song 299')
        self.assertEqual(last_card.artists_label.text(), 'Last artist')
        with patch.object(RoundMenu, 'exec'):
            last_card.contextMenuEvent(
                QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(), QPoint())
            )
        menu = last_card.findChild(RoundMenu)
        view.scrollToTop()
        menu.menuActions()[-1].trigger()
        self.assertEqual(removed, [self.songs[-1]])

    def testOpeningFolderDefersCardConstruction(self) -> None:
        page = FavoritesPage(self.ctx)
        self.preparePage(page)
        page.show()
        page.setDisplayFolder(LocalFolderInfo('Long folder', self.songs))
        self.assertFalse(page.song_viewer.cards())
        self.assertIs(self.waitForCard(page.song_viewer, 0).storable, self.songs[0])
        page.displayEmpty()
        self.app.processEvents()
        self.assertFalse(page.song_viewer.cards())

    def testListOnlyPaintsActiveScrollBar(self) -> None:
        view = SListWidget()
        self.preparePage(view)
        view.addItems(['Song'] * 100)
        view.show()
        self.app.processEvents()
        self.assertEqual(
            [bar for bar in view.findChildren(ScrollBar) if bar.isVisible()],
            [view.scrollDelegate.vScrollBar],
        )
        view.scrollDelegate.vScrollBar.scrollValue(240)
        view.clear()
        self.assertFalse(view.scrollDelegate.vScrollBar.animating_objs)

    def testReboundCardDiscardsPreviousCover(self) -> None:
        window = QWidget()
        self.preparePage(window)
        setattr(window, 'ctx', self.ctx)
        card = _SongCardItem(self.songs[0], mwindow=window, parent=window, lazy=True)
        self.addCleanup(card.releaseResources)
        image = QImage(50, 50, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.red)
        card.img_label.setPixmap(QPixmap.fromImage(image))
        card.load = True
        with (
            patch.object(self.songs[0], 'getImageBytes', return_value=encodePng(image)),
            patch('views.song_card.submitImageTask') as submit,
        ):
            card.loadImage()
            submit.call_args.args[0]()
            card.setSong(self.songs[1])
            card.load = True
            self.app.processEvents()
            self.assertTrue(card.img_label.pixmap().isNull())

    def testScrollDuringPressCannotMoveAnotherSong(self) -> None:
        page = FavoritesPage(self.ctx)
        self.preparePage(page)
        moves = []
        page.moveSong = lambda song, delta: moves.append((song.id, delta))
        page.setDisplayFolder(LocalFolderInfo('Sorting', self.songs))
        page.show()
        view = page.song_viewer
        card = self.waitForCard(view, 0)
        self.waitForCard(view, (view.viewport().height() + 61) // 62)
        QTest.mousePress(card.move_down_btn, Qt.MouseButton.LeftButton)
        view.scrollToBottom()
        QTest.mouseRelease(card.move_down_btn, Qt.MouseButton.LeftButton)
        self.assertFalse(moves)
        QTest.mouseClick(card.move_up_btn, Qt.MouseButton.LeftButton)
        self.assertEqual(moves, [(card.storable.id, -1)])

    def testPlaybackPressPrecedesPaintAndDoesNotRepeatOnDrag(self) -> None:
        events = []

        class Button(TransparentToolButton):
            @override
            def paintEvent(self, event: QPaintEvent) -> None:
                events.append('paint')
                super().paintEvent(event)

        button = Button()
        button.installEventFilter(PlaybackPressFilter(button))
        self.preparePage(button)
        button.show()
        self.app.processEvents()
        button.pressed.connect(lambda: events.append('press'))
        button.clicked.connect(lambda: events.append('click'))
        events.clear()
        QTest.mousePress(button, Qt.MouseButton.LeftButton)
        self.assertTrue(button.isDown())
        self.assertEqual(events, ['press'])
        QTest.mouseMove(button, QPoint(-40, -40))
        QTest.mouseMove(button, button.rect().center())
        QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
        self.assertFalse(button.isDown())
        self.assertFalse(button.isPressed)
        self.assertEqual(events.count('press'), 1)
        self.assertEqual(events.count('click'), 1)
        events.clear()
        QTest.keyPress(button, Qt.Key.Key_Space)
        self.assertEqual(events, ['press'])
        QTest.keyRelease(button, Qt.Key.Key_Space)
        button.click()
        QTest.mouseClick(button, Qt.MouseButton.RightButton)
        button.setDisabled(True)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertEqual(events.count('press'), 2)
        self.assertEqual(events.count('click'), 2)

    def testFolderClickOnlyStartsSelectedSong(self) -> None:
        self.ctx.playing_manager = Mock()
        page = FavoritesPage(self.ctx)
        self.preparePage(page)
        page.curr_folder = LocalFolderInfo(folder_name='Large folder', songs=self.songs)
        with patch('views.favorites_page.event_bus.emit') as emit:
            page._replaceAndPlay(self.songs[153])
        self.ctx.playing_manager.setPlaylist.assert_called_once_with(self.songs)
        emit.assert_called_once_with(Events.PLAY_PLAYLIST_STORABLE, self.songs[153])

    def testSongCoverDoesNotUseAnOpenGLWidget(self) -> None:
        card = _SongCardItem(self.songs[0], lazy=True)
        self.preparePage(card)
        card.show()
        pixmap = QPixmap(50, 50)
        pixmap.fill(Qt.GlobalColor.red)
        card.img_label.setPixmap(pixmap)
        QTest.qWait(30)
        self.assertEqual(len(card.img_label.findChildren(QOpenGLWidget)), 0)

    def testOnlyVisibleLyricsNeedMetricsWhenSwitching(self) -> None:
        lines = [SimpleNamespace(content=str(i)) for i in range(1000)]
        viewer = SimpleNamespace(
            _mgr=SimpleNamespace(parsed=lines),
            _ymgr=SimpleNamespace(parsed=[]),
            _view_current_index=35,
            font_height=40,
            height=lambda: 400,
            isVisible=Mock(return_value=False),
            _textWidth=Mock(),
            _text_width_map={'old': 100},
            _yrc_width_cache={1: []},
        )
        LyricsViewer.prewarmFontMetrics(viewer)
        viewer._textWidth.assert_not_called()
        self.assertFalse(viewer._text_width_map)
        self.assertFalse(viewer._yrc_width_cache)
        viewer.isVisible.return_value = True
        LyricsViewer.prewarmFontMetrics(viewer)
        viewer._textWidth.assert_any_call('35')
        self.assertLessEqual(viewer._textWidth.call_count, 10)

    def testCoverChangesPlaybackColorsWithoutAThemeChange(self) -> None:
        self.ctx.app = self.app
        self.ctx.config = cfg
        self.ctx.transmgr = SimpleNamespace(parsed=[])
        self.ctx.ws_handler = SimpleNamespace(is_open=False)
        self.ctx.main_window = QWidget()
        self.preparePage(self.ctx.main_window)
        self.ctx.main_window.song_theme = None
        bus = EventBus()
        changes = []
        bus.subscribe(Events.POST_THEME_CHANGED, lambda: changes.append('theme'))
        with (
            patch('views.playing_page.event_bus', bus),
            patch('views.lyrics_viewer.event_bus', bus),
        ):
            page = PlayingPage(self.ctx)
            self.preparePage(page)
            song = self.songs[0]
            bus.emit(Events.SONG_CHANGED, song)
            before = page.bg_color
            image = QImage(8, 8, QImage.Format.Format_RGB32)
            image.fill(Qt.GlobalColor.red)
            bus.emit(Events.PLAYBACK_IMAGE_LOADED, song, b'', (255, 0, 0), image)
            self.assertEqual(self.ctx.main_window.song_theme, QColor(255, 0, 0))
            self.assertNotEqual(page.bg_color, before)
            self.assertFalse(page.img_label.pixmap().isNull())
            self.assertEqual(changes, [])
            bus.emit(Events.PLAYBACK_SONG_LOADING, song)
            self.assertFalse(page.ring.isHidden())
            bus.emit(Events.PLAYBACK_IMAGE_LOADED, song, b'')
            self.assertTrue(page.ring.isHidden())
            self.assertTrue(page.img_label.isHidden())

    def testLargeCoverThumbnailFitsBelowFullDecodeLimit(self) -> None:
        cover = QImage(2400, 1200, QImage.Format.Format_RGB32)
        cover.fill(Qt.GlobalColor.red)
        buffer = QBuffer()
        self.assertTrue(buffer.open(QIODevice.OpenModeFlag.WriteOnly))
        self.assertTrue(cover.save(buffer, 'JPEG'))
        limit = QImageReader.allocationLimit()
        try:
            QImageReader.setAllocationLimit(1)
            image = loadImageFromBytes(bytes(buffer.data()), QSize(50, 50))
        finally:
            QImageReader.setAllocationLimit(limit)
        self.assertEqual(image.size(), QSize(50, 25))
        self.assertGreater(image.pixelColor(25, 12).red(), 245)

    def testCoverScalingPreservesThinImagesAndEmptyTargets(self) -> None:
        cover = QImage(8, 1000, QImage.Format.Format_ARGB32)
        cover.fill(QColor(30, 100, 170, 128))
        data = encodePng(cover)
        image = loadImageFromBytes(data, QSize(50, 50))
        self.assertEqual(image.size(), QSize(1, 50))
        self.assertEqual(image.pixelColor(0, 20).alpha(), 128)
        self.assertTrue(loadImageFromBytes(data, QSize(0, 0)).isNull())
        self.assertEqual(loadImageFromBytes(data).size(), cover.size())
        self.assertTrue(loadImageFromBytes(b'broken', QSize(50, 50)).isNull())

    def testRemountedCardReusesDecodedThumbnail(self) -> None:
        window = QWidget()
        self.preparePage(window)
        setattr(window, 'ctx', self.ctx)
        self.addCleanup(QPixmapCache.clear)
        song = self.songs[0]
        song.image_cache_hash = 'song-list-cover-test'
        image = QImage(150, 100, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.red)

        with patch.object(song, 'getImageBytes', return_value=encodePng(image)) as read:
            for _ in range(2):
                card = _SongCardItem(song, mwindow=window, parent=window, lazy=True)
                card.load = True
                card.loadImage()
                for _ in range(100):
                    if not card.img_label.pixmap().isNull():
                        break
                    QTest.qWait(10)
                self.assertEqual(card.img_label.pixmap().width(), 50)
                self.assertEqual(card.img_label.pixmap().height(), 33)
                card.releaseResources()
            read.assert_called_once_with()

    def testSearchFolderOnlyQueuesOneCover(self) -> None:
        folder = SearchCloudFolderInfo('Playlist', 'cover', '1', 'Author')
        card = SearchCloudFolderCard(folder, 400, self.ctx)
        self.preparePage(card)
        with patch('views.folder_card.submitImageTask') as submit:
            for _ in range(20):
                card.loadDetailAndImage()
            self.assertTrue(card.load)
            submit.assert_called_once()

    def testSearchOnlyAnimatesVisibleUnloadedSongs(self) -> None:
        self.ctx.config = SimpleNamespace(search_type='Songs')
        page = SearchPage(self.ctx)
        self.preparePage(page)
        page.addSongs([
            SearchSongInfo(
                i, str(i), [], AlbumInfo(2, 'a', 'cover'), PrivilegeInfo(0, 0, False), 1
            )
            for i in range(20)
        ])
        page.show()
        self.app.processEvents()
        first, last = page.cards[0], page.cards[-1]
        self.assertTrue(first.isVisible())
        self.assertFalse(last.isVisible())
        self.assertEqual(last.ring.aniGroup.state(), QAbstractAnimation.State.Stopped)
        with patch('views.song_card.submitImageTask'):
            page.checkRect()
            self.assertEqual(
                first.ring.aniGroup.state(), QAbstractAnimation.State.Running
            )
            page.lst.scrollToBottom()
            self.assertFalse(first.isVisible())
            self.assertTrue(last.isVisible())
            bottom = page.lst.visualItemRect(page.lst.item(19))
            self.assertEqual(bottom.bottom(), page.lst.viewport().height() - 1)
            self.assertEqual(last.geometry().bottom(), bottom.bottom())
            old_position = first.pos()
            page.lst.verticalScrollBar().setValue(500)
            self.assertEqual(first.pos(), old_position)
            self.assertEqual(
                first.ring.aniGroup.state(), QAbstractAnimation.State.Stopped
            )
            page.lst.scrollToTop()
            self.assertTrue(first.isVisible())
            self.assertEqual(
                first.ring.aniGroup.state(), QAbstractAnimation.State.Running
            )
            first.onImageLoaded('cover', QImage())
            self.assertEqual(
                first.ring.aniGroup.state(), QAbstractAnimation.State.Stopped
            )

    def testSearchCoverSkipsReleasedCardsAndUsesAlbumUrl(self) -> None:
        song = SearchSongInfo(
            1, 'Song', [], AlbumInfo(2, 'Album', 'cover'), PrivilegeInfo(0, 0, False), 1
        )
        image = QImage(8, 8, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.blue)
        with (
            patch('views.song_card.submitImageTask') as submit,
            patch('views.song_card.getBackend') as backend,
            patch('views.song_card.requests.get') as get,
        ):
            get.return_value.content = encodePng(image)
            for release in (True, False):
                card = SearchSongCard(song, lambda _: None, self.ctx)
                self.preparePage(card)
                card.show()
                card.loadDetailAndImage()
                if release:
                    card.releaseResources()
                submit.call_args.args[0]()
                QTest.qWait(10)
                if release:
                    get.assert_not_called()
                else:
                    self.assertEqual(card.img_label.pixmap().width(), 100)
                    self.assertEqual(card.detail.image_url, 'cover')
                    self.assertFalse(card.img_label.findChildren(QOpenGLWidget))
            backend.assert_not_called()
            get.assert_called_once()

    def testNewSearchCancelsPartiallyRenderedAndLateResults(self) -> None:
        self.ctx.config = SimpleNamespace(search_type='Songs')
        page = SearchPage(self.ctx)
        self.preparePage(page)
        songs = [
            SearchSongInfo(
                i, str(i), [], AlbumInfo(2, 'a', ''), PrivilegeInfo(0, 0, False), 1
            )
            for i in range(4)
        ]
        with (
            patch('views.search_page.asyncTask') as tasks,
            patch('views.search_page.getBackend') as backend,
            patch.object(self.ctx, 'addScheduledSteps') as steps,
        ):
            backend.return_value.searchSong.side_effect = [
                songs[:2],
                songs[2:3],
                songs[:1],
                songs[3:],
            ]
            page.search('late')
            late = tasks.call_args.args[0]
            page.search('old')
            tasks.call_args.args[0]()
            old = steps.call_args.args[0]
            next(old)
            self.assertEqual(page.lst.count(), 1)
            page.search('new')
            tasks.call_args.args[0]()
            list(steps.call_args.args[0])
            list(old)
            late()
            list(steps.call_args.args[0])
            self.assertEqual(page.curr_offset, 1)
            self.assertFalse(page.searching)
            page.search('new', page.curr_offset)
            tasks.call_args.args[0]()
            list(steps.call_args.args[0])
            self.assertEqual([card.info.id for card in page.cards], [2, 3])
            self.assertEqual(page.curr_offset, 2)

    def testSearchChecksNextPageAfterLayout(self) -> None:
        self.ctx.config = SimpleNamespace(search_type='Songs')
        page = SearchPage(self.ctx)
        self.preparePage(page)
        self.ctx.main_window = SimpleNamespace(
            contents_widget=SimpleNamespace(currentWidget=lambda: page)
        )
        page.show()
        self.app.processEvents()
        with (
            patch('views.search_page.asyncTask') as tasks,
            patch('views.search_page.getBackend') as backend,
            patch.object(self.ctx, 'addScheduledSteps') as steps,
            patch('views.song_card.submitImageTask'),
        ):
            backend.return_value.searchSong.return_value = [
                SearchSongInfo(
                    i,
                    str(i),
                    [],
                    AlbumInfo(2, 'Album', ''),
                    PrivilegeInfo(0, 0, False),
                    1,
                )
                for i in range(8)
            ]
            page.search('query')
            tasks.call_args.args[0]()
            list(steps.call_args.args[0])
            self.assertFalse(page.searching)
            self.assertTrue(page.cards[0].load)
            self.assertFalse(page.cards[-1].load)

    def testCommentsRefreshCancelsOldRowsAndKeepsReplyGroups(self) -> None:
        self.ctx.playing_manager = SimpleNamespace(current_song=self.songs[0])
        page = CommentsPage(self.ctx)
        self.preparePage(page)
        user = UserInfo('user', '', 'name')
        parent = BeReplyComment('parent', user, 'original')
        reply = Comment('reply', user, 'reply', 0, datetime.now(), [parent])
        root = Comment('parent', user, 'original', 0, datetime.now(), None)
        with (
            patch('views.comments_page.asyncTask') as tasks,
            patch('views.comments_page.getBackend') as backend,
            patch.object(CommentCard, '_loadAvatar'),
            patch.object(self.ctx, 'addScheduledSteps') as steps,
        ):
            backend.return_value.getComments.side_effect = [
                CommentInfo([root, reply], 2, 'old'),
                CommentInfo([reply], 21, 'next'),
                CommentInfo([root, reply], 21, 'done'),
                OSError('offline'),
            ]
            page.loadComments()
            tasks.call_args.args[0]()
            old = steps.call_args.args[0]
            next(old)
            self.ctx.playing_manager.current_song = self.songs[1]
            page.loadComments()
            list(old)
            self.assertTrue(page.loading)
            self.assertEqual(page.comments_layout.count(), 0)
            tasks.call_args.args[0]()
            list(steps.call_args.args[0])
            self.assertTrue(page.can_load_more)
            page.loadMore()
            tasks.call_args.args[0]()
            list(steps.call_args.args[0])
            backend.return_value.getComments.assert_called_with(
                '1', 2, 20, 'time', 'next'
            )
            self.assertEqual(page.comments_layout.count(), 1)
            self.assertEqual(page.comment_card_map['parent'].replies, [reply])
            self.assertFalse(page.can_load_more)
            page.loadComments()
            with self.assertLogs('views.comments_page', level='ERROR'):
                tasks.call_args.args[0]()
            list(steps.call_args.args[0])
            self.assertFalse(page.loading)
            self.assertFalse(page.can_load_more)

    def testFolderRefreshKeepsOrderAndRecoversFromCloudError(self) -> None:
        window = QWidget()
        self.preparePage(window)
        window.ctx = self.ctx
        window._logger = logging.getLogger('test-folders')
        window._folder_refresh_seq = 0
        window._fp = SimpleNamespace(
            curr_folder=None, curr_cloud_folder=None, displayEmpty=Mock()
        )
        window.folders_list = SListWidget(window)
        window.refresh_button = QPushButton(window)
        window._folder_header_items = []
        window._addFolderHeader = lambda key: MainWindow._addFolderHeader(window, key)
        window.onAddCloudFolder = window.onAddLocalFolder = Mock()
        folder = LocalFolderInfo('local', [])
        cloud = CloudFolderInfo('cloud', '', '2')
        with (
            patch.object(favorites_manager, 'folders', [folder]),
            patch('views.main_window.scheduleFavoritesSave'),
            patch('views.main_window.getBackend') as backend,
            patch('views.main_window.asyncTask') as tasks,
            patch.object(self.ctx, 'addScheduledSteps') as steps,
        ):
            backend.return_value.getUserPlaylists.side_effect = [
                [cloud],
                [cloud],
                OSError('offline'),
            ]
            backend.return_value.getDailyRecommendSongs.return_value = []
            MainWindow.refreshFolders(window)
            list(steps.call_args.args[0])
            tasks.call_args_list[0].args[0]()
            stale = steps.call_args.args[0]
            MainWindow.refreshFolders(window)
            list(stale)
            self.assertFalse(window.refresh_button.isEnabled())
            list(steps.call_args.args[0])
            tasks.call_args_list[2].args[0]()
            list(steps.call_args.args[0])
            tasks.call_args_list[1].args[0]()
            tasks.call_args_list[3].args[0]()
            QTest.qWait(25)
            items = window.folders_list
            self.assertEqual(items.count(), 7)
            self.assertIsInstance(
                items.item(0).data(Qt.ItemDataRole.UserRole), LocalFolderInfo
            )
            self.assertEqual(items.item(2).data(Qt.ItemDataRole.UserRole), folder)
            self.assertEqual(items.item(5).data(Qt.ItemDataRole.UserRole), cloud)
            self.assertTrue(window.refresh_button.isEnabled())
            MainWindow.refreshFolders(window)
            list(steps.call_args.args[0])
            with self.assertLogs('test-folders', level='ERROR'):
                tasks.call_args_list[4].args[0]()
            list(steps.call_args.args[0])
            self.assertTrue(window.refresh_button.isEnabled())

    def testImageBurstReusesWorkersWithoutBlockingGui(self) -> None:
        started = threading.Event()
        release = threading.Event()
        ids: set[int] = set()
        done: list[int] = []
        lock = threading.Lock()

        def load() -> None:
            with lock:
                ids.add(threading.get_ident())
                if len(ids) == 4:
                    started.set()
            release.wait(3)
            self.ctx.addScheduledTask(done.append, threading.get_ident())

        try:
            for _ in range(40):
                submitImageTask(load)
            self.assertTrue(started.wait(2))
            self.ctx.addScheduledTask(done.append, 0)
            QTest.qWait(15)
            self.assertEqual(done, [0])
        finally:
            release.set()
        for _ in range(100):
            if len(done) == 41:
                break
            QTest.qWait(10)
        self.assertEqual(len(done), 41)
        self.assertEqual(len(ids), 4)
        self.assertNotIn(threading.get_ident(), ids)


if __name__ == '__main__':
    unittest.main()
