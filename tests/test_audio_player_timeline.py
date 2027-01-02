from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from PySide6.QtWidgets import QApplication

from core.audio_player import AudioPlayer, DevicesInfo, PreparedAudioBuffer
from core.config import cfg


class OutputStream:
    def __init__(self, **settings: Any) -> None:
        self.settings = settings
        self.samplerate = settings['samplerate']
        self.channels = settings['channels']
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


def waitUntil(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.perf_counter() + timeout
    while not predicate() and time.perf_counter() < deadline:
        time.sleep(0.002)
    assert predicate()


def pump(player: AudioPlayer, count: int) -> None:
    assert player.stream is not None
    frames = player.stream.settings['blocksize']
    out = np.empty((frames, 2), np.float32)
    info = SimpleNamespace(outputBufferDacTime=0.0, currentTime=0.0)
    status = SimpleNamespace(output_underflow=False)
    for _ in range(count):
        waitUntil(lambda: not player._audio_queue.empty())
        player._audio_callback(out, frames, info, status)


def main() -> None:
    app = QApplication.instance() or QApplication([])
    with (
        patch('core.audio_player.sd.OutputStream', OutputStream),
        patch('core.audio_player.sd.check_output_settings', return_value=None),
        patch(
            'core.audio_player.sd.query_devices',
            return_value={'default_samplerate': 48000},
        ),
        patch.object(cfg, 'skip_nosound', False),
        patch.object(cfg, 'enable_reverb', False),
        patch.object(cfg, 'stereo', True),
        patch.object(cfg, 'stereo_haas_index', 0),
        patch.object(cfg, 'play_speed', 1.0),
        patch.object(cfg, 'play_pitch', 0.0),
    ):
        player = AudioPlayer(devices=[DevicesInfo('Test', 0)])
        try:
            player.stop_fft_thread()
            rate = 48000
            source = np.full((rate * 10, 2), 0.6, np.float32)
            following = PreparedAudioBuffer(
                np.full((rate * 3, 2), 0.4, np.float32), rate, 2
            )
            transition = PreparedAudioBuffer(
                np.full((rate * 1, 2), 0.5, np.float32), rate, 2
            )
            player.loadPrepared(PreparedAudioBuffer(source, rate, 2))
            player.play()
            assert player.stream is not None
            frames = player.stream.settings['blocksize']
            blocks = round(4.27 * rate / frames)
            pump(player, blocks)
            current = player.current_index
            assert current == blocks * frames
            assert abs(player.getPosition() - 4.27) < 0.02

            boundary = player.queueNext(7.0, transition, following, 0.5)
            assert boundary == (rate * 7, rate * 8)
            assert player._timeline is not None
            assert player._timeline.read(rate * 7, rate * 7 + 10).shape == (10, 2)
            assert player.cancelQueuedTrack()
            assert player._queued_restore is None
            np.testing.assert_allclose(
                player._timeline.read(rate * 7, rate * 8), 0.6, atol=1e-6
            )

            player.setGain(1.0)
            assert player.seekTimeline(2.0)
            assert player.current_index == rate * 2
            assert abs(player.getPosition() - 2.0) < 1e-3
            pump(player, 1)
            assert player.current_index >= rate * 2

            boundary = player.queueNext(7.25, transition, following, 0.5)
            assert boundary == (rate * 7 + rate // 4, rate * 8 + rate // 4)
            assert player.seekTimeline(7.5)
            pump(player, 1)
            assert player._track_origin == 0
            started = player.beginQueuedTrack(boundary[0], rate * 3, 0.5, boundary[1])
            assert started == boundary
            assert abs(player.getLength() - 3.0) < 1e-3
            assert player._track_origin == boundary[0]
            assert 0.0 <= player.getPosition() <= 0.3
            assert player.loudness_gain == 0.5
        finally:
            player.shutdown()
            app.processEvents()
        assert not player.fft_thread.is_alive()
    print('Audio player timeline checks passed')


if __name__ == '__main__':
    main()
