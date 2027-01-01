from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from threading import Event
from typing import cast, override
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from core.app_context import AppContext
from core.favorites import FavoritesManager
from core.models import (
    AlbumInfo,
    ArtistInfo,
    CloudFolderInfo,
    PrivilegeInfo,
    SearchSongInfo,
    SongInfo,
    SongStorable,
)
from core.netease_backend import NeteaseCloudMusicBackend
from core.playlist_import import (
    ImportPlaylist,
    ImportTrack,
    detectProvider,
    fetchPlaylist,
    playlistId,
    playlistLink,
    searchMatches,
)
from views.playlist_import_dialog import PlaylistImportDialog
from views.list_widget import SListWidget


def song(name: str, key: int, artist: str = 'Singer') -> SearchSongInfo:
    return SearchSongInfo(
        key,
        name,
        [ArtistInfo(1, artist)],
        AlbumInfo(1, 'Album', ''),
        PrivilegeInfo(0, 0, False),
        180000,
    )


def stored(key: int) -> SongStorable:
    return SongStorable(SongInfo(f'Track {key}', [], str(key), -1))


class ImportTests(unittest.TestCase):
    def test_share_messages_and_urls(self) -> None:
        spotify = '37i9dQZF1DXcBWIGoYBM5M'
        for text, provider, key in [
            (
                '【音乐】 https://space.bilibili.com/123/favlist?fid=42。',
                'bilibili',
                '42',
            ),
            ('https://www.bilibili.com/medialist/play/ml42/BVxxx', 'bilibili', '42'),
            ('https://www.bilibili.com/list/ml421', 'bilibili', '421'),
            (f'spotify:playlist:{spotify}', 'spotify', spotify),
            (f'open.spotify.com/intl-de/playlist/{spotify}?si=123', 'spotify', spotify),
            ('https://www.kugou.com/yy/special/single/123.html', 'kugou', '123'),
            ('https://www.kugou.com/songlist/gcid_ab12/?uid=10', 'kugou', 'gcid_ab12'),
            ('https://www.kuwo.cn/playlist_detail/111/', 'kuwo', '111'),
            ('https://m.kuwo.cn/newh5app/playlist_detail/23', 'kuwo', '23'),
            (
                'https://music.apple.com/cn/playlist/a/pl.u-123?l=en',
                'apple',
                'pl.u-123',
            ),
            ('https://music.163.com/#/playlist?id=22&userid=9', 'netease', '22'),
            ('https://y.qq.com/n/ryqq_v2/playlist/779', 'qq', '779'),
            ('https://www.deezer.com/us/playlist/120', 'deezer', '120'),
            (
                'https://music.youtube.com/watch?v=111&list=PL1234567890',
                'youtube',
                'PL1234567890',
            ),
        ]:
            with self.subTest(text=text):
                link = playlistLink(text)
                self.assertEqual(detectProvider(link), provider)
                self.assertEqual(playlistId(link, provider), key)

    def test_unknown_or_wrong_provider(self) -> None:
        self.assertEqual(detectProvider('https://notbilibili.com/favlist?fid=1'), '')
        self.assertEqual(playlistId('https://music.163.com/song?id=11', 'netease'), '')
        self.assertEqual(
            playlistId('https://music.163.com/playlist?id=11', 'kuwo'), '11'
        )
        self.assertEqual(playlistId('42', 'bilibili'), '42')
        self.assertEqual(
            playlistId('https://www.kugou.com/songlist/gcid_1/?uid=42', 'kugou'),
            'gcid_1',
        )

    @patch('core.playlist_import.requests.get')
    def test_short_url_paging_and_removed_videos(self, get: MagicMock) -> None:
        redirect = MagicMock(
            is_redirect=True,
            headers={'Location': 'https://space.bilibili.com/1/favlist?fid=123'},
        )
        pages = [MagicMock(), MagicMock()]
        for index, page in enumerate(pages):
            page.json.return_value = {
                'data': {
                    'info': {'title': 'Mix', 'media_count': 3},
                    'medias': [{'title': f'《Song {index}》'}],
                    'has_more': not index,
                }
            }
        pages[0].json.return_value['data']['medias'].append({'title': '已失效视频'})
        get.side_effect = [redirect, *pages]
        result = fetchPlaylist('https://b23.tv/abc', 'bilibili', Event())
        self.assertEqual([s.keywords() for s in result.tracks], ['Song 0', 'Song 1'])
        self.assertEqual(result.name, 'Mix')
        self.assertTrue(result.partial)
        self.assertIn('media_id=123&pn=2', get.call_args.args[0])
        self.assertFalse(get.call_args.kwargs['allow_redirects'])

    @patch('core.playlist_import.requests.get')
    def test_bad_redirect_and_cancel(self, get: MagicMock) -> None:
        get.return_value = MagicMock(
            is_redirect=True, headers={'Location': 'http://localhost/playlist/1'}
        )
        with self.assertRaises(ValueError):
            fetchPlaylist('https://b23.tv/abc', 'bilibili', Event())
        stop = Event()
        stop.set()
        with self.assertRaises(ValueError):
            fetchPlaylist('https://www.kuwo.cn/playlist_detail/2', 'kuwo', stop)
        get.assert_called_once()

    @patch('core.playlist_import.requests.get')
    def test_kugou_share_and_full_list(self, get: MagicMock) -> None:
        details = {
            'listinfo': {'count': 2, 'specialid': 0, 'name': 'Test'},
            'songs': [{'name': 'Singer - One'}],
        }
        url = 'https://www.kugou.com/songlist/gcid_a123/?src_cid=a123'
        get.return_value.text = 'window.$output = ' + json.dumps({'info': details})
        result = fetchPlaylist(url, 'kugou', Event())
        self.assertEqual(result.tracks, [ImportTrack('One', 'Singer')])
        self.assertTrue(result.partial)
        self.assertEqual(result.total, 2)
        details['listinfo']['specialid'] = 44
        get.return_value.text = 'window.$output = ' + json.dumps({'info': details})
        get.return_value.json.return_value = {
            'data': {
                'total': 2,
                'info': [{'filename': 'Singer - One'}, {'filename': 'Two'}],
            }
        }
        result = fetchPlaylist(url, 'kugou', Event())
        self.assertEqual(result.tracks[-1], ImportTrack('Two'))
        self.assertFalse(result.partial)
        self.assertIn('specialid=44', get.call_args.args[0])

    @patch('core.playlist_import.requests.get')
    def test_spotify_and_apple_pages(self, get: MagicMock) -> None:
        entity = {'title': 'Mix', 'trackList': [{'title': 'One', 'subtitle': 'Singer'}]}
        data = {'props': {'pageProps': {'state': {'data': {'entity': entity}}}}}
        get.return_value.text = '<script id="__NEXT_DATA__">' + json.dumps(data)
        spotify = fetchPlaylist('37i9dQZF1DXcBWIGoYBM5M', 'spotify', Event())
        get.return_value.is_redirect = False
        data = {
            'name': 'Mix',
            'numTracks': 1,
            'track': [{'name': 'One', 'byArtist': {'name': 'Singer'}}],
        }
        get.return_value.text = '<script type="application/ld+json">' + json.dumps(data)
        apple = fetchPlaylist('pl.u-123', 'apple', Event())
        self.assertEqual(spotify.tracks, [ImportTrack('One', 'Singer')])
        self.assertEqual(apple.tracks, spotify.tracks)

    @patch('core.playlist_import.requests.get')
    def test_kuwo_multiple_pages(self, get: MagicMock) -> None:
        get.return_value.json.side_effect = [
            {
                'title': 'Mix',
                'total': 2,
                'musiclist': [{'name': name, 'artist': 'Singer'}],
            }
            for name in ['One', 'Two']
        ]
        result = fetchPlaylist('22', 'kuwo', Event())
        self.assertEqual([s.title for s in result.tracks], ['One', 'Two'])
        self.assertIn('pn=1', get.call_args.args[0])

    def test_multiline_text_and_video_matching(self) -> None:
        text = playlistLink('【官方MV】Singer - One\n\n《Two》 / Cover')
        self.assertEqual(detectProvider(text), 'text')
        result = fetchPlaylist(text, 'text', Event())
        self.assertEqual([s.keywords() for s in result.tracks], ['Singer - One', 'Two'])
        with patch('core.backend._backend') as backend:
            backend.searchSong.return_value = [song('One', 2, 'Wrong'), song('One', 1)]
            choices, exact = searchMatches(result.tracks[0], 'Singer - One')
            self.assertTrue(exact)
            self.assertEqual(choices[0].id, 1)
            self.assertFalse(searchMatches(ImportTrack('One', 'Other'), 'One Other')[1])

    def test_long_netease_playlist(self) -> None:
        with (
            patch('core.netease_backend.apis.playlist.getPlaylistInfo') as info,
            patch('core.netease_backend.apis.track.getTrackDetail') as details,
            patch('core.netease_backend.ncm.getCurrentSession'),
        ):
            info.return_value = {
                'playlist': {'trackIds': [{'id': i} for i in range(1001)]}
            }
            details.side_effect = lambda ids: {'code': 200, 'songs': [{'id': ids[0]}]}
            tracks = NeteaseCloudMusicBackend().getPlaylistTracks('123')
            self.assertEqual([s.id for s in tracks], ['0', '1000'])
            self.assertEqual(details.call_count, 2)


class ImportDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = cast(QApplication, QApplication.instance()) or QApplication([])

    @override
    def setUp(self) -> None:
        self.addCleanup(patch.stopall)
        self.ctx = AppContext()
        self.ctx.app = self.app
        self.window = QWidget()
        self.window.resize(940, 700)
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.window.show()
        self.ctx.main_window = self.window
        self.backend = patch('core.backend._backend').start()
        self.backend.loggedIn.return_value = False
        self.manager = FavoritesManager()
        patch('views.playlist_import_dialog.favorites_manager', self.manager).start()
        self.save = patch.object(self.manager, '_saveAsync').start()
        self.cover = patch.object(self.manager, 'ensureFolderFirstImage').start()
        patch('views.playlist_import_dialog.InfoBar').start()
        patch('views.playlist_import_dialog.event_bus').start()
        self.fetch = patch('views.playlist_import_dialog.fetchPlaylist').start()
        self.fetch.return_value = ImportPlaylist(
            'Mix', [ImportTrack(f'Track {idx}', song=stored(idx)) for idx in [2, 1, 2]]
        )

    @override
    def tearDown(self) -> None:
        self.dialog.reject()
        QTest.qWait(130)
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def _open(self, url: str = 'https://music.163.com/playlist?id=222') -> None:
        self.dialog = PlaylistImportDialog(self.ctx, url)
        self.dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.dialog.show()
        for _ in range(150):
            QTest.qWait(20)
            if self.dialog._tracks and not self.dialog._searching:
                break

    def test_local_order_duplicates_and_name_conflict(self) -> None:
        self.manager.addFolder('Mix')
        self.save.reset_mock()
        self._open()
        self.assertEqual(self.dialog.name.text(), 'Mix (2)')
        self.assertEqual(self.dialog.destination.currentIndex(), 0)
        self.assertTrue(self.dialog.yesButton.isEnabled())
        self.dialog.yesButton.click()
        self.assertEqual([s.id for s in self.manager.folders[-1].songs], ['2', '1'])
        self.save.assert_called_once()
        self.cover.assert_called_once()
        self.backend.editPlaylist.assert_not_called()

    def test_cloud_skip_existing_and_subscribed(self) -> None:
        self.backend.loggedIn.return_value = True
        self.backend.getUserPlaylists.return_value = [
            CloudFolderInfo('Saved', '', '7', subscribed=True),
            CloudFolderInfo('Owned', '', '8'),
        ]
        self.backend.getPlaylistTracks.return_value = [stored(1)]
        self._open()
        QTest.qWait(100)
        self.assertEqual(self.dialog.destination.count(), 2)
        self.dialog.destination.setCurrentIndex(1)
        self.dialog.yesButton.click()
        QTest.qWait(180)
        self.backend.editPlaylist.assert_called_once_with('add', ['2'], '8')
        self.assertFalse(self.manager.folders)

    def test_bilibili_auto_search_correct_and_skip(self) -> None:
        self.fetch.return_value = ImportPlaylist(
            'Mix', [ImportTrack('【MV】《One》'), ImportTrack('Unknown')]
        )
        self.backend.searchSong.side_effect = [
            [song('One', 1), song('One', 2, 'Cover')],
            [],
            [song('Two', 3)],
        ]
        self._open('https://space.bilibili.com/1/favlist?fid=123')
        self.assertEqual(self.backend.searchSong.call_args_list[0].args[0], 'One')
        self.assertEqual(self.dialog._checked, {0})
        self.dialog.candidates.setCurrentIndex(2)
        self.dialog.candidates.activated.emit(2)
        self.assertEqual(self.dialog._tracks[0].song.id, '2')
        self.assertIsInstance(self.dialog.lst, SListWidget)
        self.dialog.lst.item(0).setCheckState(Qt.CheckState.Unchecked)
        self.dialog.lst.setCurrentRow(1)
        self.dialog.query.setText('Two')
        self.dialog.search.click()
        QTest.qWait(150)
        self.assertEqual(self.dialog._checked, {1})
        self.dialog.yesButton.click()
        self.assertEqual([s.id for s in self.manager.folders[0].songs], ['3'])

    def test_manual_correction_ignores_late_results_and_cancel(self) -> None:
        self._open()
        first = self.dialog._stop
        self.dialog.source.setCurrentIndex(self.dialog.source.findData('kuwo'))
        QTest.qWait(150)
        self.assertTrue(first.is_set())
        self.assertEqual(self.fetch.call_args.args[1], 'kuwo')
        self.dialog._loaded(first, ImportPlaylist('Old', [ImportTrack('old')]))
        self.assertEqual(self.dialog.name.text(), 'Mix')
        self.dialog.cancelButton.click()
        self.assertTrue(self.dialog._stop.is_set())
        self.save.assert_not_called()
        self.backend.editPlaylist.assert_not_called()

    def test_pause_and_resume_preserves_manual_selection(self) -> None:
        self.fetch.return_value = ImportPlaylist(
            'Mix', [ImportTrack('One'), ImportTrack('Two'), ImportTrack('Three')]
        )
        self.backend.searchSong.side_effect = lambda query, limit: [song(query, 1)]
        self.dialog = PlaylistImportDialog(
            self.ctx, 'https://space.bilibili.com/1/favlist?fid=123'
        )
        for _ in range(100):
            QTest.qWait(10)
            if self.dialog._choices:
                break
        self.dialog.retry.click()
        self.assertFalse(self.dialog._searching)
        self.dialog.lst.item(0).setCheckState(Qt.CheckState.Unchecked)
        self.dialog.retry.click()
        for _ in range(100):
            QTest.qWait(10)
            if not self.dialog._searching:
                break
        self.assertEqual(self.dialog._checked, {1, 2})
        self.assertEqual(len(self.dialog._choices), 3)
        self.assertEqual(
            [call.args[0] for call in self.backend.searchSong.call_args_list].count(
                'One'
            ),
            1,
        )

    def test_cloud_failure_does_not_report_success_or_fall_back_to_local(self) -> None:
        self.backend.loggedIn.return_value = True
        self.backend.getUserPlaylists.return_value = [CloudFolderInfo('Owned', '', '8')]
        self.backend.getPlaylistTracks.return_value = []
        self.backend.editPlaylist.return_value = False
        self._open()
        QTest.qWait(100)
        self.dialog.destination.setCurrentIndex(1)
        self.dialog.yesButton.click()
        QTest.qWait(180)
        self.assertTrue(self.dialog.isVisible())
        self.assertTrue(self.dialog.yesButton.isEnabled())
        self.backend.editPlaylist.assert_called_once_with('add', ['1', '2'], '8')
        self.save.assert_not_called()


if __name__ == '__main__':
    unittest.main()
