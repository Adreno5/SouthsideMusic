from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import override
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core.audio_player import AudioPlayer, PatchedAudioSegment
from core.config import cfg
from core.crossfade import CrossFadeInfo, _analyze_rhythm, _limit_samples, getCrossfade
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
        with patch('core.crossfade.BeatDetector') as detector:
            detector.return_value.getRhythm.return_value = (0, 0, 0)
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
            self.assertTrue(detector.return_value.process.called)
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
