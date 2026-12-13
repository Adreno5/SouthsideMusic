from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core.api_server import ApiServer
from core.http_backend import ApiError, HttpBackend
from core.models import MusicServiceBackend, SongStorable
from harness.api_fake import FakeBackend, makeSong


class HttpBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = FakeBackend()
        self.server = ApiServer(self.backend)
        self.server.start()
        self.client = HttpBackend(self.server.url, self.server.token)

    def tearDown(self) -> None:
        self.server.stop()

    def testIsMusicServiceBackend(self) -> None:
        self.assertIsInstance(self.client, MusicServiceBackend)

    def testForwardsEveryInterfaceMethod(self) -> None:
        song = makeSong()
        cases: list[tuple[str, tuple[object, ...]]] = [
            ('getCurrentLoginStatus', ()),
            ('writeLoginInfo', ({'code': 200},)),
            ('currentSessionIsAnonymous', ()),
            ('loadSession', ('session',)),
            ('dumpSession', ()),
            ('setRandomDeviceId', ()),
            ('getSessionBindings', ()),
            ('refreshSessionIfNeeded', (60,)),
            ('getAccountInfo', ()),
            ('logout', ()),
            ('createLoginQRCode', ()),
            ('checkLoginQRCode', ('key',)),
            ('sendCellphoneVerificationCode', ('13800000000', 86)),
            ('verifyCellphoneVerificationCode', ('13800000000', '1234', 86)),
            ('loginViaCellphone', ('13800000000', '1234', 86)),
            ('loginViaCookie', ('cookie',)),
            ('searchSong', ('query', 10, 20)),
            ('searchPlaylist', ('query', 10, 20)),
            ('getTrackDetail', ('123',)),
            ('getTrackAudio', ('123', 320000)),
            ('getTrackLyrics', ('123',)),
            ('getPublicTrackLyrics', ('123',)),
            ('userPrivilegeLevel', ()),
            ('getUserPlaylists', ()),
            ('loggedIn', ()),
            ('createPlaylist', ('name',)),
            ('removePlaylist', ('42',)),
            ('editPlaylist', ('add', ['1', '2'], '42')),
            ('getPlaylistTracks', ('42',)),
            ('getUserVipType', ()),
            ('getDailyRecommendSongs', ()),
            ('getDailyRecommendFolders', ()),
            ('getLikedPlaylist', ()),
            ('getHeartModeSongs', ('1', '2', '3', 5)),
            ('getPersonalFMSongs', ()),
            ('getPrivateRadarSongs', ()),
            ('getSimilarFMSongs', ()),
            ('recordPlayed', (song, 12.5)),
            ('recordPlay', (song,)),
            ('getComments', ('123', 2, 20, 'hot', '40')),
            ('addComment', ('123', 'hello')),
            ('getSongQualityPrivilege', ('123',)),
        ]
        self.assertEqual(
            {case[0] for case in cases},
            set(MusicServiceBackend.__abstractmethods__),
        )
        for method, args in cases:
            with self.subTest(method=method):
                self.backend.calls.clear()
                result = getattr(self.client, method)(*args)
                self.assertEqual(self.backend.calls, [(method, args, {})])
                expected = self.backend.responses[method]
                if isinstance(expected, SongStorable):
                    self.assertIsInstance(result, SongStorable)
                    self.assertEqual(result.id, expected.id)
                    self.assertEqual(result.name, expected.name)
                    self.assertEqual(result.image_cache_hash, 'image-hash')
                else:
                    self.assertEqual(result, expected)

    def testDefaultArguments(self) -> None:
        cases: list[tuple[str, tuple[object, ...], tuple[object, ...]]] = [
            ('searchSong', ('query',), ('query', 0, 30)),
            ('searchPlaylist', ('query',), ('query', 0, 30)),
            ('getTrackAudio', ('1',), ('1', 999000)),
            ('refreshSessionIfNeeded', (), (300,)),
            ('sendCellphoneVerificationCode', ('1',), ('1', 86)),
            ('verifyCellphoneVerificationCode', ('1', '2'), ('1', '2', 86)),
            ('loginViaCellphone', ('1', '2'), ('1', '2', 86)),
            ('getHeartModeSongs', ('1', '2'), ('1', '2', None, 20)),
            ('getComments', ('1',), ('1', 1, 20, 'time', '-1')),
        ]
        for method, args, expected in cases:
            with self.subTest(method=method):
                self.backend.calls.clear()
                getattr(self.client, method)(*args)
                self.assertEqual(self.backend.calls, [(method, expected, {})])

    def testWrongTokenRaisesApiError(self) -> None:
        client = HttpBackend(self.server.url, 'wrong-token')
        with self.assertRaises(ApiError):
            client.loggedIn()

    def testBackendFailureRaisesApiError(self) -> None:
        self.backend.failures['searchSong'] = ValueError('boom')
        with self.assertRaises(ApiError) as raised:
            self.client.searchSong('query')
        self.assertIn('ValueError', str(raised.exception))
        self.assertIn('boom', str(raised.exception))

    def testUnreachableServerRaisesApiError(self) -> None:
        server = ApiServer(FakeBackend())
        server.start()
        client = HttpBackend(server.url, server.token)
        server.stop()
        with self.assertRaises(ApiError):
            client.loggedIn()


if __name__ == '__main__':
    unittest.main()
