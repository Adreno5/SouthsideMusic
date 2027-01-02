from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from requests.exceptions import SSLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from ncm import apis

from core.models import ArtistInfo, SongInfo, SongStorable
from core.netease_backend import NeteaseCloudMusicBackend
from core.playing_manager import PlayingManager


class PlayLogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.sent: list[dict] = []
        self._original = apis.user.setWeblog

        def fakeSetWeblog(log: dict) -> dict:
            self.sent.append(log)
            return {}

        apis.user.setWeblog = fakeSetWeblog
        self.backend = NeteaseCloudMusicBackend()
        self.song = SongStorable(
            SongInfo(
                name='Test Song',
                artists=[ArtistInfo(id=1, name='Artist')],
                id='347230',
                privilege=0,
                duration=215000,
            )
        )

    def tearDown(self) -> None:
        apis.user.setWeblog = self._original

    def testRecordPlaySendsPlv(self) -> None:
        self.backend.recordPlay(self.song)
        self.assertEqual(len(self.sent), 1)
        log = self.sent[0]
        self.assertEqual(log['action'], '_plv')
        self.assertEqual(log['json']['id'], 347230)
        self.assertEqual(log['json']['type'], 'song')
        self.assertEqual(log['json']['resource_time'], 215)
        self.assertNotIn('time', log['json'])
        self.assertNotIn('mainsiteWeb', log['json'])

    def testRecordPlayedSendsPld(self) -> None:
        self.backend.recordPlayed(self.song, 42.7)
        self.assertEqual(len(self.sent), 1)
        log = self.sent[0]
        self.assertEqual(log['action'], '_pld')
        self.assertEqual(log['json']['id'], 347230)
        self.assertEqual(log['json']['time'], 42)
        self.assertEqual(log['json']['realtime'], 42)
        self.assertEqual(log['json']['end'], 'playend')
        self.assertEqual(log['json']['resource_time'], 215)

    def testPlaybackContinuesWhenRemotePlayLogFails(self) -> None:
        manager = PlayingManager(None)
        self.addCleanup(manager.shutdownWorkers)
        manager.current_song = self.song
        manager._play_seq = 1
        manager.playlist = [self.song]
        manager.current_index = 0
        previous = SimpleNamespace(id='previous', incrementCount=Mock())
        manager._last_storable = previous
        manager._play_storable_time = time.time() - 60
        manager._show_original_lyrics = Mock()
        manager._loadPlaybackImageAsync = Mock()
        manager._compute_gain_async = Mock()
        manager._download_update_lyrics = Mock()
        backend = Mock()
        backend.recordPlayed.side_effect = SSLError('connection closed')
        backend.recordPlay.side_effect = SSLError('connection closed')
        tasks = []

        with (
            patch(
                'core.playing_manager.asyncTask',
                side_effect=lambda fn, *args: tasks.append(fn),
            ),
            patch('core.playing_manager.getBackend', return_value=backend),
            patch('core.playing_manager.event_bus.emit'),
            self.assertLogs('core.playing_manager', level='ERROR') as logs,
        ):
            manager._finishPlaybackLoad(self.song, 1, False, False)
            self.assertEqual(len(tasks), 1)
            self.assertIs(manager._last_storable, self.song)
            self.assertGreater(manager._play_storable_time, time.time() - 1)
            next_song = Mock()
            manager._last_storable = next_song
            tasks[0]()

        self.assertEqual(len(logs.records), 2)
        backend.recordPlayed.assert_called_once()
        self.assertIs(backend.recordPlayed.call_args.args[0], previous)
        backend.recordPlay.assert_called_once_with(self.song)
        previous.incrementCount.assert_called_once_with(1)
        self.assertIs(manager._last_storable, next_song)


if __name__ == '__main__':
    unittest.main()
