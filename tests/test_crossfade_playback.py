from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import numpy as np
from requests.exceptions import ReadTimeout, RequestException

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from PySide6.QtWidgets import QApplication

from core.audio_player import (
    AudioPlayer,
    DevicesInfo,
    PreparedAudioBuffer,
)
from core.playing_manager import (
    AudioSegment_,
    PlayingManager,
    PlaySelection,
)
from services.events import Events


class OutputStream:
    def __init__(self, **settings: Any) -> None:
        self.active = False
        self.closed = False

    def start(self) -> None:
        self.active = True

    def stop(self) -> None:
        self.active = False

    def abort(self) -> None:
        self.active = False

    def close(self) -> None:
        self.closed = True


def checkQualitySync(result: int | RequestException, stale: bool = False) -> None:
    tasks: list[Callable[[], None]] = []

    def deferTask(fn: Callable[[], None], *args: Any) -> None:
        tasks.append(fn)

    with (
        patch('core.audio_player.sd.OutputStream', OutputStream),
        patch('core.playing_manager.asyncTask', deferTask),
        patch('core.playing_manager.getBackend') as backend,
        patch('core.playing_manager.event_bus.emit') as emit,
    ):
        lookup = backend.return_value.getSongQualityPrivilege
        if isinstance(result, RequestException):
            lookup.side_effect = result
        else:
            lookup.return_value.max_br = result
        player = AudioPlayer(devices=[DevicesInfo('Test', 0)])
        player._startProducer = lambda: None
        manager = PlayingManager(None)
        manager.ctx = SimpleNamespace(
            player=player,
            config=SimpleNamespace(target_request_br=3200000),
            main_window=None,
            setting_page=None,
        )
        manager._loadPlaybackImage = Mock()
        manager._show_original_lyrics = Mock()
        manager._startLyricSong = Mock()
        manager.refreshLyricPreview = Mock()
        manager._compute_gain_async = Mock()
        manager._queueBeatThis = Mock()
        manager._download_update_lyrics = Mock()
        manager._playDownloadingStorable = Mock()
        manager.preloadNextSong = Mock()
        manager._schedule = lambda fn, *args: fn(*args)
        try:
            rate = 44100
            player.loadPrepared(
                PreparedAudioBuffer(np.full((rate * 10, 2), 0.6, np.float32), rate, 2)
            )
            following = PreparedAudioBuffer(
                np.full((rate * 6, 2), 0.4, np.float32), rate, 2
            )
            transition = PreparedAudioBuffer(
                np.repeat(
                    np.linspace(0.6, 0.4, rate * 3, dtype=np.float32)[:, None],
                    2,
                    axis=1,
                ),
                rate,
                2,
            )
            boundary = player.queueNext(7, transition, following, 1.0)
            assert boundary is not None
            manager.playlist = [Mock(id=1, duration=10000), Mock(id=2, duration=6000)]
            manager.current_index = 0
            manager.current_song = manager.playlist[0]
            selection = PlaySelection(1, manager.playlist[1], 'Repeat list', False, 0)
            manager.next_song_selection = selection
            manager.next_song_audio = AudioSegment_.silent(duration=6000)
            manager.next_song_gain = 1.0
            manager._next_song_buffer = following
            manager._queued_selection = selection
            manager._queued_boundary = boundary
            manager._queued_frames = rate * 6
            player.current_index = boundary[0] + 2048
            player.is_playing = True
            stream = player.stream
            assert stream is not None
            stream.start()
            manager.onPlayerPositionChanged(player.getPosition())
            assert manager.crossfading
            manager._queueBeatThis.assert_called_once_with(selection.song)
            timeline = player._timeline
            play_seq = manager._play_seq
            emit.reset_mock()
            manager._preload_triggered = True
            manager._preload_download_song_id = '3'
            download_seq = manager._preload_download_seq
            if stale:
                manager._play_seq += 1
            tasks[0]()
            lookup.assert_called_once_with(selection.song.id)
            assert player.stream is stream and not stream.closed
            assert player.is_playing and manager.crossfading
            assert player._timeline is timeline
            assert manager._transition_end == boundary[1]
            assert manager._play_seq == play_seq + int(stale)
            manager._playDownloadingStorable.assert_not_called()
            expected_br = (
                3200000
                if stale or isinstance(result, RequestException)
                else min(result, 3200000)
            )
            assert manager.getCurrentRequestBr() == expected_br
            if expected_br != 3200000:
                emit.assert_called_once_with(Events.REQUEST_BR_CHANGED, expected_br)
                assert manager._preload_download_seq == download_seq + 1
                assert manager._preload_download_song_id is None
                manager.preloadNextSong.assert_called_once()
            else:
                emit.assert_not_called()
                assert manager._preload_download_seq == download_seq
                manager.preloadNextSong.assert_not_called()
            player._audio_queue.put((transition.samples[2048:4096], 2048, 1.0))
            output = np.empty((2048, 2), dtype=np.float32)
            player._renderAudio(
                output,
                2048,
                SimpleNamespace(outputBufferDacTime=0, currentTime=0),
                SimpleNamespace(output_underflow=False),
            )
            np.testing.assert_allclose(output, transition.samples[2048:4096])
            if not stale:
                manager.setRequestBr(128000)
                assert not manager.crossfading
                assert player.stream is stream and not stream.active
                assert not player._sampleCount()
                manager._playDownloadingStorable.assert_called_once()
        finally:
            manager._crossfade_debounce_timer.stop()
            manager._ft_worker.shutdown()
            player.shutdown()


def checkOverlappingTransitions() -> None:
    with patch('core.audio_player.sd.OutputStream', OutputStream):
        player = AudioPlayer(devices=[DevicesInfo('Test', 0)])
        player._startProducer = lambda: None
        try:
            rate = 16000
            first = PreparedAudioBuffer(
                np.full((rate * 10, 2), 0.6, np.float32), rate, 2
            )
            second = PreparedAudioBuffer(
                np.full((rate * 10, 2), 0.4, np.float32), rate, 2
            )
            intro = np.linspace(-0.6, -0.2, rate * 10, dtype=np.float32)
            intro[: rate // 4] = 0
            third = PreparedAudioBuffer(np.repeat(intro[:, None], 2, axis=1), rate, 2)
            mix = np.linspace(0.6, 0.2, rate * 8, dtype=np.float32)
            transition = PreparedAudioBuffer(
                np.repeat(mix[:, None], 2, axis=1), rate, 2
            )
            player.loadPrepared(first)
            assert player.queueNext(2, transition, second, 0.5) == (rate * 2, rate * 10)
            player.current_index = rate * 2 + 2048
            player.beginQueuedTrack(rate * 2, rate * 10, 0.5, rate * 10)
            assert player.queueNext(0, transition, third, 0.5) is None
            assert player.queueNext(2, transition, third, 0.5) == (rate * 10, rate * 12)
            np.testing.assert_array_equal(
                player._readSamples(rate * 2, rate * 10), transition.samples
            )
            shortened = player._readSamples(rate * 10, rate * 12)
            np.testing.assert_allclose(shortened[: rate // 4], 0.2)
            np.testing.assert_allclose(shortened[-1], intro[rate * 2 - 1] * 0.5)
            np.testing.assert_array_equal(
                player._readSamples(rate * 12, rate * 20),
                third.samples[rate * 2 :] * 0.5,
            )
            assert player.cancelQueuedTrack()
            assert player._sampleCount() == rate * 12
            np.testing.assert_allclose(player._readSamples(rate * 10, rate * 12), 0.2)
            player.loadPrepared(first)
            player.setGain(1.0)
            assert player.queueNext(2, transition, second, 0.5) == (rate * 2, rate * 10)
            assert player.cancelQueuedTrack()
            player.current_index = rate * 7
            late = player.queueNext(2, transition, third, 0.5)
            assert late is not None
            start, end = late
            assert player.current_index < start < rate * 9
            assert end == rate * 10
            np.testing.assert_allclose(player._readSamples(start - 1, start + 1), 0.6)
            np.testing.assert_allclose(
                player._readSamples(end - 1, end + 1),
                third.samples[end - start - 1 : end - start + 1] * 0.5,
            )
        finally:
            player.shutdown()


def checkGainChange() -> None:
    with patch('core.audio_player.sd.OutputStream', OutputStream):
        player = AudioPlayer(devices=[DevicesInfo('Test', 0)])
        player._startProducer = lambda: None
        try:
            rate = 16000
            first = PreparedAudioBuffer(
                np.full((rate * 4, 2), 0.6, np.float32), rate, 2
            )
            second = PreparedAudioBuffer(
                np.full((rate * 4, 2), 0.2, np.float32), rate, 2
            )
            mix = np.linspace(0.6, 0.2, rate * 2, dtype=np.float32)
            transition = PreparedAudioBuffer(
                np.repeat(mix[:, None], 2, axis=1), rate, 2
            )
            transition.samples.flags.writeable = False
            player.loadPrepared(first)
            player.setGain(0.5)
            player._audio_queue.put((first.samples[:2048], 2048, None))
            assert player.queueNext(2, transition, second, 1.0) == (rate * 2, rate * 4)
            player.setGain(0.8)
            assert player._audio_queue.get_nowait()[2] == 0.5
            rendered = player._readSamples(rate * 2 - 1, rate * 4 + 1)
            np.testing.assert_allclose(rendered[:2], 0.3)
            assert np.max(np.abs(np.diff(rendered[:, 0]))) < 0.001
            np.testing.assert_array_equal(rendered[961:-1], transition.samples[960:])
            np.testing.assert_allclose(rendered[-2:], 0.2)
        finally:
            player.shutdown()


def main() -> None:
    app = QApplication.instance() or QApplication([])
    for max_br in (320000, 3200000, 4000000):
        checkQualitySync(max_br)
    checkQualitySync(320000, stale=True)
    checkQualitySync(ReadTimeout('read timed out'))
    checkOverlappingTransitions()
    checkGainChange()
    app.processEvents()
    print('Crossfade playback checks passed')


if __name__ == '__main__':
    main()
