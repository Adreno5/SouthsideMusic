from __future__ import annotations

import sys
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path
from typing import override
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core.audio_player import AudioPlayer, PatchedAudioSegment
from core.beat_this import BeatThisResult
from core.config import cfg
from core.crossfade import (
    CrossFadeInfo,
    _analyze_rhythm,
    _build_fades,
    _limit_samples,
    getCrossfade,
)
from core.free_threaded_worker import _crossfade
from core.playing_manager import PlayingManager


def segment(samples: np.ndarray, rate: int = 16000) -> PatchedAudioSegment:
    return PatchedAudioSegment(
        data=np.round(samples * 32767).astype('<i2').tobytes(),
        sample_width=2,
        frame_rate=rate,
        channels=1 if samples.ndim == 1 else samples.shape[1],
    )


def levels(info: CrossFadeInfo) -> np.ndarray:
    block = info.sample_rate // 2
    windows = info.samples[: len(info.samples) // block * block].reshape(
        -1, block, info.channels
    )
    return np.sqrt(np.mean(windows**2, axis=(1, 2)))


class CrossfadeTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.time = np.arange(14 * 16000) / 16000
        self.first = 0.28 * np.cos(2 * np.pi * 220 * self.time)
        self.second = 0.28 * np.cos(2 * np.pi * 330 * self.time)

    def testSmartKeepsSteadyLevelDespiteCorrelation(self) -> None:
        for signal in (self.first, -self.first, self.second):
            with self.subTest(first_sample=signal[0], last_sample=signal[-1]):
                info = getCrossfade(
                    segment(self.first),
                    segment(signal),
                    crossfade_strength=1,
                    curve='smart',
                    tempo_match=False,
                    agc=True,
                )
                np.testing.assert_allclose(levels(info), 0.28 / np.sqrt(2), atol=0.003)

    def testSilentIntroDoesNotFadeTheOutgoingTrackEarly(self) -> None:
        intro = segment(np.where(self.time < 7, 0, self.second))
        current = segment(self.first)
        info = getCrossfade(
            current,
            intro,
            crossfade_strength=1,
            curve='smart',
            tempo_match=False,
            agc=True,
            max_duration=9.5,
        )
        self.assertLessEqual(info.fade_seconds, 9.5)
        self.assertGreater(info.fade_seconds, 7)
        self.assertEqual(info.end_seconds, len(info.samples) / info.sample_rate)
        start = round(info.start_seconds * info.sample_rate)
        lead = 7 * info.sample_rate
        np.testing.assert_array_equal(
            info.samples[:lead],
            AudioPlayer._prepareSamples(current)[start : start + lead],
        )
        np.testing.assert_allclose(levels(info), 0.28 / np.sqrt(2), atol=0.003)
        self.assertEqual(info.fade_in_profile[4], 0.0)
        self.assertEqual(info.fade_in_profile[-1], 1.0)
        for following in (intro, segment(np.zeros_like(self.first))):
            skipped = getCrossfade(
                current, following, crossfade_strength=1, curve='smart', max_duration=5
            )
            self.assertEqual(skipped.start_seconds, 14.0)
            self.assertEqual(skipped.samples.shape, (0, 1))

    def testNaturalFadesGetRoomToOverlap(self) -> None:
        tail = self.first * np.minimum(1, (14 - self.time) / 5)
        head = self.second * np.minimum(1, self.time / 5)
        info = getCrossfade(
            segment(tail),
            segment(head),
            crossfade_strength=1,
            curve='smart',
            tempo_match=False,
            agc=True,
        )
        self.assertGreater(info.fade_seconds, 6)
        self.assertGreater(min(levels(info)), 0.16)
        self.assertLess(max(levels(info)), 0.21)

    def testQuieterSongDoesNotCauseGainSwell(self) -> None:
        info = getCrossfade(
            segment(self.first),
            segment(self.second),
            crossfade_strength=1,
            curve='smart',
            tempo_match=False,
            next_gain=0.2,
            agc=True,
        )
        volume = levels(info)
        self.assertLess(max(volume), 0.201)
        self.assertLess(np.max(np.diff(volume)), 0.002)
        self.assertAlmostEqual(volume[-1], 0.04, delta=0.002)

    def testLimiterOnlyTouchesPeaksAndKeepsStereoBalance(self) -> None:
        samples = np.full((48000, 2), (0.4, -0.2), dtype=np.float32)
        samples[24000] *= 5
        limited = _limit_samples(samples.copy(), 48000)
        self.assertLessEqual(float(np.max(np.abs(limited))), 1.0)
        np.testing.assert_array_equal(limited[:23000], samples[:23000])
        np.testing.assert_array_equal(limited[33000:], samples[33000:])
        np.testing.assert_array_equal(limited[:, 0], -2 * limited[:, 1])
        self.assertLess(limited[23999, 0], 0.25)
        self.assertLess(limited[24001, 0], 0.25)

    def testAllCurvesJoinResampledPlayerPcmAtBothEdges(self) -> None:
        x = np.arange(32 * 44100 + 73) / 44100
        current = segment(np.sin(2 * np.pi * 1301 * x) * 0.72, 44100)
        following = segment(np.column_stack((self.second, self.first)))
        rate = 48000
        left = AudioPlayer.convertBuffer(AudioPlayer.prepareBuffer(current), rate)
        right = AudioPlayer.convertBuffer(AudioPlayer.prepareBuffer(following), rate)
        assert isinstance(left.samples, np.ndarray)
        assert isinstance(right.samples, np.ndarray)
        for curve in ('smart', 'linear', 'sigmoid', 'equal_power'):
            with self.subTest(curve=curve):
                info = getCrossfade(
                    current,
                    following,
                    crossfade_strength=1,
                    max_duration=3.1,
                    curve=curve,
                    tempo_match=False,
                    agc=True,
                    current_gain=0.83,
                    next_gain=0.57,
                    output_rate=rate,
                )
                start = round(info.start_seconds * rate)
                self.assertEqual(start + len(info.samples), len(left.samples))
                self.assertEqual(info.samples.dtype, np.float32)
                self.assertEqual(
                    info.samples.shape, (round(info.fade_seconds * rate), 2)
                )
                np.testing.assert_allclose(
                    info.samples[0], left.samples[start] * 0.83, atol=1e-6
                )
                np.testing.assert_allclose(
                    info.samples[-1],
                    right.samples[len(info.samples) - 1] * 0.57,
                    atol=1e-6,
                )

    def testBoundsAndUnevenTail(self) -> None:
        current = segment(np.r_[self.first, np.zeros(12345)])
        info = getCrossfade(
            current,
            segment(self.second),
            crossfade_strength=1,
            curve='smart',
            tempo_match=False,
        )
        self.assertAlmostEqual(info.start_seconds + info.fade_seconds, 14.0, places=5)
        for n in (0, 1, 7, 571, 11561):
            with self.subTest(n=n):
                song = segment(self.first[:n])
                mix = getCrossfade(song, song, curve='smart', agc=True)
                self.assertTrue(np.all(np.isfinite(mix.samples)))
                self.assertLessEqual(len(mix.samples), n)
                if n > 1:
                    self.assertGreater(mix.start_seconds, 0)
                    self.assertLess(len(mix.samples), n)

    def testBpmMatchAlignsTwoDifferentPhasesWithoutTrimmingTheIntro(self) -> None:
        def drum(bpm: int, delay: float) -> PatchedAudioSegment:
            period = 60 / bpm
            pos = (self.time - delay) % period
            bass = 0.55 * np.sin(2 * np.pi * 80 * pos) * np.exp(-30 * pos)
            backbeat = (self.time - delay - period) % (2 * period)
            snare = 0.16 * np.sin(2 * np.pi * 1800 * backbeat) * np.exp(-80 * backbeat)
            return segment(bass + 0.18 * np.sin(2 * np.pi * 220 * self.time) + snare)

        outgoing = drum(120, 0.12)
        for bpm in (120, 124, 84):
            with self.subTest(bpm=bpm):
                incoming = drum(bpm, 0.19)
                info = getCrossfade(
                    outgoing, incoming, crossfade_strength=1, curve='smart', agc=True
                )
                if bpm == 120:
                    phase = (info.start_seconds + 0.19 - 0.12 + 0.25) % 0.5 - 0.25
                    self.assertLess(abs(phase), 0.01)
                self.assertAlmostEqual(
                    info.target_speed, 124 / 120 if bpm == 124 else 1.0, delta=0.003
                )
                self.assertTrue(np.isfinite(info.samples).all())
                self.assertLessEqual(np.max(np.abs(info.samples)), 1.0)
                np.testing.assert_allclose(
                    info.samples[-1],
                    AudioPlayer._prepareSamples(incoming)[len(info.samples) - 1],
                    atol=1e-6,
                )

    def testBeatThisAlignsBarStartsAcrossSilenceAndStreamOffset(self) -> None:
        current = segment(np.where(self.time < 13.5, self.first, 0))
        following = segment(np.where(self.time < 0.7, 0, self.second))
        left = tuple(86.12 + i * 0.5 for i in range(27))
        for bpm in (120, 124):
            right = tuple(0.91 + i * 60 / bpm for i in range(27))
            with (
                self.subTest(bpm=bpm),
                patch('core.crossfade._analyze_rhythm', side_effect=AssertionError),
                patch('core.crossfade._build_fades', wraps=_build_fades) as fade,
            ):
                info = getCrossfade(
                    current,
                    following,
                    current_duration_seconds=100,
                    curve='smart',
                    output_rate=24000,
                    beat_grids=((left, left[1::4]), (right, right[::4])),
                )
                self.assertAlmostEqual(info.target_speed, bpm / 120)
                _, _, frames, center = fade.call_args.args
                anchor = info.fade_seconds - frames * (1 - center) / info.sample_rate
                ramp_time = (center - 0.2) * frames / info.sample_rate
                advance = (info.target_speed - 1) * ramp_time
                source = info.start_seconds + anchor + advance
                self.assertLess(min(abs(t - source) for t in left[1::4]), 1 / 24000)
                self.assertLess(min(abs(t - anchor) for t in right[::4]), 1 / 24000)
                self.assertEqual(info.end_seconds, info.fade_seconds)
                self.assertTrue(np.isfinite(info.samples).all())

    def testDistantTemposMeetOnOneDownbeatAtOriginalSpeed(self) -> None:
        current, following = segment(self.first), segment(self.second)
        left = tuple(0.12 + i * 0.5 for i in range(28))
        right = tuple(0.3 + i * 0.625 for i in range(22))
        for curve in ('smart', 'linear', 'sigmoid', 'equal_power'):
            for beats_per_bar in (3, 4):
                with (
                    self.subTest(curve=curve, beats_per_bar=beats_per_bar),
                    patch('core.crossfade._build_fades', wraps=_build_fades) as fade,
                ):
                    info = getCrossfade(
                        current,
                        following,
                        max_duration=5,
                        curve=curve,
                        beat_grids=((left, left[::4]), (right, right[::beats_per_bar])),
                    )
                    self.assertEqual(info.transition_type, 'bar_match')
                    self.assertEqual(info.target_speed, 1.0)
                    self.assertLessEqual(info.fade_seconds, 5)
                    out_gain, in_gain = _build_fades(*fade.call_args.args)
                    handoff = int(np.argmin(abs(out_gain - in_gain))) / info.sample_rate
                    self.assertAlmostEqual(
                        handoff, right[beats_per_bar], delta=1 / 16000
                    )
                    self.assertAlmostEqual(
                        info.start_seconds + handoff, left[24], delta=1 / 16000
                    )
                    self.assertTrue(np.isfinite(info.samples).all())

    def testSmartBarMatchLeavesRoomOnBothSidesOfTheDownbeat(self) -> None:
        left = tuple(0.2 + i * 0.6 for i in range(23))
        right = tuple(i * 0.45 for i in range(31))
        with patch('core.crossfade._build_fades', wraps=_build_fades) as fade:
            info = getCrossfade(
                segment(self.first),
                segment(self.second),
                curve='smart',
                beat_grids=((left, left[2::4]), (right, right[::4])),
            )
        self.assertEqual(info.transition_type, 'bar_match')
        self.assertEqual(info.target_speed, 1.0)
        self.assertGreater(info.fade_seconds, 5)
        out_gain, in_gain = _build_fades(*fade.call_args.args)
        overlap = np.count_nonzero(np.minimum(out_gain, in_gain) >= 0.25)
        self.assertGreater(overlap, info.sample_rate * 2.5)

    def testSmartBarMatchAvoidsSimultaneousBreaksBeforeTheDownbeat(self) -> None:
        left = tuple(0.5 * i for i in range(28))
        right = tuple(0.4 + i * 0.6 for i in range(23))
        current = np.where((self.time >= 9.5) & (self.time < 10), 0, self.first)
        following = np.where((self.time >= 2.3) & (self.time < 2.8), 0, self.second)
        info = getCrossfade(
            segment(current),
            segment(following),
            curve='smart',
            max_duration=10,
            beat_grids=((left, (8.0, 10.0)), (right, (2.8, 5.2))),
        )
        self.assertEqual(info.transition_type, 'bar_match')
        self.assertGreater(info.fade_seconds, 8)
        self.assertLessEqual(info.fade_seconds, 10)
        self.assertGreater(np.min(levels(info)), 0.08)

    def testDistantTemposDoNotInventMissingOrUnreachableDownbeats(self) -> None:
        current, following = segment(self.first), segment(self.second)
        left = tuple(0.12 + i * 0.5 for i in range(28))
        right = tuple(0.3 + i * 0.625 for i in range(22))
        for strong in ((), right[12::4]):
            info = getCrossfade(
                current,
                following,
                max_duration=5,
                curve='smart',
                beat_grids=((left, left[::4]), (right, strong)),
            )
            self.assertEqual(info.transition_type, 'smart_crossfade')
            self.assertEqual(info.target_speed, 1.0)
            self.assertLessEqual(info.fade_seconds, 5)

    def testBeatThisGridSeparatesCachedMixesAndRejectsBadData(self) -> None:
        current, following = segment(self.first), segment(self.second)
        beats = tuple(0.12 + i * 0.5 for i in range(28))
        grid = beats, beats[::4]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch('core.crossfade._CROSSFADE_CACHE_DIR', directory),
        ):
            baseline = getCrossfade(
                current, following, current_song_id='a', next_song_id='b'
            )
            starts = []
            for shift in (0.1, 0.2):
                other = tuple(t + shift for t in beats)
                info = getCrossfade(
                    current,
                    following,
                    current_song_id='a',
                    next_song_id='b',
                    beat_grids=(grid, (other, other[::4])),
                )
                starts.append(info.start_seconds)
                self.assertEqual(info.transition_type, 'beat_cut')
            self.assertEqual(len(set(starts)), 2)
            self.assertEqual(len(list(Path(directory).glob('*.json'))), 3)
        for bad in ((), (0.2, 0.7), (0.1, 0.3, 1.3, 1.4, 2.0)):
            info = getCrossfade(current, following, beat_grids=(grid, (bad, ())))
            np.testing.assert_array_equal(info.samples, baseline.samples)
        disabled = getCrossfade(
            current, following, beat_grids=(grid, grid), tempo_match=False
        )
        np.testing.assert_array_equal(disabled.samples, baseline.samples)

    def testBeatSettingRefreshKeepsImminentTransitionAndActiveDownload(self) -> None:
        manager = PlayingManager(None)
        self.addCleanup(manager.shutdownWorkers)
        manager.ctx = Mock()
        player = manager.ctx.player
        player.getLength.return_value = 100
        manager._preload_triggered = True
        manager._queued_selection = Mock()
        with (
            patch.multiple(cfg, enable_crossfade=True, crossfade_max_duration=24),
            patch.object(manager, 'preloadNextSong') as preload,
        ):
            player.getPosition.return_value = 95
            manager.refreshCrossfade()
            player.getPosition.return_value = 10
            manager._preload_download_song_id = '2'
            manager.refreshCrossfade()
            player.cancelQueuedTrack.assert_not_called()
            preload.assert_not_called()
            manager._preload_download_song_id = None
            manager.refreshCrossfade()
            player.cancelQueuedTrack.assert_called_once()
            preload.assert_called_once()

    def testManagerReusesCurrentJobAndPassesBeatsToBothRenderers(self) -> None:
        manager = PlayingManager(None)
        self.addCleanup(manager.shutdownWorkers)
        manager.current_song = Mock(id='1', content_cache_hash='a')
        next_song = Mock(id='2', content_cache_hash='b')
        left = tuple(0.12 + i * 0.5 for i in range(28))
        right = tuple(0.28 + i * 0.48 for i in range(28))
        job: Future[BeatThisResult | None] = Future()
        job.set_result(BeatThisResult('final0', 14, left, left[::4], ()))
        manager._beat_jobs[('final0', '1')] = job
        current, following = segment(self.first), segment(self.second)
        with (
            tempfile.TemporaryDirectory() as directory,
            patch('core.crossfade._CROSSFADE_CACHE_DIR', directory),
            patch.multiple(
                cfg,
                enable_crossfade=True,
                beat_detection_enabled=True,
                beat_this_model='final0',
                crossfade_use_beat_this=True,
                crossfade_tempo_match=True,
            ),
            patch(
                'core.playing_manager.analyzeBeatThis',
                return_value=BeatThisResult('final0', 14, right, right[::4], ()),
            ) as analyze,
            patch.object(manager._ft_worker, 'call', return_value=None) as worker,
        ):
            info = manager._computeCrossfadeInfo(
                current, following, 'a', 'b', next_song=next_song
            )
            assert info is not None
            self.assertAlmostEqual(info.target_speed, 0.5 / 0.48)
            self.assertIs(analyze.call_args.args[0], next_song)
            self.assertIsNone(manager.beatThisResult)
            payload = worker.call_args.args[1]
            payload['current_song_id'] = None
            self.assertEqual(_crossfade(payload)['samples'], info.samples.tobytes())
            for key in (
                'beat_detection_enabled',
                'crossfade_use_beat_this',
                'crossfade_tempo_match',
            ):
                with self.subTest(key=key), patch.object(cfg, key, False):
                    manager._computeCrossfadeInfo(
                        current, following, 'a', 'b', next_song=next_song
                    )
                    self.assertIsNone(worker.call_args.args[1]['beat_grids'])
            analyze.assert_called_once()
            analyze.side_effect = RuntimeError('analysis failed')
            fallback = manager._computeCrossfadeInfo(
                current, following, 'a', 'b', next_song=next_song
            )
            assert fallback is not None
            self.assertEqual(fallback.transition_type, 'smart_crossfade')

    def testBassOnsetsSurviveSustainedAccompaniment(self) -> None:
        for bpm in (84, 120, 124, 136):
            with self.subTest(bpm=bpm):
                period = 60 / bpm
                pos = (self.time - 0.12) % period
                bass = 0.55 * np.sin(2 * np.pi * 80 * pos) * np.exp(-30 * pos)
                signal = (
                    bass
                    + 0.18 * np.sin(2 * np.pi * 220 * self.time)
                    + 0.12 * np.sin(2 * np.pi * 1700 * self.time)
                )
                detected, _ = _analyze_rhythm(
                    signal.astype(np.float32)[:, None], 16000, 15
                )
                self.assertAlmostEqual(detected, bpm, delta=0.2)

    def testMissingBeatsAndOffbeatsKeepTheMainPulse(self) -> None:
        ticks = (self.time - 0.118) / 0.5
        pos = (ticks % 1) * 0.5
        pos[np.floor(ticks) % 4 == 1] = 5
        pos[(np.floor(ticks) % 4 == 2) & (pos > 0.25)] -= 0.25
        signal = self.first + 0.55 * np.sin(2 * np.pi * 80 * pos) * np.exp(-35 * pos)
        for tail in (True, False):
            bpm, phase = _analyze_rhythm(signal.astype('f')[:, None], 16000, tail=tail)
            self.assertAlmostEqual(bpm, 120.0, delta=0.2)
            self.assertAlmostEqual(phase * 0.5, 0.118, delta=0.01)
        for signal in (
            self.first,
            np.random.default_rng(22).normal(0, 0.12, len(ticks)),
        ):
            bpm, _ = _analyze_rhythm(signal.astype('f')[:, None], 16000)
            self.assertEqual(bpm, 0.0)

    def testSmartLengthRespondsToTimbreAndStyle(self) -> None:
        noise = np.random.default_rng(4).normal(0, 0.18, len(self.time))
        matched = getCrossfade(
            segment(self.first),
            segment(self.second),
            crossfade_strength=1,
            curve='smart',
            tempo_match=False,
        )
        contrasting = getCrossfade(
            segment(self.first),
            segment(noise),
            crossfade_strength=1,
            curve='smart',
            tempo_match=False,
        )
        self.assertGreater(matched.timbre_similarity, contrasting.timbre_similarity)
        self.assertGreater(matched.fade_seconds, contrasting.fade_seconds)

    def testWorkerUsesSameFramesWithFloatWindow(self) -> None:
        current = segment(self.first)
        following = segment(self.second)
        result = _crossfade({
            'current': current.raw_data,
            'next': following.raw_data,
            'current_sample_rate': 16000,
            'next_sample_rate': 16000,
            'current_channels': 1,
            'next_channels': 1,
            'bpm_window': 4.0,
            'output_rate': 24000,
            'curve': 'smart',
            'key_match': True,
        })
        info = getCrossfade(
            current,
            following,
            crossfade_strength=1,
            bpm_window=4,
            curve='smart',
            output_rate=24000,
            agc=True,
        )
        self.assertEqual(result['sample_rate'], 24000)
        self.assertEqual(result['samples_shape'], info.samples.shape)
        self.assertEqual(result['samples'], info.samples.tobytes())
        self.assertNotIn('current_key', result)

    def testManagerIgnoresLyricsEndingAtEofAndUsesAudioInBothPaths(self) -> None:
        manager = PlayingManager(None)
        self.addCleanup(manager.shutdownWorkers)
        song = Mock(duration=14000)
        song.getLyrics.return_value = {
            'yrc_lyric': '[13000,1000](13000,1000,0)A',
            'lyric': '[00:13.99]A',
        }
        manager.current_song = song
        current = segment(np.where(self.time >= 13, 0, self.first))
        following = segment(self.second)
        with (
            patch.multiple(
                cfg,
                enable_crossfade=True,
                crossfade_curve='smart',
                crossfade_strength=1.0,
                crossfade_max_duration=9.0,
                crossfade_tempo_match=False,
                crossfade_agc=True,
            ),
            patch.object(
                manager._ft_worker, 'call', side_effect=OSError('worker stopped')
            ) as worker,
            patch('core.playing_manager.getCrossfade', wraps=getCrossfade) as local_mix,
        ):
            local = manager._computeCrossfadeInfo(current, following)
            payload = worker.call_args.args[1]
            self.assertNotIn('crossfade_seconds', payload)
            worker.side_effect = None
            worker.return_value = _crossfade(payload)
            rendered = manager._computeCrossfadeInfo(current, following)
        local_mix.assert_called_once()
        song.getLyrics.assert_not_called()
        assert local is not None and rendered is not None
        self.assertGreater(local.fade_seconds, 2.0)
        self.assertAlmostEqual(local.start_seconds + local.fade_seconds, 13.0)
        self.assertEqual(local.start_seconds, rendered.start_seconds)
        self.assertEqual(local.fade_seconds, rendered.fade_seconds)
        np.testing.assert_array_equal(local.samples, rendered.samples)


if __name__ == '__main__':
    unittest.main()
