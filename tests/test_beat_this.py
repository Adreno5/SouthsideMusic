from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, override
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core import beat_this, beat_this_worker
from core.config import Config, _applyConfigJsonObject, cfg


class BeatThisTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.config = dict(vars(cfg))
        self.addCleanup(vars(cfg).update, self.config)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def _spec(self, name: str) -> beat_this.BeatThisModelSpec:
        return next(model for model in beat_this.BEAT_THIS_MODELS if model.name == name)

    def test_catalog_and_auto_selection(self) -> None:
        names = [model.name for model in beat_this.BEAT_THIS_MODELS]
        self.assertEqual(names, ['final0', 'small0'])
        self.assertEqual(len({model.file for model in beat_this.BEAT_THIS_MODELS}), 2)
        self.assertEqual(beat_this.getBeatThisModel('small0').name, 'small0')
        with patch.object(
            beat_this,
            'getOnnxRuntimeHardware',
            return_value=SimpleNamespace(device='cuda', ram_gb=8),
        ):
            self.assertEqual(beat_this.getBeatThisModel('auto').name, 'final0')
        with patch.object(
            beat_this,
            'getOnnxRuntimeHardware',
            return_value=SimpleNamespace(device='cpu', ram_gb=4),
        ):
            self.assertEqual(beat_this.getBeatThisModel('auto').name, 'small0')

    def test_config_default_and_legacy_beat_keys_removed(self) -> None:
        self.assertEqual(Config.beat_this_model, 'auto')
        self.assertTrue(Config.beat_detection_enabled)
        _applyConfigJsonObject({
            'beat_detection_enabled': False,
            'beat_detection_sensitivity': 2.0,
            'beat_detection_visual_flash': True,
            'beat_this_model': 'small0',
        })
        self.assertFalse(cfg.beat_detection_enabled)
        self.assertEqual(cfg.beat_this_model, 'small0')
        for key in (
            'beat_detection_sensitivity',
            'beat_detection_visual_flash',
        ):
            self.assertFalse(hasattr(cfg, key))

    def test_model_readiness_requires_manifest_and_sizes(self) -> None:
        with (
            patch.object(beat_this, 'BEAT_THIS_DATA_DIR', self.root),
            patch.object(beat_this, 'isOnnxRuntimeReady', return_value=True),
        ):
            spec = self._spec('final0')
            directory = beat_this._modelDir(spec)
            directory.mkdir(parents=True)
            model_path = directory / spec.file
            frontend = beat_this._frontendPath()
            frontend.parent.mkdir(parents=True, exist_ok=True)
            model_path.write_bytes(b'x' * 10)
            frontend.write_bytes(b'y' * 5)
            manifest = {
                'pipeline': beat_this.BEAT_THIS_PIPELINE_VERSION,
                'model': 'final0',
                'files': {spec.file: 10},
                'frontend': 5,
            }
            (directory / '.ready.json').write_text(
                json.dumps(manifest), encoding='utf-8'
            )
            self.assertTrue(beat_this.isBeatThisModelReady('final0'))
            self.assertTrue(beat_this.isBeatThisReady('final0'))
            self.assertFalse(beat_this.isBeatThisReady('small0'))
            model_path.write_bytes(b'x' * 9)
            self.assertFalse(beat_this.isBeatThisModelReady('final0'))

    def test_result_builds_beat_events_and_durations(self) -> None:
        spec = self._spec('final0')
        result = beat_this._resultFromData(
            spec,
            {
                'duration': 4.0,
                'beats': [
                    {'time': 1.5, 'downbeat': True, 'noise': 0.6},
                    {'time': 1.0, 'downbeat': False},
                    {'time': 2.0, 'downbeat': False},
                ],
            },
        )
        self.assertEqual(result.model, 'final0')
        self.assertEqual(result.beats, (1.0, 1.5, 2.0))
        self.assertEqual(result.downbeats, (1.5,))
        self.assertEqual(
            [(event.time, event.downbeat, event.duration) for event in result.events],
            [(1.0, False, 0.5), (1.5, True, 0.5), (2.0, False, 0.0)],
        )
        self.assertEqual(
            [event.noise for event in result.events],
            [0.0, 0.6, 0.0],
        )

    def test_visual_intensity_curve_shape(self) -> None:
        events = (
            beat_this.BeatEvent(1.0, False, 2.0, 0.2),
            beat_this.BeatEvent(3.0, True, 2.0, 0.8),
            beat_this.BeatEvent(5.0, False, 2.0, 0.8),
            beat_this.BeatEvent(7.0, True, 2.0, 0.8),
        )
        result = beat_this.BeatThisResult(
            'final0',
            8.0,
            tuple(event.time for event in events),
            tuple(event.time for event in events if event.downbeat),
            events,
        )
        baseline = beat_this.VISUAL_INTENSITY_BASELINE
        shift = beat_this.VISUAL_INTENSITY_TIME_SHIFT
        quiet_peak = beat_this.visualIntensityAt(result, 1.0 + shift)
        noisy_peak = beat_this.visualIntensityAt(result, 5.0 + shift)
        downbeat_peak = beat_this.visualIntensityAt(result, 3.0 + shift)
        self.assertGreater(noisy_peak, quiet_peak)
        self.assertGreater(downbeat_peak, noisy_peak)

        normal_trough = beat_this.visualIntensityAt(result, 0.8 + shift)
        downbeat_trough = beat_this.visualIntensityAt(result, 2.8 + shift)
        self.assertAlmostEqual(normal_trough, baseline - 0.05, delta=0.001)
        self.assertAlmostEqual(downbeat_trough, 0.0, delta=0.001)
        self.assertLess(downbeat_trough, normal_trough)

        rise = [
            beat_this.visualIntensityAt(result, 1.0 + shift - window)
            for window in (0.2, 0.15, 0.1, 0.05, 0.01)
        ]
        increments = [current - previous for previous, current in zip(rise, rise[1:])]
        self.assertTrue(all(value > 0.0 for value in increments))
        self.assertGreater(increments[-1], sum(increments[:-1]))
        self.assertAlmostEqual(
            beat_this.visualIntensityAt(result, 1.0 + shift - 0.001),
            quiet_peak,
            delta=0.02,
        )
        self.assertAlmostEqual(
            beat_this.visualIntensityAt(result, 1.0 + shift + 0.001),
            quiet_peak,
            delta=0.02,
        )
        self.assertGreater(quiet_peak, beat_this.visualIntensityAt(result, 1.0))

        decayed = beat_this.visualIntensityAt(result, 1.0 + shift + 0.08)
        self.assertLess(decayed, baseline + (quiet_peak - baseline) * 0.5)
        self.assertAlmostEqual(
            beat_this.visualIntensityAt(result, 1.8), baseline, delta=0.001
        )
        self.assertEqual(
            beat_this.visualIntensityAt(
                beat_this.BeatThisResult('final0', 0.0, (), (), ()), 0.5
            ),
            baseline,
        )

    def test_visual_peaks_stay_in_separate_bands_at_different_tempos(self) -> None:
        peaks: dict[bool, list[float]] = {False: [], True: []}
        for gap in (0.08, 0.12, 0.3, 0.5, 0.8, 2.0):
            events = tuple(
                beat_this.BeatEvent(1.0 + index * gap, strong, gap, noise)
                for index, (strong, noise) in enumerate([
                    (True, 1.0),
                    (False, 0.0),
                    (False, 1.0),
                    (True, 0.0),
                ])
            )
            result = beat_this.BeatThisResult(
                'final0',
                10.0,
                tuple(event.time for event in events),
                tuple(event.time for event in events if event.downbeat),
                events,
            )
            for event in events:
                t = event.time + beat_this.VISUAL_INTENSITY_TIME_SHIFT
                peak = beat_this.visualIntensityAt(result, t)
                peaks[event.downbeat].append(peak)
                for direction in (-1, 1):
                    self.assertLess(
                        beat_this.visualIntensityAt(result, t + direction * 0.001),
                        peak,
                    )
        for values in peaks.values():
            self.assertLessEqual(max(values) - min(values), 0.05)
        self.assertGreater(min(peaks[True]) - max(peaks[False]), 0.25)

    def test_visual_pulse_is_smooth_but_narrow(self) -> None:
        result = beat_this.BeatThisResult(
            'final0',
            2.0,
            (1.0,),
            (1.0,),
            (beat_this.BeatEvent(1.0, True, 0.5, 0.5),),
        )
        t = 1.0 + beat_this.VISUAL_INTENSITY_TIME_SHIFT
        baseline = beat_this.VISUAL_INTENSITY_BASELINE
        samples = np.array([
            beat_this.visualIntensityAt(result, t + ms / 1000)
            for ms in range(-300, 301)
        ])
        self.assertEqual(np.argmax(samples), 300)
        pulse = (samples - baseline) / (samples[300] - baseline)
        self.assertGreater(min(pulse[292:309]), 0.94)
        self.assertLess(max(pulse[230], pulse[370]), 0.5)
        self.assertLess(np.abs(np.diff(pulse, n=2)).max(), 0.003)
        self.assertLess(np.abs(np.diff(np.maximum(pulse, 0), n=2)).max(), 0.003)

    def test_worker_beat_noise_tracks_broadband_loudness(self) -> None:
        rate = beat_this_worker.SAMPLE_RATE
        rng = np.random.default_rng(0)
        noise_audio = rng.standard_normal(rate).astype(np.float32) * 0.2
        tone_audio = (
            np.sin(2.0 * np.pi * 440.0 * np.arange(rate) / rate).astype(np.float32)
            * 0.2
        )
        silent = np.zeros(rate, dtype=np.float32)
        self.assertEqual(beat_this_worker._beatNoise(silent, 0.5, np), 0.0)
        loud_noise = beat_this_worker._beatNoise(noise_audio, 0.5, np)
        quiet_noise = beat_this_worker._beatNoise(noise_audio * 0.02, 0.5, np)
        tone = beat_this_worker._beatNoise(tone_audio, 0.5, np)
        self.assertGreater(loud_noise, quiet_noise)
        self.assertGreater(loud_noise, tone)

    def test_background_flash_amount_and_color(self) -> None:
        from PySide6.QtGui import QColor

        from core import beat_effects

        result = beat_this.BeatThisResult(
            'final0',
            4.0,
            (1.0,),
            (),
            (beat_this.BeatEvent(1.0, False, 2.0, 0.8),),
        )
        player = SimpleNamespace(
            isPlaying=lambda: True,
            getSmoothPosition=lambda: 1.0 + beat_this.VISUAL_INTENSITY_TIME_SHIFT,
        )
        ctx = SimpleNamespace(
            player=player,
            playing_manager=SimpleNamespace(beatThisResult=result),
        )
        cfg.beat_effect_bg_flash_enabled = True
        cfg.beat_effect_bg_flash_intensity = 0.5
        peak = 0.56 + 0.04 * 0.8
        expected = (
            (peak - beat_this.VISUAL_INTENSITY_BASELINE)
            / (1.0 - beat_this.VISUAL_INTENSITY_BASELINE)
            * 0.5
        )
        self.assertAlmostEqual(
            beat_effects.backgroundFlashAmount(ctx), expected, places=6
        )
        cfg.beat_effect_bg_flash_enabled = False
        self.assertEqual(beat_effects.backgroundFlashAmount(ctx), 0.0)
        player.isPlaying = lambda: False
        cfg.beat_effect_bg_flash_enabled = True
        self.assertEqual(beat_effects.backgroundFlashAmount(ctx), 0.0)
        flashed = beat_effects.flashWhite(QColor(0, 100, 200), 0.5)
        self.assertEqual(
            (flashed.red(), flashed.green(), flashed.blue()),
            (128, 178, 228),
        )
        self.assertEqual(
            beat_effects.flashWhite(QColor(0, 100, 200), 0.0).getRgb(),
            QColor(0, 100, 200).getRgb(),
        )

    def test_wave_propagates_tilts_and_returns_to_rest(self) -> None:
        from PySide6.QtCore import QPointF

        from core.beat_effects import BeatWave, beatWaveTransform

        cfg.beat_effect_wave_bounce = 1.0
        cfg.beat_effect_wave_stiffness = 1.0
        center = QPointF(100, 100)
        left = QPointF(200, 100)
        right = QPointF(0, 100)
        wave = (BeatWave(0.17, 1.0, QPointF()),)
        cover = beatWaveTransform(wave, left, center, 200, 200)
        line = beatWaveTransform(wave, right, center, 200, 200)
        self.assertLess(cover.map(center).x(), 96)
        self.assertGreater(line.map(center).x(), 104)
        leading = beatWaveTransform(
            (BeatWave(0.10, 1.0, QPointF()),), left, center, 200, 200
        )
        self.assertLess(leading.m12(), -0.01)
        self.assertGreater(cover.m12(), 0.005)
        self.assertTrue(
            beatWaveTransform(wave, QPointF(500, 100), center, 200, 200).isIdentity()
        )
        rebound = beatWaveTransform(
            (BeatWave(0.32, 1.0, QPointF()),), left, center, 200, 200
        )
        self.assertGreater(rebound.map(center).x(), 100)
        self.assertTrue(
            beatWaveTransform(
                (BeatWave(1.0, 1.0, QPointF()),), left, center, 200, 200
            ).isIdentity()
        )
        self.assertTrue(beatWaveTransform(wave, center, center, 200, 200).isIdentity())

    def test_wave_bounce_changes_rebound_without_losing_the_push(self) -> None:
        from PySide6.QtCore import QPointF

        from core.beat_effects import BeatWave, beatWaveTransform

        center = QPointF(140, 0)
        pushes = []
        rebounds = []
        for bounce in (0.0, 0.2, 1.0):
            cfg.beat_effect_wave_bounce = bounce
            offsets = [
                beatWaveTransform(
                    (BeatWave(ms / 1000, 1.0, QPointF()),), QPointF(), center, 40, 40
                )
                .map(center)
                .x()
                - center.x()
                for ms in range(0, 650, 5)
            ]
            pushes.append(max(offsets))
            rebounds.append(-min(offsets))
        self.assertLess(max(pushes) - min(pushes), 0.5)
        self.assertAlmostEqual(rebounds[0], 0.0)
        self.assertGreater(rebounds[1], 0)
        self.assertLess(rebounds[1], rebounds[2] * 0.3)

    def test_stiffer_springs_return_sooner_without_changing_push_distance(self) -> None:
        from PySide6.QtCore import QPointF

        from core.beat_effects import BeatWave, beatWaveTransform

        cfg.beat_effect_wave_bounce = 0.0
        center = QPointF(140, 0)
        peaks = []
        returns = []
        for stiffness in (0.25, 1.0, 2.0):
            cfg.beat_effect_wave_stiffness = stiffness
            offsets = [
                beatWaveTransform(
                    (BeatWave(ms / 1000, 1.0, QPointF()),), QPointF(), center, 40, 40
                )
                .map(center)
                .x()
                - center.x()
                for ms in range(0, 1200, 5)
            ]
            peaks.append(max(offsets))
            returns.append(max(i for i, x in enumerate(offsets) if x > 0.1))
            self.assertAlmostEqual(offsets[-1], 0)
        self.assertGreater(returns[0], returns[1])
        self.assertGreater(returns[1], returns[2])
        self.assertLess(max(peaks) - min(peaks), 0.5)

    def test_wave_uses_beat_strength_independently_of_flash(self) -> None:
        from core.beat_effects import beatWaves

        result = beat_this.BeatThisResult(
            'final0',
            4.0,
            (1.0, 1.5),
            (1.5,),
            (beat_this.BeatEvent(1.0, False, 0.5), beat_this.BeatEvent(1.5, True, 0.5)),
        )
        player = SimpleNamespace(isPlaying=lambda: True, getSmoothPosition=lambda: 1.6)
        ctx = SimpleNamespace(
            player=player, playing_manager=SimpleNamespace(beatThisResult=result)
        )
        cfg.beat_detection_enabled = True
        cfg.beat_effect_bg_flash_enabled = False
        cfg.beat_effect_wave_enabled = True
        cfg.beat_effect_wave_intensity = 0.6
        weak, strong = beatWaves(ctx).values()
        self.assertGreater(strong[1], weak[1])
        self.assertAlmostEqual(strong[0], 0.12)
        cfg.beat_effect_wave_enabled = False
        self.assertFalse(beatWaves(ctx))
        cfg.beat_effect_wave_enabled = True
        cfg.beat_effect_wave_intensity = 0.0
        self.assertFalse(beatWaves(ctx))
        cfg.beat_effect_wave_intensity = 1.0
        player.isPlaying = lambda: False
        self.assertFalse(beatWaves(ctx))

    def test_worker_peaks_and_downbeat_snapping(self) -> None:
        beat_logits = np.full(100, -1.0, dtype=np.float32)
        beat_logits[10] = 2.0
        beat_logits[50] = 3.0
        downbeat_logits = np.full(100, -1.0, dtype=np.float32)
        downbeat_logits[52] = 2.0
        beats = beat_this_worker._beats(beat_logits, downbeat_logits, np)
        self.assertEqual(
            beats,
            [
                {'time': 0.2, 'downbeat': False},
                {'time': 1.0, 'downbeat': True},
            ],
        )
        deduplicated = beat_this_worker._deduplicatePeaks(
            np.asarray([10.0, 11.0, 20.0]), np
        )
        np.testing.assert_allclose(deduplicated, [10.5, 20.0])

    def test_worker_chunk_starts(self) -> None:
        self.assertEqual(list(beat_this_worker._chunkStarts(100, np)), [-6])
        self.assertEqual(
            list(beat_this_worker._chunkStarts(3000, np)),
            [-6, 1482, 1506],
        )
        self.assertEqual(len(beat_this_worker._chunkStarts(0, np)), 0)

    def test_worker_streams_partial_and_final_beats(self) -> None:
        class FakeFrontend:
            def get_inputs(self) -> list[SimpleNamespace]:
                return [SimpleNamespace(name='audio', shape=[1, None])]

            def run(self, _names: Any, feeds: dict[str, Any]) -> list[Any]:
                samples = feeds['audio']
                frames = samples.shape[1] // beat_this_worker.HOP_SAMPLES + 1
                return [np.zeros((1, frames, 128), dtype=np.float32)]

        class FakeTracker:
            def get_inputs(self) -> list[SimpleNamespace]:
                return [SimpleNamespace(name='mel', shape=[1, None, 128])]

            def get_outputs(self) -> list[SimpleNamespace]:
                return [
                    SimpleNamespace(name='beat_logits'),
                    SimpleNamespace(name='downbeat_logits'),
                ]

            def run(self, _names: list[str], feeds: dict[str, Any]) -> list[np.ndarray]:
                frames = feeds['mel'].shape[1]
                beat = np.full((1, frames), -1.0, dtype=np.float32)
                downbeat = np.full((1, frames), -1.0, dtype=np.float32)
                beat[0, 1000] = 2.0
                downbeat[0, 1000] = 2.0
                return [beat, downbeat]

        audio = np.zeros(beat_this_worker.SAMPLE_RATE * 40, dtype=np.float32)
        events: list[dict[str, Any]] = []
        with patch.object(beat_this_worker, '_decodeAudio', return_value=audio):
            completed = beat_this_worker._processAudio(
                FakeFrontend(),
                FakeTracker(),
                'song.flac',
                events.append,
                lambda: False,
                np,
            )
        self.assertTrue(completed)
        self.assertEqual(
            [event['event'] for event in events],
            ['partial', 'partial', 'done'],
        )
        first_times = [beat['time'] for beat in events[0]['beats']]
        final_times = [beat['time'] for beat in events[-1]['beats']]
        self.assertEqual(first_times, [19.88])
        self.assertEqual(final_times, [19.88, 30.14])
        self.assertTrue(events[-1]['beats'][0]['downbeat'])
        self.assertTrue(events[-1]['beats'][1]['downbeat'])
        self.assertEqual(events[-1]['beats'][0]['noise'], 0.0)
        self.assertEqual(events[-1]['duration'], 40.0)

    def test_analyze_caches_by_model_song_and_audio(self) -> None:
        calls: list[str] = []
        partials: list[beat_this.BeatThisResult] = []
        song = SimpleNamespace(
            id='song-1',
            content_cache_hash='hash-a',
            getMusicPath=lambda: self.root / 'song.flac',
        )

        class FakeClient:
            def analyze(
                self,
                _key: tuple[str, str, str, str],
                audio_path: str,
                _cancelled: Any,
                on_partial: Any,
            ) -> dict[str, Any]:
                calls.append(audio_path)
                if on_partial is not None:
                    on_partial({
                        'duration': 2.5,
                        'beats': [{'time': 0.5, 'downbeat': True}],
                    })
                return {
                    'duration': 2.5,
                    'beats': [
                        {'time': 0.5, 'downbeat': True},
                        {'time': 1.0, 'downbeat': False},
                    ],
                }

        with (
            patch.object(beat_this, 'BEAT_THIS_DATA_DIR', self.root),
            patch.object(beat_this, 'isBeatThisReady', return_value=True),
            patch.object(
                beat_this,
                'getOnnxRuntimeHardware',
                return_value=SimpleNamespace(device='cpu'),
            ),
            patch.object(beat_this, 'runtimePath', return_value=self.root / 'runtime'),
            patch.object(beat_this, '_worker_client', FakeClient()),
        ):
            first = beat_this.analyzeBeatThis(
                song, 'final0', lambda: False, partials.append
            )
            self.assertIsNotNone(first)
            self.assertEqual(first.beats, (0.5, 1.0))
            self.assertEqual(first.downbeats, (0.5,))
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(partials), 1)
            self.assertEqual(partials[0].beats, (0.5,))
            self.assertEqual(partials[0].downbeats, (0.5,))
            second = beat_this.analyzeBeatThis(song, 'final0', lambda: False)
            self.assertEqual(second, first)
            self.assertEqual(len(calls), 1)
            song.content_cache_hash = 'hash-b'
            third = beat_this.analyzeBeatThis(song, 'final0', lambda: False)
            self.assertEqual(third, first)
            self.assertEqual(len(calls), 2)

    def test_worker_warmup_gates_on_config_and_readiness(self) -> None:
        with (
            patch.object(beat_this.cfg, 'beat_detection_enabled', False),
            patch.object(beat_this, '_worker_client') as client,
        ):
            self.assertFalse(beat_this.warmBeatThisWorker())
            client.warm.assert_not_called()
        with (
            patch.object(beat_this.cfg, 'beat_detection_enabled', True),
            patch.object(beat_this, 'isBeatThisReady', return_value=False),
            patch.object(beat_this, '_worker_client') as client,
        ):
            self.assertFalse(beat_this.warmBeatThisWorker())
            client.warm.assert_not_called()
        spec = self._spec('final0')
        with (
            patch.object(beat_this.cfg, 'beat_detection_enabled', True),
            patch.object(beat_this.cfg, 'beat_this_model', 'final0'),
            patch.object(beat_this, 'isBeatThisReady', return_value=True),
            patch.object(
                beat_this,
                'getOnnxRuntimeHardware',
                return_value=SimpleNamespace(device='cpu'),
            ),
            patch.object(beat_this, 'runtimePath', return_value=self.root / 'runtime'),
            patch.object(beat_this, '_worker_client') as client,
        ):
            client.warm.return_value = True
            self.assertTrue(beat_this.warmBeatThisWorker())
            client.warm.assert_called_once_with((
                str(self.root / 'runtime'),
                str(beat_this._frontendPath()),
                str(beat_this._modelPath(spec)),
                'cpu',
            ))

    def test_worker_warm_reuses_live_process_for_same_key(self) -> None:
        client = beat_this._BeatWorkerClient()
        key = ('runtime', 'frontend', 'model', 'cpu')
        client._process = SimpleNamespace(poll=lambda: None)  # type: ignore[assignment]
        client._key = key
        with patch.object(client, '_start') as start:
            self.assertTrue(client.warm(key))
            start.assert_not_called()

    def test_shutdown_prevents_new_analysis(self) -> None:
        client = beat_this._BeatWorkerClient()
        key = ('runtime', 'frontend', 'model', 'cpu')
        client.shutdown()
        with patch.object(client, '_start') as start:
            self.assertFalse(client.warm(key))
            self.assertIsNone(client.analyze(key, 'song.wav', lambda: False, None))
            start.assert_not_called()

    def test_install_probe_has_a_timeout(self) -> None:
        with patch.object(beat_this.subprocess, 'run') as run:
            run.return_value.stdout = b'ok'
            run.return_value.returncode = 0
            self.assertEqual(beat_this._runWorker(['--probe']), 'ok')
            self.assertEqual(run.call_args.kwargs['timeout'], 180)

    def test_install_downloads_files_and_writes_manifest(self) -> None:
        spec = self._spec('small0')
        client = beat_this._BeatWorkerClient()
        events: list[tuple[str, float]] = []
        siblings = {
            beat_this.BEAT_THIS_FRONTEND_FILE: {'size': 5},
            spec.file: {'size': 10},
        }

        def fake_download(
            url: str,
            destination: Path,
            progress: Any = None,
            sha256: str | None = None,
            size: int | None = None,
            detail: Any = None,
            proxies: dict[str, str] | None = None,
        ) -> None:
            self.assertEqual(detail, details.append)
            self.assertTrue(
                url.endswith(beat_this.BEAT_THIS_FRONTEND_FILE) or spec.file in url
            )
            destination.write_bytes(b'x' * (size or 1))
            if callable(progress):
                progress(1.0)

        with (
            patch.object(beat_this, '_worker_client', client),
            patch.object(beat_this, 'BEAT_THIS_DATA_DIR', self.root),
            patch.object(beat_this, '_hfSiblings', return_value=('rev', siblings)),
            patch.object(beat_this, 'downloadFile', side_effect=fake_download),
            patch.object(beat_this, 'isOnnxRuntimeReady', return_value=True),
            patch.object(
                beat_this,
                'getOnnxRuntimeHardware',
                return_value=SimpleNamespace(device='cpu'),
            ),
            patch.object(beat_this, 'runtimePath', return_value=self.root / 'runtime'),
            patch.object(beat_this, '_runWorker', return_value='ok') as worker,
            patch.object(beat_this, 'shutil') as shutil_mock,
        ):
            shutil_mock.disk_usage.return_value = SimpleNamespace(free=1024**4)
            details: list[Any] = []
            beat_this.installBeatThis(
                'small0',
                lambda message, fraction: events.append((message, fraction)),
                details.append,
            )
            self.assertTrue(beat_this.isBeatThisModelReady('small0'))
            self.assertTrue(
                any(message == beat_this.PROGRESS_READY for message, _ in events)
            )
            self.assertIn('--probe', worker.call_args.args[0])
            manifest = json.loads(
                (beat_this._modelDir(spec) / '.ready.json').read_text(encoding='utf-8')
            )
            self.assertEqual(manifest['model'], 'small0')
            self.assertEqual(manifest['files'][spec.file], 10)
            self.assertEqual(manifest['frontend'], 5)
            key = ('runtime', 'frontend', 'small0', 'cpu')
            with patch.object(client, '_start') as start:
                self.assertTrue(client.warm(key))
                start.assert_called_once_with(key)


if __name__ == '__main__':
    unittest.main()
