from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, override
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core import lyrics_recognition as recognition
from core import models
from core.config import cfg
from core.lyric_formats import parseYrc
from core.lyrics import YRCLyricParser
from core.models import ArtistInfo, SongInfo, SongStorable


class RecognitionLyricsTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(recognition, 'RECOGNITION_DATA_DIR', Path(self.temp.name)).start()
        patch.object(recognition, 'MODELS_DIR', Path(self.temp.name) / 'models').start()
        patch.object(cfg, 'local_lyrics_enabled', False).start()
        patch.object(cfg, 'local_lyrics_provider', 'whisper').start()
        patch.object(cfg, 'local_lyrics_whisper_model', 'tiny-int8').start()
        patch.object(cfg, 'local_lyrics_qwen_model', 'qwen3-asr-0.6b-q8').start()
        self.hardware = SimpleNamespace(
            runtime_package='onnxruntime',
            runtime_label='ONNX Runtime CPU',
            device='cpu',
            description='CPU',
            ram_gb=16.0,
            vram_mb=0,
            cores=8,
        )
        patch.object(
            recognition, 'getOnnxRuntimeHardware', return_value=self.hardware
        ).start()
        self.song = SongStorable(
            SongInfo(
                name='Local song',
                artists=[ArtistInfo(id=1, name='Singer')],
                id='123',
                privilege=0,
                duration=10000,
            )
        )
        self.result = {
            'segments': [
                {
                    'start': 1.0,
                    'end': 3.5,
                    'text': ' Hello world!',
                    'words': [
                        {'word': ' Hello', 'start': 1.25, 'end': 1.7},
                        {'word': ' world!', 'start': 2.1, 'end': 3.25},
                    ],
                }
            ]
        }

    def test_word_timestamps_round_trip_into_existing_lyric_objects(self) -> None:
        lyrics = recognition.recognitionResultToLyrics(self.result)
        parser = YRCLyricParser()
        parser.cur = lyrics['yrc_lyric']
        parser.parse()
        self.assertTrue(parser.hasYrcTiming())
        self.assertEqual(len(parser.parsed), 1)
        line = parser.parsed[0]
        self.assertEqual(line.content, 'Hello world!')
        self.assertAlmostEqual(line.time, 1.25)
        self.assertAlmostEqual(line.duration, 2.0)
        self.assertEqual([word.char for word in line.chars], ['Hello', ' world!'])
        self.assertAlmostEqual(line.chars[1].start, 2.1)
        self.assertAlmostEqual(line.chars[1].duration, 1.15)
        self.assertEqual(lyrics['translated_lyric'], '')
        self.assertEqual(lyrics['ytlrc_lyric'], '')
        self.assertIn('[00:01.250]Hello world!', lyrics['lyric'])

    def test_cjk_words_preserve_timing(self) -> None:
        self.result['segments'][0]['words'] = [
            {'word': '你好', 'start': 1.0, 'end': 1.5},
            {'word': '世界', 'start': 1.6, 'end': 2.0},
        ]
        lyrics = recognition.recognitionResultToLyrics(self.result)
        self.assertEqual(
            lyrics['yrc_lyric'], '[1000,1000](1000,500,0)你好(1600,400,0)世界'
        )

    def test_zero_duration_and_overlapping_words_keep_all_recognized_text(self) -> None:
        self.result['segments'][0]['words'] = [
            {'word': ' One', 'start': 1.0, 'end': 4.0},
            {'word': ' two', 'start': 1.8, 'end': 1.9},
            {'word': ' three', 'start': 2.0, 'end': 2.0},
            {'word': ' four', 'start': 2.0, 'end': 3.0},
        ]
        lyrics = recognition.recognitionResultToLyrics(self.result)
        parser = YRCLyricParser()
        parser.cur = lyrics['yrc_lyric']
        parser.parse()
        self.assertEqual(parser.parsed[0].content, 'One two three four')
        self.assertEqual(parser.parsed[0].duration, 3.0)
        self.assertEqual(parser.parsed[0].chars[1].start, 1.8)
        self.assertEqual(parser.parsed[0].chars[2].duration, 0.0)

    def test_missing_and_invalid_word_timing_is_not_fabricated(self) -> None:
        self.result['segments'].append({'start': 4, 'end': 5, 'text': 'Untimed'})
        self.result['segments'][0]['words'].extend([
            {'word': 'bad', 'start': float('nan'), 'end': 9},
            {'word': 'reverse', 'start': 8, 'end': 7},
        ])
        lyrics = recognition.recognitionResultToLyrics(self.result)
        self.assertNotIn('Untimed', lyrics['lyric'])
        self.assertNotIn('bad', lyrics['lyric'])
        self.assertNotIn('reverse', lyrics['lyric'])

    def test_unaligned_streaming_segment_is_rendered_as_progressive_preview(
        self,
    ) -> None:
        lyrics = recognition.recognitionResultToLyrics({
            'segments': [
                {
                    'start': 0.0,
                    'end': 2.0,
                    'text': 'Streaming 你好',
                    'words': [],
                    'unaligned': True,
                }
            ]
        })
        self.assertIn('Streaming 你好', lyrics['lyric'])
        lines = parseYrc(lyrics['yrc_lyric'])
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].text, 'Streaming 你好')
        self.assertEqual(lines[0].start, 0)
        self.assertEqual(lines[0].end, 2000)
        self.assertTrue(lines[0].words)

    def test_long_segments_split_without_losing_words_or_changing_timestamps(
        self,
    ) -> None:
        words = [
            {
                'word': f' word{index}',
                'start': 30 + index * 0.4,
                'end': 30 + index * 0.4 + (0.32 if index % 2 else 0.4),
            }
            for index in range(80)
        ]
        result = {'segments': [self.result['segments'][0], {'words': words}]}
        lyrics = recognition.recognitionResultToLyrics(result)
        lines = parseYrc(lyrics['yrc_lyric'])
        self.assertEqual(lines[0].text, 'Hello world!')
        self.assertGreater(len(lines), 8)
        self.assertTrue(all(len(line.text) <= 56 for line in lines))
        self.assertTrue(all(line.end - line.start <= 6500 for line in lines))
        self.assertEqual(
            [
                (word.text.strip(), word.start, word.end)
                for line in lines[1:]
                for word in line.words
            ],
            [
                (
                    word['word'].strip(),
                    round(word['start'] * 1000),
                    round(word['end'] * 1000),
                )
                for word in words
            ],
        )
        self.assertEqual(len(lyrics['lyric'].splitlines()), len(lines))

    def test_pauses_and_sentence_punctuation_form_lyric_lines(self) -> None:
        lyrics = recognition.recognitionResultToLyrics({
            'segments': [
                {
                    'words': [
                        {'word': 'We', 'start': 0.0, 'end': 0.5},
                        {'word': ' wait', 'start': 0.5, 'end': 1.0},
                        {'word': ' You', 'start': 1.8, 'end': 2.3},
                        {'word': ' sing?', 'start': 2.3, 'end': 3.0},
                        {'word': ' Then', 'start': 3.0, 'end': 3.5},
                        {'word': ' dance', 'start': 3.5, 'end': 4.0},
                    ]
                }
            ]
        })
        lines = parseYrc(lyrics['yrc_lyric'])
        self.assertEqual(
            [line.text for line in lines], ['We wait', 'You sing?', 'Then dance']
        )
        self.assertEqual([line.start for line in lines], [0, 1800, 3000])

    def test_long_line_prefers_a_comma_boundary(self) -> None:
        text = (
            'Every night we walk together, the lights are shining over the quiet town'
        )
        lyrics = recognition.recognitionResultToLyrics({
            'segments': [
                {
                    'words': [
                        {
                            'word': ' ' + word,
                            'start': index * 0.3,
                            'end': (index + 1) * 0.3,
                        }
                        for index, word in enumerate(text.split())
                    ]
                }
            ]
        })
        lines = parseYrc(lyrics['yrc_lyric'])
        self.assertEqual(lines[0].text, 'Every night we walk together,')
        self.assertEqual(' '.join(line.text for line in lines), text)

    def test_continuous_cjk_lyrics_use_shorter_lines_without_splitting_words(
        self,
    ) -> None:
        words = ['星光', '落在', '安静', '街道', '我们', '慢慢', '走过'] * 8
        lyrics = recognition.recognitionResultToLyrics({
            'segments': [
                {
                    'words': [
                        {'word': word, 'start': index * 0.15, 'end': (index + 1) * 0.15}
                        for index, word in enumerate(words)
                    ]
                }
            ]
        })
        lines = parseYrc(lyrics['yrc_lyric'])
        self.assertGreater(len(lines), 1)
        self.assertTrue(all(len(line.text) <= 28 for line in lines))
        self.assertEqual([word.text for line in lines for word in line.words], words)

    def test_slow_words_split_by_duration_without_retiming_a_held_note(self) -> None:
        words = [
            {'word': ' ' + text, 'start': index * 2.5, 'end': (index + 1) * 2.5}
            for index, text in enumerate(['we', 'sing', 'on', 'and', 'on', 'again'])
        ]
        words.append({'word': ' Stay', 'start': 15.0, 'end': 25.0})
        lines = parseYrc(
            recognition.recognitionResultToLyrics({'segments': [{'words': words}]})[
                'yrc_lyric'
            ]
        )
        self.assertEqual(
            [line.text for line in lines], ['we sing', 'on and', 'on again', 'Stay']
        )
        self.assertEqual(
            (lines[-1].words[0].start, lines[-1].words[0].end), (15000, 25000)
        )

    def test_old_long_line_cache_is_reflowed_without_running_worker(self) -> None:
        text = ' '.join(f'word{index}' for index in range(60))
        path = recognition._lyricCachePath(self.song, 'whisper', 'tiny-int8')
        path.parent.mkdir(parents=True)
        data = {
            'pipeline': recognition.RECOGNITION_PIPELINE_VERSION,
            'complete': True,
            'provider': 'whisper',
            'model': 'tiny-int8',
            'song_id': str(self.song.id),
            'audio_hash': self.song.content_cache_hash,
            'lyrics': {
                'lyric': '[00:00.000]' + text,
                'yrc_lyric': '[0,24000]'
                + ''.join(
                    f'({index * 400},400,0) {word}'
                    for index, word in enumerate(text.split())
                ),
                'translated_lyric': '',
                'ytlrc_lyric': '',
            },
        }
        path.write_text(json.dumps(data), encoding='utf-8')
        before = path.read_bytes()
        with patch.object(recognition, '_runWorker') as worker:
            lyrics = recognition.transcribeLyrics(
                self.song, 'whisper', 'tiny-int8', lambda: False
            )
        worker.assert_not_called()
        self.assertIsNotNone(lyrics)
        assert lyrics is not None
        lines = parseYrc(lyrics['yrc_lyric'])
        self.assertGreater(len(lines), 1)
        self.assertTrue(all(len(line.text) <= 56 for line in lines))
        self.assertEqual(' '.join(line.text for line in lines), text)
        self.assertEqual(recognition._splitRecognitionLines(lines), lines)
        self.assertTrue(
            recognition.hasRecognitionLyrics(self.song, 'whisper', 'tiny-int8')
        )
        self.assertEqual(path.read_bytes(), before)

    def test_models_have_distinct_catalog_and_performance_fields(self) -> None:
        keys = {
            (model.provider, model.name) for model in recognition.RECOGNITION_MODELS
        }
        self.assertEqual(len(keys), len(recognition.RECOGNITION_MODELS))
        whisper_models = recognition.recognitionModels('whisper')
        qwen_models = recognition.recognitionModels('qwen3_asr')
        self.assertGreaterEqual(len(whisper_models), 5)
        self.assertGreaterEqual(len(qwen_models), 6)
        self.assertTrue(
            {
                'qwen3-asr-0.6b-q8',
                'qwen3-asr-1.7b-q8',
                'qwen3-asr-0.6b-int8',
                'qwen3-asr-1.7b-int8',
            }
            <= {model.name for model in qwen_models}
        )
        variants = [(model.repository, model.quantization) for model in whisper_models]
        self.assertEqual(len(variants), len(set(variants)))
        self.assertGreaterEqual(len({model.repository for model in whisper_models}), 5)
        for model in recognition.RECOGNITION_MODELS:
            self.assertGreater(model.size_mb, 0)
            self.assertGreater(model.ram_gb, 0)
            self.assertGreater(model.vram_gb, 0)
            self.assertIn(model.speed, ('very_fast', 'fast', 'medium', 'slow'))
            self.assertIn(model.quality, ('basic', 'good', 'high'))
            self.assertNotIn('.en', model.repository)

    def test_auto_model_uses_hardware_recommendation(self) -> None:
        self.assertEqual(
            recognition.getRecognitionModel('whisper', 'auto').name, 'small-int8'
        )
        self.assertEqual(
            recognition.getRecognitionModel('qwen3_asr', 'auto').name,
            'qwen3-asr-0.6b-int8',
        )
        self.assertEqual(
            recognition.getRecognitionModel('qwen3_asr', 'invalid').name,
            'qwen3-asr-0.6b-int8',
        )
        cuda_hardware = SimpleNamespace(
            runtime_package='onnxruntime-gpu',
            runtime_label='ONNX Runtime CUDA 12',
            device='cuda',
            description='GPU',
            ram_gb=16.0,
            vram_mb=8192,
            cores=8,
        )
        with patch.object(
            recognition, 'getOnnxRuntimeHardware', return_value=cuda_hardware
        ):
            self.assertEqual(
                recognition.getRecognitionModel('whisper', 'auto').name,
                'large-v3-turbo-q4',
            )
            self.assertEqual(
                recognition.getRecognitionModel('qwen3_asr', 'auto').name,
                'qwen3-asr-1.7b-q8',
            )
        self.assertEqual(recognition.providerLabel('whisper'), 'Whisper')
        self.assertEqual(recognition.providerLabel('qwen3_asr'), 'Qwen3-ASR')

    def test_engine_mode_hides_network_lyrics_without_altering_them(self) -> None:
        with patch.object(SongStorable, 'getLyricPath') as network_path:
            cfg.local_lyrics_enabled = True
            self.assertEqual(self.song.getLyrics()['lyric'], '')
            network_path.assert_not_called()

    def test_recognized_lyrics_are_not_reused_as_stored_lyrics(self) -> None:
        lyrics = recognition.recognitionResultToLyrics(self.result)
        recognition.writeRecognitionLyrics(
            self.song, 'whisper', 'tiny-int8', self.result
        )
        with patch.object(models, 'LYRIC_DATA_DIR', self.temp.name):
            self.song.writeLyrics(lyrics['lyric'], '', lyrics['yrc_lyric'])
            self.assertEqual(self.song.getLyrics()['lyric'], '')
            self.assertEqual(self.song.getStoredLyrics()['yrc_lyric'], '')
            cfg.local_lyrics_whisper_model = 'base-int8'
            self.assertEqual(self.song.getStoredLyrics()['yrc_lyric'], '')

    def test_unrelated_stored_lyrics_survive_disabled_recognition(self) -> None:
        recognition.writeRecognitionLyrics(
            self.song, 'whisper', 'tiny-int8', self.result
        )
        with patch.object(models, 'LYRIC_DATA_DIR', self.temp.name):
            self.song.writeLyrics('[00:04.000]Online line', '', '')
            self.assertEqual(self.song.getLyrics()['lyric'], '[00:04.000]Online line')

    def test_offline_mode_does_not_start_network_lyric_tasks(self) -> None:
        from core import lyric_sources

        cfg.local_lyrics_enabled = True
        with patch.object(lyric_sources, '_tasks') as tasks:
            self.assertEqual(
                list(lyric_sources.iterLyricUpdates('Song', 'Singer', '123', 10000)),
                [],
            )
            tasks.assert_not_called()

    def test_caches_are_separate_for_each_provider_and_model(self) -> None:
        recognition.writeRecognitionLyrics(
            self.song, 'whisper', 'tiny-int8', self.result
        )
        self.assertTrue(
            recognition.hasRecognitionLyrics(self.song, 'whisper', 'tiny-int8')
        )
        self.assertFalse(
            recognition.hasRecognitionLyrics(self.song, 'whisper', 'base-int8')
        )
        self.assertFalse(
            recognition.hasRecognitionLyrics(
                self.song, 'qwen3_asr', 'qwen3-asr-0.6b-q8'
            )
        )
        cfg.local_lyrics_enabled = True
        cfg.local_lyrics_provider = 'whisper'
        cfg.local_lyrics_whisper_model = 'tiny-int8'
        self.assertIn('Hello', self.song.getLyrics()['lyric'])
        cfg.local_lyrics_provider = 'qwen3_asr'
        self.assertEqual(self.song.getLyrics()['lyric'], '')
        cfg.local_lyrics_provider = 'whisper'
        cfg.local_lyrics_whisper_model = 'base-int8'
        self.assertEqual(self.song.getLyrics()['lyric'], '')

    def test_empty_recognition_is_cached(self) -> None:
        recognition.writeRecognitionLyrics(
            self.song, 'whisper', 'tiny-int8', {'segments': []}
        )
        self.assertTrue(
            recognition.hasRecognitionLyrics(self.song, 'whisper', 'tiny-int8')
        )
        self.assertEqual(
            recognition.readRecognitionLyrics(self.song, 'whisper', 'tiny-int8')[
                'lyric'
            ],
            '',
        )

    def test_previous_pipeline_cache_is_ignored(self) -> None:
        path = recognition._lyricCachePath(self.song, 'whisper', 'tiny-int8')
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({
                'pipeline': recognition.RECOGNITION_PIPELINE_VERSION - 1,
                'complete': True,
                'provider': 'whisper',
                'model': 'tiny-int8',
                'song_id': str(self.song.id),
                'audio_hash': self.song.content_cache_hash,
                'lyrics': recognition.recognitionResultToLyrics(self.result),
            }),
            encoding='utf-8',
        )
        self.assertFalse(
            recognition.hasRecognitionLyrics(self.song, 'whisper', 'tiny-int8')
        )
        self.assertEqual(
            recognition.readRecognitionLyrics(self.song, 'whisper', 'tiny-int8')[
                'lyric'
            ],
            '',
        )

    def test_partial_recognition_cache_is_not_marked_complete(self) -> None:
        recognition.writeRecognitionLyrics(
            self.song, 'whisper', 'tiny-int8', self.result, complete=False
        )
        self.assertFalse(
            recognition.hasRecognitionLyrics(self.song, 'whisper', 'tiny-int8')
        )
        self.assertIn(
            'Hello',
            recognition.readRecognitionLyrics(self.song, 'whisper', 'tiny-int8')[
                'lyric'
            ],
        )

    def test_worker_forwards_replacements_before_process_exit(self) -> None:
        segment = {'start': 1, 'end': 2, 'text': 'word', 'words': []}
        records = [{'segments': [segment]}, {'segments': []}]
        lines = '\n'.join(json.dumps(record) for record in records) + '\n'
        process = MagicMock()
        process.stdout = StringIO(lines)
        process.stderr = io.BytesIO(b'')
        process.returncode = 0
        process.poll.return_value = 0
        process.__enter__.return_value = process
        segments: list[dict[str, object]] = []

        def receive(result: dict[str, Any]) -> None:
            process.wait.assert_not_called()
            segments.append(result)

        with patch.object(recognition.subprocess, 'Popen', return_value=process):
            output = recognition._runWorker('whisper_worker.py', [], on_result=receive)

        self.assertEqual(segments, records)
        self.assertEqual(output, lines)

    def test_worker_error_decodes_mixed_utf16_and_utf8_output(self) -> None:
        process = MagicMock()
        process.stdout = io.BytesIO(b'')
        process.stderr = io.BytesIO(
            '\x1b[33mwarning\n'.encode('utf-16-le')
            + b'Traceback (most recent call last):\nRuntimeError: boom\n'
        )
        process.returncode = 1
        process.poll.return_value = 1
        process.__enter__.return_value = process
        with patch.object(recognition.subprocess, 'Popen', return_value=process):
            with self.assertRaises(RuntimeError) as context:
                recognition._runWorker('whisper_worker.py', [])
        message = str(context.exception)
        self.assertTrue(message.startswith('Traceback (most recent call last):'))
        self.assertIn('RuntimeError: boom', message)
        self.assertNotIn('\x1b', message)
        self.assertNotIn('\x00', message)

    def test_changed_audio_invalidates_recognition(self) -> None:
        self.song.content_cache_hash = 'first-audio'
        recognition.writeRecognitionLyrics(
            self.song, 'whisper', 'tiny-int8', self.result
        )
        self.song.content_cache_hash = 'replacement-audio'
        self.assertFalse(
            recognition.hasRecognitionLyrics(self.song, 'whisper', 'tiny-int8')
        )

    def test_cancelled_recognition_never_starts_a_worker(self) -> None:
        with patch.object(recognition, '_runWorker') as worker:
            self.assertIsNone(
                recognition.transcribeLyrics(
                    self.song, 'whisper', 'tiny-int8', lambda: True
                )
            )
            worker.assert_not_called()

    def test_transcription_emits_cumulative_lyrics_before_completion(self) -> None:
        segments = [
            {
                'start': 0.0,
                'end': 1.0,
                'text': ' First',
                'words': [{'word': ' First', 'start': 0.0, 'end': 0.5}],
            },
            {
                'start': 1.0,
                'end': 2.0,
                'text': ' second',
                'words': [{'word': ' second', 'start': 1.0, 'end': 1.5}],
            },
        ]
        updates: list[dict[str, str]] = []

        def run_worker(
            worker_name: str,
            arguments: list[str],
            cancelled: Any = None,
            on_result: Any = None,
        ) -> str:
            self.assertEqual(worker_name, 'whisper_worker.py')
            on_result({'segments': segments[:1]})
            self.assertFalse(
                recognition.hasRecognitionLyrics(self.song, 'whisper', 'tiny-int8')
            )
            self.assertEqual(
                len(
                    recognition.readRecognitionLyrics(
                        self.song, 'whisper', 'tiny-int8'
                    )['yrc_lyric'].splitlines()
                ),
                1,
            )
            on_result({'segments': segments})
            self.assertFalse(
                recognition.hasRecognitionLyrics(self.song, 'whisper', 'tiny-int8')
            )
            self.assertEqual(
                len(
                    recognition.readRecognitionLyrics(
                        self.song, 'whisper', 'tiny-int8'
                    )['yrc_lyric'].splitlines()
                ),
                2,
            )
            Path(arguments[-1]).write_text(
                json.dumps({'segments': segments}), encoding='utf-8'
            )
            return ''

        with (
            patch.object(recognition, 'isEngineReady', return_value=True),
            patch.object(SongStorable, 'getMusicPath', return_value='local.wav'),
            patch.object(recognition, '_runWorker', side_effect=run_worker),
        ):
            result = recognition.transcribeLyrics(
                self.song, 'whisper', 'tiny-int8', lambda: False, updates.append
            )

        self.assertIsNotNone(result)
        self.assertEqual(len(updates), 2)
        self.assertEqual(len(updates[0]['yrc_lyric'].splitlines()), 1)
        self.assertEqual(len(updates[1]['yrc_lyric'].splitlines()), 2)
        self.assertTrue(
            recognition.hasRecognitionLyrics(self.song, 'whisper', 'tiny-int8')
        )
        assert result is not None
        self.assertEqual(result['yrc_lyric'], updates[-1]['yrc_lyric'])

    def test_stream_replaces_mistakes_and_retracts_empty_results(self) -> None:
        updates: list[dict[str, str]] = []

        def run_worker(
            worker_name: str,
            arguments: list[str],
            cancelled: Any = None,
            on_result: Any = None,
        ) -> str:
            on_result(self.result)
            on_result({'segments': []})
            corrected = {
                'segments': [
                    {
                        'words': [{'word': 'Corrected', 'start': 1.0, 'end': 3.0}],
                    }
                ],
            }
            on_result(corrected)
            self.assertFalse(
                recognition.hasRecognitionLyrics(self.song, 'whisper', 'tiny-int8')
            )
            self.assertNotIn('Hello', updates[-1]['lyric'])
            self.assertEqual(len(updates[-1]['yrc_lyric'].splitlines()), 1)
            Path(arguments[-1]).write_text(json.dumps(corrected), encoding='utf-8')
            return ''

        with (
            patch.object(recognition, 'isEngineReady', return_value=True),
            patch.object(SongStorable, 'getMusicPath', return_value='local.wav'),
            patch.object(recognition, '_runWorker', side_effect=run_worker),
        ):
            result = recognition.transcribeLyrics(
                self.song, 'whisper', 'tiny-int8', lambda: False, updates.append
            )
        self.assertEqual(len(updates), 3)
        self.assertEqual(updates[1]['yrc_lyric'], '')
        self.assertEqual(result, updates[-1])
        self.assertTrue(
            recognition.hasRecognitionLyrics(self.song, 'whisper', 'tiny-int8')
        )

    def test_qwen_transcription_streams_partial_preview_and_final_alignment(
        self,
    ) -> None:
        updates: list[dict[str, str]] = []
        segments = [
            {
                'start': 0.0,
                'end': 2.0,
                'text': 'Hello',
                'words': [],
                'unaligned': True,
            }
        ]
        final = {
            'segments': [
                {
                    'start': 0.0,
                    'end': 2.0,
                    'text': 'Hello',
                    'words': [{'word': 'Hello', 'start': 0.1, 'end': 1.5}],
                }
            ]
        }

        def run_worker(
            worker_name: str,
            arguments: list[str],
            cancelled: Any = None,
            on_result: Any = None,
        ) -> str:
            self.assertEqual(worker_name, 'qwen_worker.py')
            self.assertEqual(arguments[2], str(recognition._alignerDir()))
            on_result({'segments': segments})
            on_result({'segments': segments, 'final': True})
            Path(arguments[-1]).write_text(json.dumps(final), encoding='utf-8')
            return ''

        with (
            patch.object(recognition, 'isEngineReady', return_value=True),
            patch.object(SongStorable, 'getMusicPath', return_value='local.m4a'),
            patch.object(recognition, '_runWorker', side_effect=run_worker),
            patch.object(
                recognition.time,
                'monotonic',
                side_effect=[0.0, 0.01, 0.2, 0.25, 0.4],
            ),
        ):
            result = recognition.transcribeLyrics(
                self.song,
                'qwen3_asr',
                'qwen3-asr-0.6b-q8',
                lambda: False,
                updates.append,
            )
        self.assertIsNotNone(result)
        self.assertGreaterEqual(len(updates), 2)
        self.assertIn('Hello', updates[0]['lyric'])
        assert result is not None
        self.assertIn('(100,1400,0)Hello', result['yrc_lyric'])

    def test_model_manifest_validation_rejects_incomplete_files(self) -> None:
        model_dir = Path(self.temp.name) / 'models' / 'whisper' / 'tiny-int8'
        model_dir.mkdir(parents=True)
        (model_dir / 'config.json').write_text('{}', encoding='utf-8')
        self.assertFalse(recognition.isModelReady('whisper', 'tiny-int8'))
        with patch.object(recognition, 'isOnnxRuntimeReady', return_value=True):
            self.assertFalse(recognition.isModelReady('whisper', 'tiny-int8'))
            self.assertFalse(
                recognition.isEngineReady('qwen3_asr', 'qwen3-asr-0.6b-q8')
            )


if __name__ == '__main__':
    unittest.main()
