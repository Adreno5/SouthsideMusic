from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, override

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core import qwen_worker


def _write_synthetic_tokenizer(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    vocab = {qwen_worker._BYTE_ENCODER[byte]: byte for byte in range(256)}
    added = {
        '1000': '<|endoftext|>',
        '1001': '<|im_start|>',
        '1002': '<|im_end|>',
        '1003': '<|audio_start|>',
        '1004': '<|audio_end|>',
        '1005': '<|audio_pad|>',
        '1006': '<asr_text>',
    }
    config = {
        'eos_token': '<|im_end|>',
        'added_tokens_decoder': {
            token_id: {'content': content, 'special': True}
            for token_id, content in added.items()
        },
        'additional_special_tokens': list(added.values()),
    }
    (directory / 'vocab.json').write_text(
        json.dumps(vocab, ensure_ascii=False), encoding='utf-8'
    )
    (directory / 'merges.txt').write_text('', encoding='utf-8')
    (directory / 'tokenizer_config.json').write_text(
        json.dumps(config), encoding='utf-8'
    )


def _write_synthetic_aligner(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'alignment-model.int8.onnx').write_bytes(b'fake')
    settings = {
        'audio_start_token_id': 900,
        'audio_end_token_id': 901,
        'timestamp_token_id': 902,
        'pad_token_id': 0,
        'timestamp_segment_time': 10,
        'max_sequence_length': 512,
        'max_audio_samples': 16000 * 400,
    }
    (directory / 'alignment.json').write_text(json.dumps(settings), encoding='utf-8')
    lines = []
    for byte in range(256):
        token = qwen_worker._BYTE_ENCODER[byte]
        lines.append(f'{token} {byte}')
    (directory / 'vocab.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')


class QwenWorkerTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tokenizer_dir = self.root / 'tokenizer'
        _write_synthetic_tokenizer(self.tokenizer_dir)
        self.aligner_dir = self.root / 'aligner'
        _write_synthetic_aligner(self.aligner_dir)

    def test_tokenizer_encodes_prompt_and_decodes_streaming_utf8(self) -> None:
        tokenizer = qwen_worker._QwenTokenizer(self.tokenizer_dir)
        self.assertEqual(tokenizer.special_id('<|audio_pad|>'), 1005)
        self.assertEqual(tokenizer.asr_text_id, 1006)
        self.assertIn(1001, tokenizer.prompt_before)
        self.assertEqual(tokenizer.audio_pad_id, 1005)
        self.assertNotIn(1005, tokenizer.prompt_before)
        self.assertIn(1003, tokenizer.prompt_before)
        self.assertEqual(tokenizer.prompt_after[0], 1004)
        self.assertIn(1002, tokenizer.prompt_after)
        self.assertIn(1001, tokenizer.prompt_after)
        h_id = tokenizer.token_to_id[qwen_worker._BYTE_ENCODER[ord('h')]]
        i_id = tokenizer.token_to_id[qwen_worker._BYTE_ENCODER[ord('i')]]
        self.assertEqual(tokenizer.encode('hi'), [h_id, i_id])
        decoder = qwen_worker._IncrementalDecoder()
        self.assertEqual(decoder.feed(h_id, tokenizer), 'h')
        self.assertEqual(decoder.feed(i_id, tokenizer), 'i')
        utf8 = '你'.encode('utf-8')
        ids = [tokenizer.token_to_id[qwen_worker._BYTE_ENCODER[byte]] for byte in utf8]
        pieces = [decoder.feed(token_id, tokenizer) for token_id in ids]
        self.assertEqual(''.join(pieces), '你')
        self.assertEqual(pieces[0], '')
        self.assertEqual(pieces[1], '')
        self.assertEqual(pieces[2], '你')

    def test_groups_and_token_times_attach_punctuation_to_previous_word(self) -> None:
        groups = qwen_worker._groups([' Hello', ' world', '!', '你', '好'])
        self.assertEqual(
            groups,
            [
                (0, 0, 'Hello'),
                (1, 1, 'world'),
                (3, 3, '你'),
                (4, 4, '好'),
            ],
        )
        ms = np.array([100, 500, 600, 900, 1200, 1300, 1300, 1800], dtype=np.int64)
        starts, ends = qwen_worker._token_times(groups, 5, ms)
        assert starts is not None and ends is not None
        self.assertEqual(starts, [0.1, 0.6, 0.6, 1.2, 1.3])
        self.assertEqual(ends, [0.5, 0.9, 0.9, 1.3, 1.8])

    def test_fix_timestamps_repairs_non_monotonic_gaps(self) -> None:
        original = np.array([0, 100, 50, 300, 400], dtype=np.int64)
        fixed = qwen_worker._fix_timestamps(original)
        self.assertTrue(np.all(fixed[:-1] <= fixed[1:]))
        self.assertEqual(len(fixed), len(original))

    def test_extract_features_shapes_and_token_count_formula(self) -> None:
        audio = np.zeros(16000, dtype=np.float32)
        features, frames = qwen_worker._extract_features(audio)
        self.assertEqual(frames, 100)
        self.assertEqual(features.shape, (100, 128))
        self.assertEqual(features.dtype, np.float32)
        self.assertTrue(np.all(np.isfinite(features)))
        self.assertEqual(qwen_worker._feat_to_audio_tokens_len(100, 100), 13)
        self.assertEqual(qwen_worker._feat_to_audio_tokens_len(150, 100), 20)
        self.assertEqual(qwen_worker._feat_to_audio_tokens_len(0, 100), 0)
        short_features, short_frames = qwen_worker._extract_features(
            np.zeros(8000, dtype=np.float32)
        )
        self.assertEqual(short_frames, 50)
        self.assertEqual(short_features.shape, (50, 128))

    def test_segment_audio_splits_long_audio_and_keeps_bounds(self) -> None:
        rng = np.random.default_rng(7)
        audio = rng.normal(0, 0.1, 16000 * 25).astype(np.float32)
        regions = qwen_worker._segment_audio(audio)
        self.assertGreaterEqual(len(regions), 2)
        self.assertEqual(regions[0][0], 0)
        self.assertEqual(regions[-1][1], len(audio))
        self.assertTrue(all(0 < end - start <= 20 * 16000 for start, end in regions))
        for (_, previous_end), (next_start, _) in zip(
            regions, regions[1:], strict=False
        ):
            self.assertEqual(previous_end, next_start)
        short = np.zeros(16000 * 5, dtype=np.float32)
        self.assertEqual(qwen_worker._segment_audio(short), [(0, len(short))])

    def test_fallback_times_and_words_from_alignment(self) -> None:
        starts, ends = qwen_worker._fallback_times(['a', '', 'bc'], 3.0)
        self.assertEqual(starts, [0.0, 0.0, 1.5])
        self.assertEqual(ends, [1.5, 0.0, 3.0])
        words = qwen_worker._words_from_alignment(
            ['', ' Hello', '', ' world', '!'],
            None,
            None,
            5.0,
            2.5,
        )
        self.assertEqual([word['word'] for word in words], ['Hello', ' world', '!'])
        self.assertEqual(words[0]['start'], 5.0)
        self.assertEqual(words[-1]['end'], 7.5)

    def test_aligner_returns_token_times_from_fake_session(self) -> None:
        calls: list[dict[str, Any]] = []

        class FakeSession:
            def run(self, names: list[str], feed: dict[str, Any]) -> list[Any]:
                self.assert_names = names
                calls.append(feed)
                ids = feed['input_ids']
                length = ids.shape[1]
                output = np.zeros((1, length - 2), dtype=np.int64)
                markers = np.where(ids[0, 2:] == 902)[0]
                values = [10, 50]
                for position, marker in enumerate(markers):
                    output[0, marker] = values[position]
                return [output]

        session = FakeSession()
        aligner = qwen_worker._QwenAligner.__new__(qwen_worker._QwenAligner)
        settings = json.loads(
            (self.aligner_dir / 'alignment.json').read_text(encoding='utf-8')
        )
        aligner.prefix = [
            settings['audio_start_token_id'],
            settings['audio_end_token_id'],
        ]
        aligner.timestamp = settings['timestamp_token_id']
        aligner.pad = settings['pad_token_id']
        aligner.step_ms = settings['timestamp_segment_time']
        aligner.max_sequence = settings['max_sequence_length']
        aligner.tokenizer = qwen_worker._AlignmentTokenizer(
            qwen_worker.read_vocab_file(self.aligner_dir / 'vocab.txt')
        )
        aligner.session = session
        aligner.failed = False
        features = np.zeros((20, 128), dtype=np.float32)
        starts, ends = aligner.align(features, 20, ['H', 'e', 'l', 'l', 'o'])
        assert starts is not None and ends is not None
        self.assertEqual(len(starts), 5)
        self.assertEqual(set(starts), {0.1})
        self.assertEqual(set(ends), {0.5})
        self.assertEqual(calls[0]['features'].shape, (1, 128, 100))
        self.assertEqual(calls[0]['features_lens'].tolist(), [20])

    def test_aligner_skips_when_prompt_exceeds_context(self) -> None:
        aligner = qwen_worker._QwenAligner.__new__(qwen_worker._QwenAligner)
        aligner.prefix = [900, 901]
        aligner.timestamp = 902
        aligner.max_sequence = 5
        aligner.failed = False
        aligner.tokenizer = qwen_worker._AlignmentTokenizer(
            qwen_worker.read_vocab_file(self.aligner_dir / 'vocab.txt')
        )
        aligner.session = SimpleNamespace()
        starts, ends = aligner.align(
            np.zeros((100, 128), dtype=np.float32), 100, ['H', 'i']
        )
        self.assertIsNone(starts)
        self.assertIsNone(ends)

    def test_qwen_decoder_streams_tokens_with_kv_cache(self) -> None:
        tokenizer = qwen_worker._QwenTokenizer(self.tokenizer_dir)
        model_dir = self.root / 'model'
        model_dir.mkdir()
        (model_dir / 'conv_frontend.onnx').write_bytes(b'fake')
        (model_dir / 'encoder.int8.onnx').write_bytes(b'fake')
        (model_dir / 'decoder.int8.onnx').write_bytes(b'fake')
        h_id = tokenizer.token_to_id[qwen_worker._BYTE_ENCODER[ord('h')]]
        i_id = tokenizer.token_to_id[qwen_worker._BYTE_ENCODER[ord('i')]]
        vocab_size = 1100
        targets = [1006, h_id, i_id, 1002]
        state: dict[str, Any] = {
            'call': 0,
            'decoder_ids': [],
            'positions': [],
        }

        class FakeConvSession:
            def get_inputs(self) -> list[Any]:
                return [SimpleNamespace(name='features')]

            def get_outputs(self) -> list[Any]:
                return [SimpleNamespace(name='emb')]

            def run(self, outputs: Any, feed: dict[str, Any]) -> list[Any]:
                feat = feed['features']
                self_frames = feat.shape[1] // 100 * 13
                return [np.ones((1, self_frames, 4), dtype=np.float32)]

        class FakeEncoderSession:
            def get_inputs(self) -> list[Any]:
                return [
                    SimpleNamespace(name='conv'),
                    SimpleNamespace(name='mask'),
                ]

            def get_outputs(self) -> list[Any]:
                return [SimpleNamespace(name='audio')]

            def run(self, outputs: Any, feed: dict[str, Any]) -> list[Any]:
                valid = int(np.asarray(feed['mask']).sum())
                return [np.full((1, valid, 4), 0.5, dtype=np.float32)]

        class FakeDecoderSession:
            def __init__(self) -> None:
                self.inputs = [
                    SimpleNamespace(
                        name='input_ids', shape=[1, 'T'], type='tensor(int64)'
                    ),
                    SimpleNamespace(
                        name='audio_features',
                        shape=['B', 'A', 'H'],
                        type='tensor(float)',
                    ),
                    SimpleNamespace(
                        name='attention_mask',
                        shape=[1, 'T'],
                        type='tensor(int64)',
                    ),
                    SimpleNamespace(
                        name='cache_position',
                        shape=[1, 'T'],
                        type='tensor(int64)',
                    ),
                    SimpleNamespace(
                        name='past_key.0',
                        shape=[1, 64, 1, 2],
                        type='tensor(float)',
                    ),
                    SimpleNamespace(
                        name='past_value.0',
                        shape=[1, 64, 1, 2],
                        type='tensor(float)',
                    ),
                ]
                self.outputs = [
                    SimpleNamespace(name='logits'),
                    SimpleNamespace(name='present_key.0'),
                    SimpleNamespace(name='present_value.0'),
                ]

            def get_inputs(self) -> list[Any]:
                return self.inputs

            def get_outputs(self) -> list[Any]:
                return self.outputs

            def run(self, outputs: Any, feed: dict[str, Any]) -> list[Any]:
                ids = feed['input_ids']
                positions = feed['cache_position']
                state['decoder_ids'].append(ids[0].tolist())
                state['positions'].append(positions.tolist())
                target = targets[min(state['call'], len(targets) - 1)]
                state['call'] += 1
                logits = np.zeros((1, ids.shape[1], vocab_size), dtype=np.float32)
                logits[0, -1, target] = 10.0
                kv_shape = (1, ids.shape[1], 1, 2)
                return [
                    logits,
                    np.zeros(kv_shape, dtype=np.float32),
                    np.zeros(kv_shape, dtype=np.float32),
                ]

        def session_factory(
            path: str, sess_options: Any = None, providers: Any = None
        ) -> Any:
            name = Path(path).name
            if name.startswith('conv_frontend'):
                return FakeConvSession()
            if name.startswith('encoder'):
                return FakeEncoderSession()
            return FakeDecoderSession()

        ort = SimpleNamespace(InferenceSession=session_factory)
        runtime = qwen_worker._QwenAsrRuntime(
            ort, model_dir, ['CPUExecutionProvider'], SimpleNamespace()
        )
        features = np.ones((100, 128), dtype=np.float32)
        updates: list[tuple[str, float]] = []
        token_strings, text = runtime.transcribe(
            features,
            tokenizer,
            lambda partial, progress: updates.append((partial, progress)),
            0.2,
            0.5,
        )
        self.assertEqual(token_strings, ['h', 'i'])
        self.assertEqual(text, 'hi')
        self.assertEqual([partial for partial, _ in updates], ['h', 'hi'])
        self.assertTrue(all(0.2 <= progress <= 0.7 for _, progress in updates))
        context_len = len(state['decoder_ids'][0])
        self.assertEqual(
            context_len, len(tokenizer.prompt_before) + 13 + len(tokenizer.prompt_after)
        )
        self.assertEqual(state['positions'][0], list(range(context_len)))
        self.assertEqual(state['decoder_ids'][1], [1006])
        self.assertEqual(state['positions'][1], [context_len])
        self.assertEqual(state['decoder_ids'][2], [h_id])
        self.assertEqual(state['positions'][2], [context_len + 1])
        self.assertEqual(state['decoder_ids'][3], [i_id])
        self.assertEqual(state['positions'][3], [context_len + 2])


if __name__ == '__main__':
    unittest.main()
