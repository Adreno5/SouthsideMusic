from __future__ import annotations

import sys
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from typing import Any, override
from unittest.mock import Mock, patch

import numpy as np
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core.config import cfg
from core.audio.decoder import AudioDecodeError, PreparedAudioBuffer
from core.audio_decode import FileAudioSegment
from core.crossfade import CrossFadeInfo
from core.models import ArtistInfo, SongInfo, SongStorable
from core.pcm_buffer import PcmBuffer
from core.playing_manager import AudioSegment_, PlayingManager, PlaySelection
from services.events import Events


class PreloadRaceTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.addCleanup(patch.stopall)
        self.app = QApplication.instance() or QApplication([])
        patch.object(cfg, 'enable_crossfade', True).start()
        patch.object(cfg, 'whisper_enabled', False).start()
        patch.object(cfg, 'play_method', 'Repeat list').start()
        self.manager = PlayingManager(None)
        self.addCleanup(self.manager._crossfade_debounce_timer.stop)
        self.addCleanup(self.manager._ft_worker.shutdown)
        self.addCleanup(self.manager._whisper_executor.shutdown)
        self.tasks: Queue[tuple[Callable[..., None], tuple[Any, ...]]] = Queue()
        self.manager.ctx = SimpleNamespace(
            player=None,
            main_window=None,
            lock=None,
            favs=[],
            setting_page=None,
            addScheduledTask=lambda fn, *args: self.tasks.put((fn, args)),
        )
        self.song = self._song('1')
        self.next_song = self._song('2')
        self.manager.playlist = [self.song, self.next_song]
        self.manager.current_index = 0
        self.manager.current_song = self.song
        self.audio = AudioSegment_.silent(duration=1000, frame_rate=8000)
        self.manager.current_song_audio = self.audio
        self.crossfade = CrossFadeInfo(
            0.5, 0.5, 0.5, 8000, 2, np.zeros((4000, 2), dtype=np.float32)
        )
        self.manager._computeCrossfadeInfoInWorker = Mock(return_value=self.crossfade)
        self.manager._computeLoudnessGain = Mock(return_value=0.5)
        self.queued: list[PlaySelection] = []
        self.manager._queuePreloadedSong = self.queued.append
        patch.object(SongStorable, 'getMusicPath', return_value='local.flac').start()
        patch.object(
            self.manager, '_storable_asset_missing', return_value=(False, False)
        ).start()
        self.cached = patch(
            'core.playing_manager.getCachedAudio', return_value=self.audio
        ).start()
        patch('core.playing_manager.scheduleFavoritesSave').start()
        self.workers: list[threading.Thread] = []
        self.errors: list[Exception] = []
        self.ready = threading.Event()
        self.resume = threading.Event()
        thread_type = threading.Thread

        def createThread(target: Callable[[], None], daemon: bool) -> threading.Thread:
            def run() -> None:
                try:
                    target()
                except Exception as error:
                    self.errors.append(error)

            worker = thread_type(target=run, daemon=daemon)
            self.workers.append(worker)
            return worker

        patch('core.playing_manager.threading.Thread', createThread).start()
        self.addCleanup(self._finishWorkers)

    def _song(self, song_id: str) -> SongStorable:
        song = SongStorable(
            SongInfo(
                name='Test song',
                artists=[ArtistInfo(id=1, name='Singer')],
                id=song_id,
                privilege=0,
                duration=1000,
            )
        )
        song.content_cache_hash = song_id
        return song

    def _joinWorkers(self) -> None:
        for worker in self.workers:
            worker.join(timeout=5)
            self.assertFalse(worker.is_alive(), 'Preload worker did not finish')
        self.assertEqual(self.errors, [], 'Preload raised an unhandled exception')

    def _finishWorkers(self) -> None:
        self.resume.set()
        for worker in self.workers:
            worker.join(timeout=5)

    def _applyTasks(self) -> None:
        while not self.tasks.empty():
            fn, args = self.tasks.get_nowait()
            fn(*args)

    def _blockedGain(self, target_lufs: float, audio: AudioSegment_) -> float:
        self.ready.set()
        if not self.resume.wait(timeout=5):
            raise TimeoutError('Loudness calculation was not released')
        return 0.5

    def testLocalPlaybackPublishesOnceBeforeDecodeFinishes(self) -> None:
        manager = self.manager
        manager.ctx.main_window = SimpleNamespace(_loading_song=0)
        manager.ctx.player = Mock(mix_rate=None, is_paused=False)
        manager.ctx.player.getLength.return_value = 1.0
        manager._startLyricSong = Mock()
        manager._finishPlaybackLoad = Mock()
        manager._loadPlaybackImageAsync = Mock()
        manager._compute_gain_async = Mock()
        self.cached.return_value = None
        samples = PcmBuffer.fromSamples(np.ones((1200, 2), dtype=np.float32))
        track = PreparedAudioBuffer(samples, 8000, 2)

        def decode(
            path: Path,
            rate: int | None,
            progress: Callable[[PreparedAudioBuffer], bool],
        ) -> PreparedAudioBuffer:
            self.assertEqual(manager.ctx.main_window._loading_song, 1)
            self.assertTrue(progress(track))
            manager.ctx.player.startPrepared.assert_called_once()
            manager._finishPlaybackLoad.assert_not_called()
            self._applyTasks()
            manager._finishPlaybackLoad.assert_called_once()
            self.assertIsNone(manager.current_song_audio)
            samples.append(np.zeros((6800, 2), dtype=np.float32))
            return track

        def run(
            fn: Callable[[], None], args: tuple, parent: Any, done: Callable[[], None]
        ) -> None:
            fn()
            self._applyTasks()
            done()

        with (
            patch('core.playing_manager.event_bus.emit'),
            patch('core.playing_manager.asyncTask', side_effect=run),
            patch('core.playing_manager.decodeTrack', side_effect=decode),
        ):
            manager.playSongAtIndex(1)
        manager._finishPlaybackLoad.assert_called_once()
        manager.ctx.player.finishGrowingStream.assert_called_once()
        self.assertIs(manager.current_song_audio.prepared_pcm, samples)
        manager._compute_gain_async.assert_called_once()
        self.assertEqual(manager.ctx.main_window._loading_song, 0)

    def testSupersededPlaybackLeavesCleanupBlockedUntilNewDecodeCompletes(self) -> None:
        manager = self.manager
        manager.ctx.main_window = SimpleNamespace(_loading_song=0)
        manager.ctx.player = Mock(mix_rate=None)
        manager._startLyricSong = Mock()
        with (
            patch('core.playing_manager.event_bus.emit'),
            patch('core.playing_manager.asyncTask') as run,
        ):
            manager.playSongAtIndex(1)
            manager.playSongAtIndex(0)
            manager._play_seq += 1
            first, second = run.call_args_list
            first.args[-1]()
            self.assertTrue(manager.ctx.main_window._loading_song)
            second.args[-1]()
            self.assertFalse(manager.ctx.main_window._loading_song)

    def testDecodeFailureAfterPublishingDoesNotReplacePlayingBuffer(self) -> None:
        self.cached.return_value = None

        def fail(
            path: Path,
            rate: int | None,
            progress: Callable[[PreparedAudioBuffer], bool],
        ) -> None:
            samples = PcmBuffer.fromSamples(np.ones((1200, 2), dtype=np.float32))
            progress(PreparedAudioBuffer(samples, 8000, 2))
            raise AudioDecodeError('invalid tail')

        with (
            patch('core.playing_manager.decodeTrack', side_effect=fail),
            patch('core.playing_manager.decodeAudioWithSidecar') as fallback,
            self.assertRaises(AudioDecodeError),
        ):
            self.manager._loadStorableAudio(
                self.song, Path('tone.flac'), lambda _: True
            )
        fallback.assert_not_called()

    def testResumeSchedulesOnlyOnePreload(self) -> None:
        self.manager.ctx.player = Mock()
        self.manager.preloadNextSong = Mock()
        self.manager._onPlayStateChanged(False)
        self.manager.preloadNextSong.assert_not_called()
        self.manager._onPlayStateChanged(True)
        self.manager._onPlayStateChanged(True)
        self.manager.preloadNextSong.assert_called_once()

    def testGrowingTrackReportsDurationSeparatelyFromLoadedTime(self) -> None:
        self.manager.total_length = 180.0
        self.manager.ctx.player = SimpleNamespace(
            _growing_file_path=Path('stream.part'),
            getLength=lambda: 0.1,
            getLoadedTime=lambda: 0.1,
        )
        self.assertEqual(self.manager.getDisplayLength(), 180.0)
        self.assertEqual(self.manager.getDisplayLoadedTime(), 0.1)

    def testCoverDownloadCannotRestartItselfOrPublishToNewTrack(self) -> None:
        manager = self.manager
        manager._downloadStorableMissingAssets = Mock()
        manager._loadPlaybackImage = Mock()
        with (
            patch.object(SongStorable, 'imageCached', return_value=False),
            patch('core.playing_manager.asyncTask') as load,
        ):
            manager._loadPlaybackImageAsync(self.song, manager._play_seq)
            done = manager._downloadStorableMissingAssets.call_args.args[-1]
            manager._play_seq += 1
            done(True)
            manager._downloadStorableMissingAssets.assert_called_once()
            load.assert_not_called()

    def testMissingCoverCompletesLoadingForCurrentTrackOnly(self) -> None:
        manager = self.manager
        manager._downloadStorableMissingAssets = Mock()
        with (
            patch.object(SongStorable, 'imageCached', return_value=False),
            patch('core.playing_manager.event_bus.emit') as emit,
        ):
            manager._loadPlaybackImageAsync(self.song, manager._play_seq)
            done = manager._downloadStorableMissingAssets.call_args.args[-1]
            done(False)
            emit.assert_called_once_with(Events.PLAYBACK_IMAGE_LOADED, self.song, b'')
            manager._play_seq += 1
            done(False)
            emit.assert_called_once()

    def testCancelDuringLoudnessDoesNotRaiseOrPublishStaleAudio(self) -> None:
        self.manager._computeLoudnessGain.side_effect = self._blockedGain
        self.manager.preloadNextSong()
        self.assertTrue(self.ready.wait(timeout=5))
        self.manager.clearPreload()
        self.resume.set()
        self._joinWorkers()
        self._applyTasks()
        self.assertIsNone(self.manager.next_song_audio)
        self.assertIsNone(self.manager.next_song_gain)
        self.assertIsNone(self.manager.crossfade_info)
        self.assertIsNone(self.manager._next_song_buffer)
        self.assertFalse(self.manager.preloaded)
        self.assertEqual(self.queued, [])

    def testSuccessfulPreloadPublishesCompleteStateOnMainThread(self) -> None:
        self.manager.preloadNextSong()
        self._joinWorkers()
        self.assertIsNone(self.manager.next_song_audio)
        self.assertIsNone(self.manager.next_song_gain)
        self.assertIsNone(self.manager.crossfade_info)
        self.assertIsNone(self.manager._next_song_buffer)
        self.assertFalse(self.manager.preloaded)
        self._applyTasks()
        self.assertIs(self.manager.next_song_audio, self.audio)
        self.assertEqual(self.manager.next_song_gain, 0.5)
        self.assertIs(self.manager.crossfade_info, self.crossfade)
        self.assertEqual(self.manager._next_song_buffer.samples.shape, (8000, 1))
        self.assertEqual(self.manager.next_song_selection.song, self.next_song)
        self.assertTrue(self.manager.preloaded)
        self.assertEqual(self.queued, [self.manager.next_song_selection])

    def testCancelledCompletedPreloadIsNotApplied(self) -> None:
        self.manager.preloadNextSong()
        self._joinWorkers()
        self.manager.clearPreload()
        self._applyTasks()
        self.assertIsNone(self.manager.next_song_audio)
        self.assertIsNone(self.manager.next_song_gain)
        self.assertIsNone(self.manager._next_song_buffer)
        self.assertEqual(self.queued, [])

    def testManualNextUsesAlreadyPreparedSelection(self) -> None:
        self.manager.preloadNextSong()
        self._joinWorkers()
        self._applyTasks()
        self.manager.playStorable = Mock()
        self.manager.playNext(True)
        self.assertEqual(self.manager.current_index, 1)
        self.manager.playStorable.assert_called_once_with(
            self.next_song, preloaded_audio=self.audio
        )

    def testManualNextSkipsRepeatOnePreload(self) -> None:
        cfg.play_method = 'Repeat one'
        self.manager.preloadNextSong()
        self._joinWorkers()
        self._applyTasks()
        self.manager.playStorable = Mock()
        self.manager.playNext(True)
        self.assertEqual(self.manager.current_index, 1)
        self.manager.playStorable.assert_called_once_with(self.next_song)

    def testCurrentAudioArrivingDuringLoudnessIsUsedForCrossfade(self) -> None:
        self.manager.current_song_audio = None
        self.manager._computeLoudnessGain.side_effect = self._blockedGain
        self.manager.preloadNextSong()
        self.assertTrue(self.ready.wait(timeout=5))
        self.manager.current_song_audio = self.audio
        self.resume.set()
        self._joinWorkers()
        self._applyTasks()
        self.assertIs(self.manager.crossfade_info, self.crossfade)

    def _finishStreamBeforePublishingPreload(self) -> None:
        self.manager.ctx.player = SimpleNamespace(
            sample_rate=8000, loudness_gain=0.75, getLength=lambda: 41.0
        )
        self.manager.current_song_audio = None
        self.manager.preloadNextSong()
        self._joinWorkers()
        samples = PcmBuffer.fromSamples(np.full((8000, 2), 0.25, np.float32))
        self.manager.current_song_audio = FileAudioSegment(
            samples, len(samples), 4, 8000, 2
        )
        fn, args = self.tasks.get_nowait()
        fn(*args)
        self._joinWorkers()

    def testStreamCompletedAfterPreloadAnalysisUsesActualTail(self) -> None:
        self._finishStreamBeforePublishingPreload()
        self.assertEqual(self.queued, [])
        self._applyTasks()
        self.assertIs(self.manager.crossfade_info, self.crossfade)
        self.assertEqual(self.queued, [self.manager.next_song_selection])
        analyze = self.manager._computeCrossfadeInfoInWorker
        analyze.assert_called_once()
        tail = analyze.call_args.args[0]
        self.assertEqual(tail.frame_rate, 8000)
        self.assertEqual(tail.channels, 2)
        np.testing.assert_array_equal(np.frombuffer(tail.raw_data, '<i4'), 2**29)
        self.assertEqual(analyze.call_args.args[-4:], (41.0, 0.75, 0.5, 8000))

    def testPreloadWaitsForActiveStreamTailBeforeQueueing(self) -> None:
        player = SimpleNamespace(
            sample_rate=8000,
            loudness_gain=0.75,
            getLength=lambda: 41.0,
            _growing_file_path='stream.part',
        )
        self.manager.ctx.player = player
        self.manager.current_song_audio = None
        self.manager.preloadNextSong()
        self._joinWorkers()
        fn, args = self.tasks.get_nowait()
        fn(*args)
        self.assertEqual(self.queued, [])
        self.manager.current_song_audio = self.audio
        player._growing_file_path = None
        self.manager._queueStreamCrossfade(self.manager.next_song_selection)
        self._joinWorkers()
        self._applyTasks()
        self.assertIs(self.manager.crossfade_info, self.crossfade)
        self.assertEqual(self.queued, [self.manager.next_song_selection])

    def testMissingStreamTailStillQueuesNextSong(self) -> None:
        self.manager.current_song_audio = None
        self.manager.ctx.player = SimpleNamespace(
            sample_rate=8000,
            loudness_gain=0.75,
            getLength=lambda: 41.0,
            _growing_file_path=None,
        )
        self.manager.next_song_audio = self.audio
        self.manager.next_song_selection = self.manager.getNextSelection(
            self.manager.play_mode, reserve=False
        )
        self.manager._queueStreamCrossfade(self.manager.next_song_selection)
        self.assertEqual(self.queued, [self.manager.next_song_selection])
        self.manager._computeCrossfadeInfoInWorker.assert_not_called()

    def testCancelledStreamCrossfadeIsDiscarded(self) -> None:
        self._finishStreamBeforePublishingPreload()
        self.manager.clearPreload()
        self._applyTasks()
        self.assertIsNone(self.manager.crossfade_info)
        self.assertEqual(self.queued, [])

    def testDisabledStreamCrossfadeQueuesWithoutAnalysis(self) -> None:
        with patch.object(cfg, 'enable_crossfade', False):
            self._finishStreamBeforePublishingPreload()
            self._applyTasks()
        self.manager._computeCrossfadeInfoInWorker.assert_not_called()
        self.assertEqual(self.queued, [self.manager.next_song_selection])

    def testStreamAnalysisFailureStillQueuesNextSong(self) -> None:
        self.manager._computeCrossfadeInfoInWorker.side_effect = ValueError('bad PCM')
        with self.assertLogs('core.playing_manager', level='ERROR'):
            self._finishStreamBeforePublishingPreload()
        self._applyTasks()
        self.assertIsNone(self.manager.crossfade_info)
        self.assertEqual(self.queued, [self.manager.next_song_selection])

    def testNewerPreloadReplacesOlderResultForSameSelection(self) -> None:
        self.manager.preloadNextSong()
        self._joinWorkers()
        newer_audio = AudioSegment_.silent(duration=2000, frame_rate=8000)
        self.cached.return_value = newer_audio
        self.manager.preloadNextSong()
        self._joinWorkers()
        self._applyTasks()
        self.assertIs(self.manager.next_song_audio, newer_audio)
        self.assertEqual(self.manager._next_song_buffer.samples.shape, (16000, 1))
        self.assertEqual(self.queued, [self.manager.next_song_selection])

    def testDownloadedAudioStillCompletesPreload(self) -> None:
        with (
            patch.object(
                self.manager, '_storable_asset_missing', return_value=(True, True)
            ),
            patch.object(self.manager, '_downloadStorableMissingAssets') as download,
        ):
            self.manager.preloadNextSong()
            self.assertEqual(self.manager._preload_download_song_id, '2')
            self.assertEqual(self.workers, [])
            download.call_args.args[3](True)
            self._joinWorkers()
            self._applyTasks()
        self.assertIs(self.manager.next_song_audio, self.audio)
        self.assertEqual(self.manager.next_song_gain, 0.5)
        self.assertIsNone(self.manager._preload_download_song_id)
        self.assertTrue(self.manager.preloaded)
        self.assertEqual(self.queued, [self.manager.next_song_selection])

    def testCacheWriteFinishingAfterCancellationCannotPublish(self) -> None:
        gui = threading.get_ident()

        def save(data: bytes, directory: str) -> str:
            self.assertNotEqual(threading.get_ident(), gui)
            self.ready.set()
            self.assertTrue(self.resume.wait(5))
            return 'new-hash'

        def runTask(
            fn: Callable, args: tuple, parent: Any, done: Callable[[], None]
        ) -> None:
            def prepare() -> None:
                fn(*args)
                self.tasks.put((done, ()))

            threading.Thread(target=prepare, daemon=True).start()

        with (
            patch('core.playing_manager.getBackend') as backend,
            patch('core.playing_manager.event_bus.emit'),
            patch('core.playing_manager.asyncTask', side_effect=runTask),
            patch('core.playing_manager.downloadBytes', return_value=b'audio'),
            patch('core.playing_manager.storeCacheFile', side_effect=save),
            patch.object(self.next_song, 'applyCacheHashes') as publish,
        ):
            backend.return_value.getTrackAudio.return_value.url = 'offline'
            for change in ('quality', 'song', 'cancel', 'none'):
                self.ready.clear()
                self.resume.clear()
                finished = Mock()
                self.manager._downloadStorableMissingAssets(
                    self.next_song,
                    False,
                    True,
                    finished,
                    preload_seq=self.manager._preload_download_seq,
                )
                self.assertTrue(self.ready.wait(3))
                if change == 'quality':
                    self.manager._request_br += 1
                elif change == 'song':
                    self.manager._play_seq += 1
                elif change == 'cancel':
                    self.manager.clearPreload()
                self.resume.set()
                self._joinWorkers()
                publish.assert_not_called()
                self._applyTasks()
                finished.assert_called_once_with(change == 'none')
                if change == 'none':
                    publish.assert_called_once_with('', 'new-hash')
                else:
                    publish.assert_not_called()

    def testCancelledDownloadCannotStartPreloadOrClearNewDownload(self) -> None:
        with (
            patch.object(
                self.manager, '_storable_asset_missing', return_value=(True, True)
            ),
            patch.object(self.manager, '_downloadStorableMissingAssets') as download,
        ):
            self.manager.preloadNextSong()
            self.manager.clearPreload()
            self.manager._preload_download_song_id = '3'
            for success in (True, False):
                download.call_args.args[3](success)
                self.assertEqual(self.manager._preload_download_song_id, '3')
        self.assertEqual(self.workers, [])
        self.assertIsNone(self.manager.next_song_audio)
        self.assertEqual(self.queued, [])

    def testStaleDecodeFailureDoesNotClearNewerPreload(self) -> None:
        self.cached.return_value = None

        def failDecode(*args: Any) -> AudioSegment_:
            self.ready.set()
            if not self.resume.wait(timeout=5):
                raise TimeoutError('Audio decode was not released')
            raise ValueError('Invalid cached audio')

        with patch('core.playing_manager.decodeAudioWithSidecar', failDecode):
            self.manager.preloadNextSong()
            self.assertTrue(self.ready.wait(timeout=5))
            self.manager.clearPreload()
            self.manager.next_song_audio = self.audio
            self.manager.next_song_gain = 0.75
            self.manager.crossfade_info = self.crossfade
            self.resume.set()
            self._joinWorkers()
            self._applyTasks()
        self.assertIs(self.manager.next_song_audio, self.audio)
        self.assertEqual(self.manager.next_song_gain, 0.75)
        self.assertIs(self.manager.crossfade_info, self.crossfade)
        self.assertEqual(self.next_song.content_cache_hash, '2')
        self.assertEqual(self.queued, [])


if __name__ == '__main__':
    unittest.main()
