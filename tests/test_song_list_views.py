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

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QImage, QPixmap, QPixmapCache
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from core.app_context import AppContext
from core.favorites import favorites_manager
from core.image import encodePng, submitImageTask
from core.models import (
    AlbumInfo,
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
from views.comments_page import CommentCard, CommentsPage
from views.favorites_page import FavoritesPage
from views.folder_card import SearchCloudFolderCard
from views.main_window import MainWindow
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

    def testSongCoverDoesNotUseAnOpenGLWidget(self) -> None:
        card = _SongCardItem(self.songs[0], lazy=True)
        self.preparePage(card)
        card.show()
        pixmap = QPixmap(50, 50)
        pixmap.fill(Qt.GlobalColor.red)
        card.img_label.setPixmap(pixmap)
        QTest.qWait(30)
        self.assertEqual(len(card.img_label.findChildren(QOpenGLWidget)), 0)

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
