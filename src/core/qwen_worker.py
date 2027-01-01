from __future__ import annotations

import codecs
import json
import os
import re
import sys
import tempfile
import traceback
import unicodedata
from contextlib import ExitStack, redirect_stdout
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

SAMPLE_RATE = 16000
N_FFT = 400
WIN_LENGTH = 400
HOP_LENGTH = 160
MEL_BINS = 128
MIN_SAMPLES = SAMPLE_RATE // 2
WINDOW_FRAMES = 100
MAX_SEGMENT_SECONDS = 20
CLAMP_MIN = 1e-10
LN10 = 2.302585092994046

_CJK = re.compile(
    r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002a6df'
    r'\U0002a700-\U0002b73f\U0002b740-\U0002b81f\U0002b820-\U0002ceaf]'
)
_CONTRACTION = re.compile(r"'(?:s|t|re|ve|m|ll|d)", re.IGNORECASE)
_PRETOKENIZE = re.compile(
    r"'s|'t|'re|'ve|'m|'ll|'d| ?[^\W\d_]+| ?\d+| ?[^\s\w]+|\s+(?!\S)|\s+"
)


def _bytes_to_unicode() -> tuple[dict[int, str], dict[str, int]]:
    codes = [*range(33, 127), *range(161, 173), *range(174, 256)]
    decoder = {chr(index): index for index in codes}
    missing = (index for index in range(256) if chr(index) not in decoder)
    decoder.update((chr(index), byte) for index, byte in enumerate(missing, 256))
    return {byte: char for char, byte in decoder.items()}, decoder


_BYTE_ENCODER, _BYTE_DECODER = _bytes_to_unicode()


def _linspace(start: float, stop: float, count: int) -> npt.NDArray[np.float32]:
    start, stop = float(np.float32(start)), float(np.float32(stop))
    if count <= 1:
        return np.linspace(start, stop, count, dtype=np.float32)
    step = float(np.float32((stop - start) / (count - 1)))
    indices = np.arange(count, dtype=np.float64)
    left = start + step * indices
    right = stop - step * (count - indices - 1)
    return np.where(indices < count // 2, left, right).astype(np.float32)


def _hz_to_mel(freq: Any) -> Any:
    return np.where(
        freq < 1000,
        3 * freq / 200.0,
        15 + 27 * np.log(freq / 1000.0 + np.finfo(np.float32).eps) / np.log(6.4),
    )


def _mel_to_hz(mels: Any) -> Any:
    return np.where(
        mels < 15,
        200 * mels / 3.0,
        1000 * np.pow(6.4, (mels - 15) / 27.0),
    )


_MEL_FILTERS: npt.NDArray[np.float32] | None = None


def _mel_filters() -> npt.NDArray[np.float32]:
    global _MEL_FILTERS
    if _MEL_FILTERS is None:
        frequencies = _linspace(0, SAMPLE_RATE // 2, N_FFT // 2 + 1)
        mel_min = float(_hz_to_mel(0.0))
        mel_max = float(_hz_to_mel(SAMPLE_RATE / 2))
        mel_points = _linspace(mel_min, mel_max, MEL_BINS + 2)
        hz_points = _mel_to_hz(mel_points)
        up_slopes = (frequencies[:, None] - hz_points[:-2]) / (
            hz_points[1:-1] - hz_points[:-2]
        )
        down_slopes = (hz_points[2:] - frequencies[:, None]) / (
            hz_points[2:] - hz_points[1:-1]
        )
        filters = np.maximum(0.0, np.minimum(up_slopes, down_slopes))
        filters *= 2.0 / (hz_points[2:] - hz_points[:-2])
        _MEL_FILTERS = filters.astype(np.float32)
    return _MEL_FILTERS


def _extract_features(
    audio: npt.NDArray[np.float32],
) -> tuple[npt.NDArray[np.float32], int]:
    wave = audio.astype(np.float32, copy=False)
    if len(wave) < MIN_SAMPLES:
        wave = np.pad(wave, (0, MIN_SAMPLES - len(wave)))
    lengths = len(wave)
    left = wave[N_FFT // 2 : 0 : -1]
    padded = np.concatenate((left, wave))
    offset = np.arange(N_FFT // 2 - HOP_LENGTH)
    tail = wave[lengths - 2 - offset]
    windowed = np.concatenate((
        padded,
        np.zeros(len(offset), dtype=np.float32),
    ))
    windowed[lengths + N_FFT // 2 : lengths + N_FFT // 2 + len(offset)] = tail
    frames_count = (len(windowed) - WIN_LENGTH) // HOP_LENGTH + 1
    frames = np.lib.stride_tricks.sliding_window_view(windowed, WIN_LENGTH)[
        ::HOP_LENGTH
    ][:frames_count]
    window = np.hanning(WIN_LENGTH + 1)[:-1].astype(np.float32)
    spectrum = np.fft.rfft(frames * window, n=N_FFT, axis=1)
    power = (spectrum.real**2 + spectrum.imag**2).astype(np.float32)
    mel = power @ _mel_filters()
    log_mel = np.log10(np.clip(mel, CLAMP_MIN, None))
    peak = float(log_mel.max())
    normalized = (np.maximum(log_mel, peak - 8.0) + 4.0) / 4.0
    valid_frames = lengths // HOP_LENGTH
    features = normalized[:valid_frames].astype(np.float32)
    return features, valid_frames


def _feat_to_audio_tokens_len(feat_len: int, chunk_size: int) -> int:
    if feat_len <= 0 or chunk_size <= 0:
        return 0

    def _conv_out_len(n: int) -> int:
        x = (n + 1) // 2
        x = (x + 1) // 2
        return (x + 1) // 2

    def _after_cnn(x: int) -> int:
        if x <= 0:
            return 0
        x = (x - 1) // 2 + 1
        x = (x - 1) // 2 + 1
        return (x - 1) // 2 + 1

    full, rem = divmod(feat_len, chunk_size)
    tokens = full * _conv_out_len(chunk_size)
    if rem > 0:
        tokens += _after_cnn(rem)
    return max(tokens, 0)


def _decode_audio(path: str) -> npt.NDArray[np.float32]:
    import av

    chunks: list[npt.NDArray[np.float32]] = []
    with av.open(path) as container:
        if not container.streams.audio:
            raise ValueError('No audio stream found')
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format='fltp', layout='mono', rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            for resampled in resampler.resample(frame):
                chunks.append(
                    resampled.to_ndarray().reshape(-1).astype(np.float32, copy=False)
                )
        for resampled in resampler.resample(None):
            chunks.append(
                resampled.to_ndarray().reshape(-1).astype(np.float32, copy=False)
            )
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32, copy=False)


def _segment_audio(audio: npt.NDArray[np.float32]) -> list[tuple[int, int]]:
    total = len(audio)
    if total == 0:
        return []
    frame = 320
    frame_count = total // frame
    if frame_count < 10 or total <= MAX_SEGMENT_SECONDS * SAMPLE_RATE:
        return [(0, total)]
    blocks = audio[: frame_count * frame].reshape(frame_count, frame)
    energy = np.sqrt(np.mean(blocks * blocks, axis=1))
    floor = float(np.percentile(energy, 15))
    threshold = max(0.002, floor * 1.8)
    speech = energy > threshold
    runs: list[list[int]] = []
    index = 0
    while index < frame_count:
        if not speech[index]:
            index += 1
            continue
        start = index
        while index < frame_count and speech[index]:
            index += 1
        runs.append([start, index])
    merged: list[list[int]] = []
    for run in runs:
        if merged and run[0] - merged[-1][1] <= 20:
            merged[-1][1] = run[1]
        else:
            merged.append(run)
    regions: list[tuple[int, int]] = []
    for start, end in merged:
        if (end - start) * frame < int(0.15 * SAMPLE_RATE):
            continue
        left = max(0, (start - 3) * frame)
        right = min(total, (end + 3) * frame)
        regions.append((left, right))
    if not regions:
        regions = [(0, total)]
        merged = [[0, frame_count]]
    max_len = MAX_SEGMENT_SECONDS * SAMPLE_RATE

    def _split(start: int, end: int) -> list[tuple[int, int]]:
        if end - start <= max_len:
            return [(start, end)]
        low = start + 10 * SAMPLE_RATE
        high = min(end, start + max_len)
        low_block = min(frame_count - 1, max(0, low // frame))
        high_block = min(frame_count, max(low_block + 1, high // frame))
        cut_block = low_block + int(np.argmin(energy[low_block:high_block]))
        cut = max(start + 5 * SAMPLE_RATE, cut_block * frame)
        cut = min(cut, end - 2 * SAMPLE_RATE)
        if cut <= start or cut >= end:
            cut = start + max_len
        return _split(start, cut) + _split(cut, end)

    result: list[tuple[int, int]] = []
    for start, end in regions:
        result.extend(_split(start, end))
    return result


class _QwenTokenizer:
    def __init__(self, tokenizer_dir: Path) -> None:
        vocab_path = tokenizer_dir / 'vocab.json'
        merges_path = tokenizer_dir / 'merges.txt'
        config_path = tokenizer_dir / 'tokenizer_config.json'
        vocab_data = json.loads(vocab_path.read_text(encoding='utf-8'))
        self.token_to_id: dict[str, int] = {
            str(token): int(index) for token, index in vocab_data.items()
        }
        self.id_to_token: dict[int, str] = {
            value: key for key, value in self.token_to_id.items()
        }
        merge_lines = merges_path.read_text(encoding='utf-8').splitlines()
        if merge_lines and merge_lines[0].startswith('#version'):
            merge_lines = merge_lines[1:]
        self.merge_ranks: dict[tuple[str, str], int] = {}
        for rank, line in enumerate(merge_lines):
            if not line.strip():
                continue
            parts = line.split(' ')
            if len(parts) != 2:
                continue
            self.merge_ranks[(parts[0], parts[1])] = rank
        self.special_tokens: set[str] = set()
        self.eos_ids: set[int] = set()
        config: dict[str, Any] = {}
        if config_path.is_file():
            try:
                config = json.loads(config_path.read_text(encoding='utf-8'))
            except ValueError:
                config = {}
        added = config.get('added_tokens_decoder')
        if isinstance(added, dict):
            for index, item in added.items():
                content = item.get('content') if isinstance(item, dict) else None
                if not isinstance(content, str):
                    continue
                token_id = int(index)
                self.token_to_id[content] = token_id
                self.id_to_token[token_id] = content
                if bool(item.get('special', False)):
                    self.special_tokens.add(content)
        for key in ('additional_special_tokens',):
            values = config.get(key)
            if isinstance(values, list):
                self.special_tokens.update(
                    str(value) for value in values if isinstance(value, str)
                )
        for token in (
            '<|im_start|>',
            '<|im_end|>',
            '<|audio_start|>',
            '<|audio_end|>',
            '<|audio_pad|>',
            '<|endoftext|>',
            '<asr_text>',
        ):
            if token in self.token_to_id:
                self.special_tokens.add(token)
        for key in ('eos_token', '<|endoftext|>', '<|im_end|>'):
            value = config.get(key) if key == 'eos_token' else key
            if isinstance(value, str) and value in self.token_to_id:
                self.eos_ids.add(self.token_to_id[value])
        special_patterns = sorted(self.special_tokens, key=len, reverse=True)
        self._special_re = (
            re.compile(
                '(' + '|'.join(re.escape(token) for token in special_patterns) + ')'
            )
            if special_patterns
            else None
        )
        self.audio_pad_id = self.special_id('<|audio_pad|>')
        self.asr_text_id = self.special_id('<asr_text>')
        self.prompt_before = self.encode(
            '<|im_start|>system\n<|im_end|>\n<|im_start|>user\n<|audio_start|>'
        )
        self.prompt_after = self.encode(
            '<|audio_end|><|im_end|>\n<|im_start|>assistant\n'
        )

    def special_id(self, token: str) -> int:
        if token not in self.token_to_id:
            raise KeyError(f'Missing tokenizer token: {token}')
        return self.token_to_id[token]

    def _bpe(self, text: str) -> list[int]:
        if not text:
            return []
        parts = list(text)
        while len(parts) > 1:
            best_rank = None
            best_index = None
            for index, pair in enumerate(pairwise(parts)):
                rank = self.merge_ranks.get(pair)
                if rank is not None and (best_rank is None or rank < best_rank):
                    best_rank = rank
                    best_index = index
            if best_index is None:
                break
            parts[best_index : best_index + 2] = [
                parts[best_index] + parts[best_index + 1]
            ]
        ids: list[int] = []
        for part in parts:
            token_id = self.token_to_id.get(part)
            if token_id is None:
                raise KeyError(f'Unknown BPE token: {part!r}')
            ids.append(token_id)
        return ids

    def encode(self, text: str) -> list[int]:
        pieces = (
            self._special_re.split(text) if self._special_re is not None else [text]
        )
        ids: list[int] = []
        for piece in pieces:
            if not piece:
                continue
            if piece in self.special_tokens and piece in self.token_to_id:
                ids.append(self.token_to_id[piece])
                continue
            for match in _PRETOKENIZE.finditer(piece):
                chunk = match.group(0)
                encoded = ''.join(_BYTE_ENCODER[byte] for byte in chunk.encode('utf-8'))
                ids.extend(self._bpe(encoded))
        return ids

    def token_bytes(self, token_id: int) -> bytes:
        token = self.id_to_token.get(token_id, '')
        result = bytearray()
        for char in token:
            value = _BYTE_DECODER.get(char)
            if value is None:
                result.extend(char.encode('utf-8'))
            else:
                result.append(value)
        return bytes(result)


class _IncrementalDecoder:
    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')

    def feed(self, token_id: int, tokenizer: _QwenTokenizer) -> str:
        return self._decoder.decode(tokenizer.token_bytes(token_id), final=False)

    def flush(self) -> str:
        return self._decoder.decode(b'', final=True)


def read_vocab_file(path: Path) -> dict[int, bytes]:
    vocabulary: dict[int, bytes] = {}
    with path.open('rt', encoding='utf-8') as handle:
        for line in handle:
            token, index = line.rstrip('\n').split(' ')
            token_bytes = bytes(
                _BYTE_DECODER[char] for char in token if char in _BYTE_DECODER
            )
            vocabulary[int(index)] = token_bytes
    return vocabulary


def _groups(tokens: list[str]) -> list[tuple[int, int, str]]:
    groups: list[tuple[int, int, str]] = []
    word: list[str] = []
    first = last = start = 0
    for index, token in enumerate(tokens):
        for char in token:
            ideograph = _CJK.fullmatch(char)
            if char.isspace() or ideograph:
                if word:
                    groups.append((first, last, ''.join(word)))
                    word.clear()
                if ideograph:
                    groups.append((start, index, char))
            elif char.isalnum() or char == "'":
                if not word:
                    first = start
                word.append(char)
                last = index
            start = index
        if token:
            start = index + 1
    if word:
        groups.append((first, last, ''.join(word)))
    return groups


def _word_pieces(word: str) -> list[str]:
    text = unicodedata.normalize('NFC', word)
    pieces: list[str] = []
    index = 0
    while index < len(text):
        end = index + 1
        match = _CONTRACTION.match(text, index)
        if match:
            end = match.end()
        elif text.startswith("''", index):
            while end < len(text) and text[end] == "'":
                end += 1
        elif text[index].isalpha() or text[index] == "'":
            while end < len(text) and text[end].isalpha():
                end += 1
        pieces.append(text[index:end])
        index = end
    return pieces


class _AlignmentTokenizer:
    def __init__(self, vocab: dict[int, bytes]) -> None:
        self.ranks = {token: index for index, token in vocab.items()}

    def _encode(self, data: bytes) -> list[int]:
        existing = self.ranks.get(data)
        if existing is not None:
            return [existing]
        parts = [bytes([byte]) for byte in data]
        missing = len(self.ranks)
        while len(parts) > 1:
            rank, position = min(
                (self.ranks.get(left + right, missing), index)
                for index, (left, right) in enumerate(pairwise(parts))
            )
            if rank == missing:
                break
            parts[position : position + 2] = [parts[position] + parts[position + 1]]
        return [self.ranks[part] for part in parts]

    def encode(self, word: str) -> list[int]:
        return [
            index
            for piece in _word_pieces(word)
            for index in self._encode(piece.encode('utf-8'))
        ]


def _fix_timestamps(ms: npt.NDArray[np.int64]) -> npt.NDArray[np.int64]:
    if len(ms) <= 1 or np.all(ms[:-1] <= ms[1:]):
        return ms
    lengths = np.ones(len(ms), dtype=np.int64)
    parent = np.full(len(ms), -1, dtype=np.int64)
    for index in range(1, len(ms)):
        candidates = np.where(ms[:index] <= ms[index], lengths[:index], 0)
        previous = int(candidates.argmax())
        if candidates[previous]:
            parent[index] = previous
            lengths[index] += candidates[previous]
    fixed = ms.copy()
    right = int(lengths.argmax())
    fixed[right + 1 :] = ms[right]
    while parent[right] >= 0:
        left = int(parent[right])
        gap = right - left - 1
        if gap > 2:
            step = (ms[right] - ms[left]) / (gap + 1)
            fixed[left + 1 : right] = ms[left] + step * np.arange(1, gap + 1)
        elif gap:
            fixed[left + 1] = ms[left]
            if gap == 2:
                fixed[right - 1] = ms[right]
        right = left
    fixed[:right] = ms[right]
    return fixed


def _token_times(
    groups: list[tuple[int, int, str]],
    size: int,
    ms: npt.NDArray[np.int64],
) -> tuple[list[float] | None, list[float] | None]:
    if not groups:
        return None, None
    intervals = _fix_timestamps(ms).reshape(-1, 2) / 1000.0
    first, last, _ = zip(*groups, strict=True)
    positions = np.arange(size)
    right = np.maximum(0, np.searchsorted(first, positions, side='right') - 1)
    left = np.minimum(right, np.searchsorted(last, positions))
    return intervals[left, 0].tolist(), intervals[right, 1].tolist()


class _QwenAligner:
    def __init__(
        self,
        ort: Any,
        runtime_path: Path,
        aligner_dir: Path,
        providers: list[str],
        options: Any,
    ) -> None:
        directory = aligner_dir
        model_path = directory / 'alignment-model.int8.onnx'
        if not model_path.is_file():
            candidates = sorted(directory.glob('alignment-model*.onnx'))
            if not candidates:
                raise FileNotFoundError(model_path)
            model_path = candidates[0]
        settings = json.loads(
            (directory / 'alignment.json').read_text(encoding='utf-8')
        )
        self.prefix = [
            int(settings['audio_start_token_id']),
            int(settings['audio_end_token_id']),
        ]
        self.timestamp = int(settings['timestamp_token_id'])
        self.pad = int(settings['pad_token_id'])
        self.step_ms = int(settings['timestamp_segment_time'])
        self.max_sequence = int(settings['max_sequence_length'])
        self.tokenizer = _AlignmentTokenizer(read_vocab_file(directory / 'vocab.txt'))
        self.session = ort.InferenceSession(
            str(model_path), sess_options=options, providers=providers
        )
        self.failed = False

    def _prompt(self, groups: list[tuple[int, int, str]]) -> list[int]:
        ids = self.prefix.copy()
        for _, _, word in groups:
            ids.extend(self.tokenizer.encode(word))
            ids.extend((self.timestamp, self.timestamp))
        return ids

    def align(
        self,
        features: npt.NDArray[np.float32],
        frames: int,
        token_strings: list[str],
    ) -> tuple[list[float] | None, list[float] | None]:
        if self.failed:
            return None, None
        groups = _groups(token_strings)
        if not groups:
            return None, None
        prompt = self._prompt(groups)
        full, tail = divmod(frames, WINDOW_FRAMES)
        if full * 13 + (tail + 7) // 8 + len(prompt) > self.max_sequence:
            return None, None
        padded_frames = (
            frames + (WINDOW_FRAMES - frames % WINDOW_FRAMES) % WINDOW_FRAMES
        )
        feature_tensor = np.zeros((1, MEL_BINS, padded_frames), dtype=np.float32)
        transposed = features.T.astype(np.float32, copy=False)[:MEL_BINS, :frames]
        feature_tensor[0, :, :frames] = transposed
        features_lens = np.array([frames], dtype=np.int64)
        input_ids = np.array([prompt], dtype=np.int64)
        try:
            output = self.session.run(
                ['timestamp_ids'],
                {
                    'features': feature_tensor,
                    'features_lens': features_lens,
                    'input_ids': input_ids,
                },
            )[0]
        except Exception:
            self.failed = True
            traceback.print_exc(file=sys.stderr)
            return None, None
        markers = input_ids[:, 2:] == self.timestamp
        timestamps = output[0, markers[0]] * self.step_ms
        starts, ends = _token_times(groups, len(token_strings), timestamps)
        return starts, ends


def _is_degenerate_repetition(ids: list[int]) -> bool:
    if len(ids) < 64:
        return False
    window = ids[-64:]
    return len(set(window)) <= 3


def _trim_degenerate_tail(ids: list[int]) -> list[int]:
    if len(ids) < 64:
        return ids
    window = ids[-64:]
    loop_tokens = set(window)
    keep = len(ids)
    while keep > len(ids) - 64 and ids[keep - 1] in loop_tokens:
        keep -= 1
    return ids[:keep]


class _QwenAsrRuntime:
    def __init__(
        self,
        ort: Any,
        model_dir: Path,
        providers: list[str],
        options: Any,
    ) -> None:
        self.ort = ort
        conv_files = sorted(
            path for path in model_dir.glob('conv_frontend*.onnx') if path.is_file()
        )
        encoder_files = sorted(
            path
            for path in model_dir.glob('encoder*.onnx')
            if path.is_file() and path.name.endswith('.onnx')
        )
        decoder_files = sorted(
            path
            for path in model_dir.glob('decoder*.onnx')
            if path.is_file() and path.name.endswith('.onnx')
        )
        if not conv_files or not encoder_files or not decoder_files:
            raise FileNotFoundError('Qwen3-ASR ONNX model files are incomplete')
        self.conv = ort.InferenceSession(
            str(conv_files[0]), sess_options=options, providers=providers
        )
        self.encoder = ort.InferenceSession(
            str(encoder_files[0]), sess_options=options, providers=providers
        )
        self.decoder = ort.InferenceSession(
            str(decoder_files[0]), sess_options=options, providers=providers
        )
        self.conv_input = self.conv.get_inputs()[0].name
        encoder_inputs = self.encoder.get_inputs()
        if len(encoder_inputs) != 2:
            raise RuntimeError('Qwen3-ASR encoder must have exactly 2 inputs')
        self.encoder_input_names = [item.name for item in encoder_inputs]
        decoder_inputs = self.decoder.get_inputs()
        outputs = self.decoder.get_outputs()
        if len(decoder_inputs) < 6 or (len(decoder_inputs) - 4) % 2 != 0:
            raise RuntimeError('Qwen3-ASR decoder input layout is unsupported')
        if len(outputs) < 1 or (len(outputs) - 1) % 2 != 0:
            raise RuntimeError('Qwen3-ASR decoder output layout is unsupported')
        self.decoder_inputs = [item.name for item in decoder_inputs]
        self.num_layers = (len(decoder_inputs) - 4) // 2
        if self.num_layers != (len(outputs) - 1) // 2:
            raise RuntimeError('Qwen3-ASR decoder KV layers mismatch')
        past_info = decoder_inputs[4]
        shape = list(past_info.shape)
        if len(shape) < 4:
            raise RuntimeError('Qwen3-ASR decoder KV cache shape is unsupported')
        max_len = shape[1] if isinstance(shape[1], int) and shape[1] > 0 else 512
        if not (
            isinstance(shape[2], int)
            and shape[2] > 0
            and isinstance(shape[3], int)
            and shape[3] > 0
        ):
            raise RuntimeError('Qwen3-ASR decoder KV cache shape is unsupported')
        self.max_total_len = max_len
        self.kv_heads = int(shape[2])
        self.head_dim = int(shape[3])
        self.kv_dtype = np.float16 if 'float16' in past_info.type else np.float32
        self.max_new_tokens = 512

    def _audio_features(
        self, features: npt.NDArray[Any]
    ) -> tuple[npt.NDArray[Any], npt.NDArray[np.bool_] | None, int]:
        feat_len = int(features.shape[0])
        conv_input = features[np.newaxis, :, :].astype(np.float32, copy=False)
        conv_output = self.conv.run(None, {self.conv_input: conv_input})[0]
        if conv_output.ndim != 3 or conv_output.shape[1] <= 0:
            return np.zeros((1, 0, 0), dtype=np.float32), None, 0
        conv_frames = int(conv_output.shape[1])
        expected_tokens = _feat_to_audio_tokens_len(feat_len, WINDOW_FRAMES)
        valid_frames = min(expected_tokens, conv_frames)
        mask = np.zeros((1, conv_frames), dtype=np.bool_)
        mask[0, :valid_frames] = True
        encoder_output = self.encoder.run(
            None,
            {
                self.encoder_input_names[0]: conv_output,
                self.encoder_input_names[1]: mask,
            },
        )[0]
        audio_features = np.asarray(encoder_output)
        if audio_features.ndim != 3 or audio_features.shape[1] <= 0:
            return np.zeros((1, 0, 0), dtype=audio_features.dtype), None, 0
        abs_max = np.max(np.abs(audio_features), axis=2)[0]
        valid = int(audio_features.shape[1])
        for index in range(audio_features.shape[1] - 1, -1, -1):
            if float(abs_max[index]) > 1e-6:
                valid = index + 1
                break
        else:
            valid = 0
        audio_token_len = min(valid_frames, valid)
        if audio_token_len <= 0:
            return (
                np.zeros((1, 0, audio_features.shape[2]), dtype=audio_features.dtype),
                None,
                0,
            )
        audio_features = audio_features[:, :audio_token_len, :]
        return audio_features, mask, audio_token_len

    def transcribe(
        self,
        features: npt.NDArray[Any],
        tokenizer: _QwenTokenizer,
        on_text: Any,
        progress_base: float,
        progress_span: float,
    ) -> tuple[list[str], str]:
        audio_features, _mask, audio_token_len = self._audio_features(features)
        if audio_token_len <= 0:
            return [], ''
        source_ids = (
            tokenizer.prompt_before
            + [tokenizer.audio_pad_id] * audio_token_len
            + tokenizer.prompt_after
        )
        context_len = len(source_ids)
        if context_len >= self.max_total_len:
            return [], ''
        cache = [
            np.zeros(
                (1, self.max_total_len, self.kv_heads, self.head_dim),
                dtype=self.kv_dtype,
            )
            for _ in range(self.num_layers * 2)
        ]
        input_ids_name = self.decoder_inputs[0]
        audio_name = self.decoder_inputs[1]
        mask_name = self.decoder_inputs[2]
        position_name = self.decoder_inputs[3]
        past_names = [
            (self.decoder_inputs[4 + index * 2], self.decoder_inputs[5 + index * 2])
            for index in range(self.num_layers)
        ]

        def _run(
            input_ids: npt.NDArray[np.int64],
            attention: npt.NDArray[np.int64],
            positions: npt.NDArray[np.int64],
            audio: npt.NDArray[np.float32],
        ) -> npt.NDArray[np.float32]:
            feed: dict[str, Any] = {
                input_ids_name: input_ids,
                audio_name: audio,
                mask_name: attention,
                position_name: positions,
            }
            for layer, (key_name, value_name) in enumerate(past_names):
                feed[key_name] = cache[layer * 2]
                feed[value_name] = cache[layer * 2 + 1]
            outputs = self.decoder.run(None, feed)
            position = int(positions[0])
            length = int(input_ids.shape[1])
            for layer in range(self.num_layers):
                key_delta = np.asarray(outputs[1 + layer * 2])
                value_delta = np.asarray(outputs[2 + layer * 2])
                copy_len = min(length, key_delta.shape[1])
                if copy_len > 0:
                    end = min(position + copy_len, self.max_total_len)
                    width = end - position
                    if width > 0:
                        cache[layer * 2][:, position:end] = key_delta[:, :width].astype(
                            self.kv_dtype, copy=False
                        )
                        cache[layer * 2 + 1][:, position:end] = value_delta[
                            :, :width
                        ].astype(self.kv_dtype, copy=False)
            logits = np.asarray(outputs[0])
            if logits.ndim == 2:
                return logits[-1]
            return logits[0, -1]

        prefill_ids = np.array([source_ids], dtype=np.int64)
        prefill_attention = np.ones((1, context_len), dtype=np.int64)
        prefill_positions = np.arange(context_len, dtype=np.int64)
        logits = _run(prefill_ids, prefill_attention, prefill_positions, audio_features)
        next_id = int(np.argmax(logits.astype(np.float32, copy=False)))
        generated: list[int] = []
        decoder = _IncrementalDecoder()
        token_strings: list[str] = []
        full_text = ''
        marker_seen = False
        cur_len = context_len
        steps = self.max_new_tokens

        def _process(token_id: int) -> str:
            nonlocal full_text, marker_seen
            if token_id == tokenizer.asr_text_id:
                marker_seen = True
                return ''
            if not marker_seen:
                return ''
            if token_id in tokenizer.eos_ids:
                return ''
            token_text = tokenizer.id_to_token.get(token_id, '')
            if token_text in tokenizer.special_tokens:
                return ''
            piece = decoder.feed(token_id, tokenizer)
            token_strings.append(piece)
            full_text += piece
            return piece

        for step in range(steps):
            if next_id in tokenizer.eos_ids:
                break
            generated.append(next_id)
            piece = _process(next_id)
            if piece:
                progress = (
                    progress_base + min(1.0, len(generated) / 64.0) * progress_span
                )
                on_text(full_text, progress)
            if _is_degenerate_repetition(generated):
                generated = _trim_degenerate_tail(generated)
                break
            if step + 1 >= steps or cur_len >= self.max_total_len:
                break
            positions = np.array([cur_len], dtype=np.int64)
            attention = np.ones((1, 1), dtype=np.int64)
            ids = np.array([[next_id]], dtype=np.int64)
            logits = _run(ids, attention, positions, audio_features)
            next_id = int(np.argmax(logits.astype(np.float32, copy=False)))
            cur_len += 1
        tail = decoder.flush()
        if tail:
            full_text += tail
            if token_strings:
                token_strings[-1] += tail
        if not marker_seen:
            if generated:
                fallback_decoder = _IncrementalDecoder()
                token_strings = []
                full_text = ''
                for token_id in generated:
                    token_text = tokenizer.id_to_token.get(token_id, '')
                    if token_text in tokenizer.special_tokens:
                        continue
                    piece = fallback_decoder.feed(token_id, tokenizer)
                    token_strings.append(piece)
                    full_text += piece
                tail = fallback_decoder.flush()
                if tail:
                    full_text += tail
                    if token_strings:
                        token_strings[-1] += tail
            else:
                return [], ''
        return token_strings, full_text.strip()


def _fallback_times(
    token_strings: list[str], duration: float
) -> tuple[list[float], list[float]]:
    indices = [index for index, text in enumerate(token_strings) if text]
    starts = [0.0] * len(token_strings)
    ends = [0.0] * len(token_strings)
    if not indices:
        return starts, ends
    for position, index in enumerate(indices):
        start = duration * position / len(indices)
        end = duration * (position + 1) / len(indices)
        starts[index] = start
        ends[index] = end
    return starts, ends


def _words_from_alignment(
    token_strings: list[str],
    starts: list[float] | None,
    ends: list[float] | None,
    offset: float,
    duration: float,
) -> list[dict[str, Any]]:
    if starts is None or ends is None or len(starts) != len(token_strings):
        starts, ends = _fallback_times(token_strings, duration)
    words: list[dict[str, Any]] = []
    for index, token in enumerate(token_strings):
        text = token.replace('\n', ' ')
        if not text:
            continue
        if not words:
            text = text.lstrip()
        if not text:
            continue
        start = offset + max(0.0, float(starts[index]))
        end = offset + max(0.0, float(ends[index]))
        if end < start:
            end = start
        words.append({
            'word': text,
            'start': start,
            'end': end,
            'probability': 1.0,
        })
    return words


def main() -> int:
    temporary_path: str | None = None
    try:
        arguments = sys.argv[1:]
        if len(arguments) != 6:
            raise ValueError(
                'Usage: RUNTIME_PATH MODEL_DIR ALIGNER_DIR DEVICE '
                'AUDIO_PATH RESULT_PATH'
            )
        runtime_path = Path(os.path.abspath(arguments[0]))
        model_dir = Path(os.path.abspath(arguments[1]))
        aligner_dir = Path(os.path.abspath(arguments[2]))
        device = arguments[3]
        audio_path = arguments[4]
        result_path = Path(os.path.abspath(arguments[5]))
        if device not in ('cpu', 'cuda'):
            raise ValueError('DEVICE must be cpu or cuda')
        if not runtime_path.is_dir():
            raise FileNotFoundError(runtime_path)
        if not model_dir.is_dir():
            raise FileNotFoundError(model_dir)
        if not aligner_dir.is_dir():
            raise FileNotFoundError(aligner_dir)
        cpu_threads = max(1, min(8, (os.cpu_count() or 2) // 2))
        sys.path.insert(0, str(runtime_path))
        for name in (
            'HF_HUB_OFFLINE',
            'TRANSFORMERS_OFFLINE',
            'HF_HUB_DISABLE_TELEMETRY',
            'DO_NOT_TRACK',
        ):
            os.environ[name] = '1'
        for name in (
            'OMP_NUM_THREADS',
            'OPENBLAS_NUM_THREADS',
            'MKL_NUM_THREADS',
            'NUMEXPR_NUM_THREADS',
        ):
            os.environ[name] = str(cpu_threads)
        output = sys.stdout
        with redirect_stdout(sys.stderr), ExitStack() as dll_directories:
            if device == 'cuda' and hasattr(os, 'add_dll_directory'):
                for directory, _, _ in os.walk(runtime_path / 'nvidia'):
                    if os.path.basename(directory) in ('bin', 'lib'):
                        dll_directories.enter_context(os.add_dll_directory(directory))
                        os.environ['PATH'] = (
                            directory + os.pathsep + os.environ.get('PATH', '')
                        )
            import onnxruntime as ort

            if device == 'cuda':
                if 'CUDAExecutionProvider' not in ort.get_available_providers():
                    raise RuntimeError('No CUDA execution provider available')
                preload_dlls = getattr(ort, 'preload_dlls', None)
                if preload_dlls is not None:
                    preload_dlls(directory='')
            providers = (
                ['CUDAExecutionProvider', 'CPUExecutionProvider']
                if device == 'cuda'
                else ['CPUExecutionProvider']
            )
            options = ort.SessionOptions()
            options.intra_op_num_threads = cpu_threads
            tokenizer = _QwenTokenizer(model_dir / 'tokenizer')
            asr = _QwenAsrRuntime(ort, model_dir, providers, options)
            aligner = _QwenAligner(ort, runtime_path, aligner_dir, providers, options)
            audio = _decode_audio(audio_path)
            total_samples = max(1, len(audio))
            regions = _segment_audio(audio)
            committed: list[dict[str, Any]] = []
            result_segments: list[dict[str, Any]] = []
            for start_sample, end_sample in regions:
                offset = start_sample / SAMPLE_RATE
                duration = (end_sample - start_sample) / SAMPLE_RATE
                segment_audio = audio[start_sample:end_sample]
                features, frames = _extract_features(segment_audio)
                committed_before = len(committed)

                def _on_text(
                    text: str,
                    progress: float,
                    offset: float = offset,
                    duration: float = duration,
                    committed_before: int = committed_before,
                ) -> None:
                    stripped = text.strip()
                    if not stripped:
                        return
                    preview = {
                        'start': offset,
                        'end': offset + duration,
                        'text': stripped,
                        'words': [],
                        'unaligned': True,
                    }
                    print(
                        json.dumps({
                            'segments': committed[:committed_before] + [preview],
                            'progress': max(0.0, min(1.0, progress)),
                        }),
                        file=output,
                        flush=True,
                    )

                token_strings, full_text = asr.transcribe(
                    features,
                    tokenizer,
                    _on_text,
                    start_sample / total_samples,
                    (end_sample - start_sample) / total_samples,
                )
                if not token_strings or not full_text:
                    continue
                starts, ends = aligner.align(features, frames, token_strings)
                words = _words_from_alignment(
                    token_strings, starts, ends, offset, duration
                )
                if not words:
                    continue
                segment = {
                    'start': min(word['start'] for word in words),
                    'end': max(word['end'] for word in words),
                    'text': ''.join(word['word'] for word in words),
                    'words': words,
                }
                committed = committed[:committed_before] + [segment]
                result_segments = committed.copy()
                print(
                    json.dumps({
                        'segments': result_segments,
                        'progress': min(1.0, end_sample / total_samples),
                        'final': True,
                    }),
                    file=output,
                    flush=True,
                )
            with tempfile.NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                dir=result_path.parent,
                prefix=result_path.name + '.',
                suffix='.tmp',
                delete=False,
            ) as result_file:
                temporary_path = result_file.name
                json.dump(
                    {'segments': result_segments, 'language': 'unknown'},
                    result_file,
                    ensure_ascii=False,
                )
            os.replace(temporary_path, result_path)
            temporary_path = None
        return 0
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 1
    finally:
        if temporary_path is not None:
            try:
                os.remove(temporary_path)
            except (FileNotFoundError, PermissionError):
                pass


if __name__ == '__main__':
    sys.exit(main())
