from __future__ import annotations

# Inspiration from https://github.com/oguzhan-yilmaz/pyCrossfade
import base64
import hashlib
import json
import logging
import os
from dataclasses import dataclass
from enum import Enum
from math import ceil, gcd, pi

import numpy as np
from pydub import AudioSegment

from core.audio_decode import FileAudioSegment
from core.wsola import WsolaStretcher

_logger = logging.getLogger(__name__)

_ANALYSIS_BLOCK_MS = 10
_SILENCE_FLOOR_DB = -45.0
_SILENCE_ABS_LEVEL = 1e-4
_BODY_LEVEL = 0.35
_LIVE_HF_RATIO = 0.35

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
_CROSSFADE_CACHE_DIR = os.path.join(_PROJECT_ROOT, 'data', 'crossfade_cache')

type BeatGrid = tuple[tuple[float, ...], tuple[float, ...]]


class EndingType(str, Enum):
    FADE_OUT = 'fade_out'
    ABRUPT = 'abrupt'
    SUSTAINED = 'sustained'
    LIVE = 'live'


@dataclass
class CrossFadeInfo:
    start_seconds: float
    fade_seconds: float
    end_seconds: float
    sample_rate: int
    channels: int
    samples: np.ndarray
    target_speed: float = 1.0
    ending_type: str = ''
    fade_out_profile: tuple[float, ...] = ()
    fade_in_profile: tuple[float, ...] = ()
    transition_type: str = 'smart_crossfade'
    timbre_similarity: float = 0.0
    beat_phase: float = 0.0

    def debugInfo(self) -> list[str]:
        samples_shape = tuple(int(value) for value in self.samples.shape)
        peak = float(np.max(np.abs(self.samples))) if self.samples.size else 0.0
        return [
            f'start_seconds={self.start_seconds:.3f}',
            f'fade_seconds={self.fade_seconds:.3f}',
            f'end_seconds={self.end_seconds:.3f}',
            f'sample_rate={self.sample_rate}',
            f'channels={self.channels}',
            f'samples_shape={samples_shape}',
            f'samples_peak={peak:.4f}',
            f'target_speed={self.target_speed:.4f}',
            f'ending_type={self.ending_type or None}',
            f'transition_type={self.transition_type}',
            f'timbre_similarity={self.timbre_similarity:.3f}',
            f'beat_phase={self.beat_phase:.3f}',
        ]

    def to_dict(self) -> dict:
        samples_b64 = base64.b64encode(self.samples.tobytes()).decode('ascii')
        return {
            'start_seconds': self.start_seconds,
            'fade_seconds': self.fade_seconds,
            'end_seconds': self.end_seconds,
            'sample_rate': self.sample_rate,
            'channels': self.channels,
            'samples_b64': samples_b64,
            'samples_dtype': str(self.samples.dtype),
            'samples_shape': list(self.samples.shape),
            'target_speed': self.target_speed,
            'ending_type': self.ending_type,
            'fade_out_profile': list(self.fade_out_profile),
            'fade_in_profile': list(self.fade_in_profile),
            'transition_type': self.transition_type,
            'timbre_similarity': self.timbre_similarity,
            'beat_phase': self.beat_phase,
        }

    @classmethod
    def from_dict(cls, d: dict) -> CrossFadeInfo:
        raw = base64.b64decode(d['samples_b64'])
        shape = tuple(d['samples_shape'])
        samples = np.frombuffer(raw, dtype=d['samples_dtype']).reshape(shape)
        return cls(
            start_seconds=d['start_seconds'],
            fade_seconds=d['fade_seconds'],
            end_seconds=d['end_seconds'],
            sample_rate=d['sample_rate'],
            channels=d['channels'],
            samples=samples,
            target_speed=d.get('target_speed', 1.0),
            ending_type=d.get('ending_type', ''),
            fade_out_profile=tuple(float(v) for v in d.get('fade_out_profile', ())),
            fade_in_profile=tuple(float(v) for v in d.get('fade_in_profile', ())),
            transition_type=d.get('transition_type', 'smart_crossfade'),
            timbre_similarity=float(d.get('timbre_similarity', 0.0)),
            beat_phase=float(d.get('beat_phase', 0.0)),
        )

    def cache_path(self, token: str) -> str:
        os.makedirs(_CROSSFADE_CACHE_DIR, exist_ok=True)
        return os.path.join(_CROSSFADE_CACHE_DIR, f'{token}.json')

    def save_to_cache(self, token: str) -> None:
        try:
            path = self.cache_path(token)
            with open(path, 'w', encoding='utf-8') as f:
                payload = self.to_dict()
                payload['cache_token'] = token
                json.dump(payload, f)
        except Exception:
            _logger.debug('failed to save crossfade cache', exc_info=True)

    @classmethod
    def load_from_cache(
        cls, token: str, sample_rate: int, channels: int
    ) -> CrossFadeInfo | None:
        try:
            path = os.path.join(_CROSSFADE_CACHE_DIR, f'{token}.json')
            if not os.path.exists(path):
                return None
            with open(path, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if d.get('cache_token') != token:
                return None
            info = cls.from_dict(d)
            if info.sample_rate != sample_rate or info.channels != channels:
                return None
            return info
        except Exception:
            return None


def _block_rms(
    samples: np.ndarray,
    sample_rate: int,
    block_ms: int = _ANALYSIS_BLOCK_MS,
) -> tuple[np.ndarray, int]:
    block = max(1, int(round(sample_rate * block_ms / 1000.0)))
    if not len(samples):
        return np.zeros(0, dtype=np.float32), block
    whole, remainder = divmod(len(samples), block)
    frames = samples[: whole * block].reshape(whole, block, samples.shape[1])
    rms = np.sqrt(np.mean(frames * frames, axis=(1, 2)))
    if remainder:
        rms = np.append(rms, np.sqrt(np.mean(np.square(samples[-remainder:]))))
    return rms.astype(np.float32, copy=False), block


def _silence_span(
    samples: np.ndarray,
    sample_rate: int,
    floor_db: float = _SILENCE_FLOOR_DB,
) -> tuple[int, int]:
    total = len(samples)
    if total <= 0:
        return 0, 0
    rms, block = _block_rms(samples, sample_rate)
    if len(rms) == 0:
        return total, 0
    reference = max(float(np.percentile(rms, 90)), float(np.max(rms)) * 0.1)
    if reference < _SILENCE_ABS_LEVEL:
        return total, 0
    floor = max(reference * 10.0 ** (floor_db / 20.0), _SILENCE_ABS_LEVEL)
    loud = np.flatnonzero(rms >= floor)
    if len(loud) == 0:
        return total, 0
    lead = int(loud[0]) * block
    tail = total - (int(loud[-1]) + 1) * block
    return lead, max(0, tail)


def _high_band_ratio(samples: np.ndarray, sample_rate: int) -> float:
    window_frames = min(len(samples), sample_rate * 2)
    mono = samples[-window_frames:] if window_frames > 0 else samples
    if mono.ndim == 2:
        mono = mono[:, 0]
    frame_size = min(len(mono), 4096)
    if frame_size < 256:
        return 0.0
    window = np.hanning(frame_size)
    starts = np.linspace(0, len(mono) - frame_size, 9).astype(np.intp)
    split = frame_size // 2 * 6 // 10
    ratios: list[float] = []
    for start in starts:
        spectrum = np.abs(np.fft.rfft(mono[start : start + frame_size] * window))
        power = spectrum * spectrum
        low = float(np.sum(power[:split]))
        high = float(np.sum(power[split:]))
        ratios.append(high / max(low + high, 1e-12))
    return float(np.median(ratios))


def _classify_ending(samples: np.ndarray, sample_rate: int) -> EndingType:
    tail_seconds = min(12.0, len(samples) / sample_rate)
    tail_frames = int(tail_seconds * sample_rate)
    if tail_frames < sample_rate:
        return EndingType.FADE_OUT
    tail = samples[-tail_frames:]
    lead, trailing = _silence_span(tail, sample_rate)
    if lead >= len(tail):
        return EndingType.FADE_OUT
    active = tail[: len(tail) - trailing]
    rms, block = _block_rms(active, sample_rate)
    if len(rms) < 4:
        return EndingType.FADE_OUT
    body = float(np.percentile(rms, 85))
    if body < _SILENCE_ABS_LEVEL:
        return EndingType.FADE_OUT

    level = rms / body
    loud = np.flatnonzero(level >= _BODY_LEVEL)
    if len(loud) == 0:
        return EndingType.FADE_OUT
    release_seconds = (len(level) - 1 - int(loud[-1])) * block / sample_rate
    edge_blocks = max(1, int(round(0.3 * sample_rate / block)))
    edge_level = float(np.median(level[-edge_blocks:]))

    if release_seconds <= 0.35 and edge_level >= _BODY_LEVEL:
        if _high_band_ratio(active, sample_rate) >= _LIVE_HF_RATIO:
            return EndingType.LIVE
        return EndingType.ABRUPT
    if release_seconds >= 1.2:
        return EndingType.FADE_OUT
    if edge_level < 0.2:
        return EndingType.FADE_OUT
    return EndingType.SUSTAINED


def _cache_token(
    current: AudioSegment,
    following: AudioSegment,
    sample_rate: int,
    channels: int,
    crossfade_strength: float,
    max_duration: float,
    curve: str,
    bpm_window: int,
    tempo_match: bool,
    agc: bool,
    current_gain: float,
    next_gain: float,
    current_duration: float,
    beat_grids: tuple[BeatGrid, BeatGrid] | None,
) -> str:
    payload = '|'.join((
        'audio-transition-v11-beat',
        str(sample_rate),
        str(channels),
        f'{crossfade_strength:.6f}',
        f'{max_duration:.6f}',
        curve,
        str(bpm_window),
        str(tempo_match),
        str(agc),
        f'{current_gain:.6f}',
        f'{next_gain:.6f}',
        f'{current_duration:.6f}',
    )).encode('utf-8')
    token = hashlib.sha256(payload)
    if beat_grids is not None:
        token.update(b'bar-match-v2')
        token.update(json.dumps(beat_grids).encode())
    for segment in (current, following):
        token.update(
            str((
                segment.frame_rate,
                segment.channels,
                segment.sample_width,
                len(segment.raw_data),
            )).encode()
        )
        token.update(segment.raw_data)
    return token.hexdigest()


def crossfadeWindow(
    audio: AudioSegment, seconds: int, *, tail: bool, output_rate: int
) -> AudioSegment:
    frames = int(audio.frame_count())
    count = min(frames, seconds * audio.frame_rate)
    start = 0
    if tail:
        step = audio.frame_rate // gcd(audio.frame_rate, output_rate)
        start = ceil((frames - count) / step) * step
        count = frames - start
    if isinstance(audio, FileAudioSegment):
        return audio._spawn(audio.readPcm(start, start + count))
    if count == frames:
        return audio
    return audio.get_sample_slice(start, start + count)


def getCrossfade(
    current: AudioSegment,
    next: AudioSegment,
    crossfade_strength: float = 1.0,
    *,
    current_song_id: str | None = None,
    next_song_id: str | None = None,
    max_duration: float = 24.0,
    curve: str = 'equal_power',
    bpm_window: int = 15,
    tempo_match: bool = True,
    agc: bool = False,
    current_duration_seconds: float | None = None,
    current_gain: float = 1.0,
    next_gain: float = 1.0,
    output_rate: int | None = None,
    beat_grids: tuple[BeatGrid, BeatGrid] | None = None,
) -> CrossFadeInfo:
    strength = _clamp(crossfade_strength, 0.0, 1.0)
    bpm_window = max(4, round(bpm_window))
    sample_rate = output_rate or current.frame_rate
    channels = _target_channels(current, next)
    current_duration = (
        current_duration_seconds
        if current_duration_seconds is not None
        else ceil(current.frame_count() * sample_rate / current.frame_rate)
        / sample_rate
    )

    window_seconds = max(30, round(max_duration), bpm_window)
    current_tail = crossfadeWindow(
        current, window_seconds, tail=True, output_rate=sample_rate
    )
    next_head = crossfadeWindow(
        next, window_seconds, tail=False, output_rate=sample_rate
    )
    cache_token: str | None = None
    if not tempo_match:
        beat_grids = None
    if current_song_id is not None and next_song_id is not None:
        cache_token = _cache_token(
            current_tail,
            next_head,
            sample_rate,
            channels,
            strength,
            max_duration,
            curve,
            bpm_window,
            tempo_match,
            agc,
            current_gain,
            next_gain,
            current_duration,
            beat_grids,
        )
        cached = CrossFadeInfo.load_from_cache(cache_token, sample_rate, channels)
        if cached is not None and cached.fade_seconds > 0:
            _logger.debug('crossfade loaded from cache')
            return cached

    current_samples = _segment_to_samples(current_tail, sample_rate, channels)
    next_samples = _segment_to_samples(next_head, sample_rate, channels)

    start, trailing = _silence_span(current_samples, sample_rate)
    lead, _ = _silence_span(next_samples, sample_rate)
    content = current_samples[: len(current_samples) - trailing]
    intro = next_samples[lead:]
    content_duration = current_duration - trailing / sample_rate
    current_frames = round(content_duration * sample_rate)
    available = (
        min(
            int(max_duration * sample_rate),
            current_frames - min(sample_rate, current_frames // 4),
            len(content),
            len(next_samples) - min(sample_rate, (len(next_samples) - lead) // 4),
        )
        - lead
    )
    if start >= len(content) or not len(intro) or available < 2:
        return CrossFadeInfo(
            start_seconds=current_duration,
            fade_seconds=0.0,
            end_seconds=0.0,
            sample_rate=sample_rate,
            channels=channels,
            samples=np.zeros((0, channels), dtype=np.float32),
        )

    ending_type = _classify_ending(content, sample_rate)
    current_bpm = next_bpm = beat_phase = next_phase = 0.0
    outgoing_beats: list[tuple[float, bool]] = []
    incoming_beats: list[tuple[float, bool]] = []
    if beat_grids is not None and available >= sample_rate:
        current_bpm, beat_phase, outgoing_beats = _beatWindow(
            beat_grids[0], content_duration, bpm_window, tail=True
        )
        next_bpm, next_phase, incoming_beats = _beatWindow(
            beat_grids[1], lead / sample_rate, bpm_window, tail=False
        )
    use_grid = bool(outgoing_beats and incoming_beats)
    analysis_frames = max(
        bpm_window * sample_rate if tempo_match and not use_grid else 0,
        min(available + 2 * sample_rate, 21 * sample_rate) if curve == 'smart' else 0,
    )
    current_bands = next_bands = np.empty((0, 8), dtype=np.float32)
    if analysis_frames and available >= sample_rate:
        current_bands = _bandPower(content[-analysis_frames:], sample_rate, tail=True)
        next_bands = _bandPower(intro[:analysis_frames], sample_rate)
    if tempo_match and not use_grid and available >= sample_rate:
        current_bpm, beat_phase = _analyze_rhythm(
            content, sample_rate, bpm_window, tail=True, bands=current_bands
        )
        next_bpm, next_phase = _analyze_rhythm(
            intro, sample_rate, bpm_window, bands=next_bands
        )
    ratio = 1.0
    if current_bpm and next_bpm:
        ratio = next_bpm / current_bpm
        ratio /= 2 ** round(np.log2(ratio))
    rhythm_conflict = abs(ratio - 1) > 0.08
    current_gain = max(0.0, current_gain) if np.isfinite(current_gain) else 1.0
    next_gain = max(0.0, next_gain) if np.isfinite(next_gain) else 1.0
    frames, center, timbre_similarity = _adaptive_crossfade_frames(
        strength,
        ending_type,
        current_bpm or next_bpm,
        curve,
        current_bands,
        next_bands,
        available,
        sample_rate,
        rhythm_conflict,
        current_gain,
        next_gain,
    )
    target_speed = 1.0
    aligned = False
    if rhythm_conflict:
        outgoing_beats = [point for point in outgoing_beats if point[1]]
        incoming_beats = [point for point in incoming_beats if point[1]]
    can_align = not rhythm_conflict or bool(outgoing_beats and incoming_beats)
    if current_bpm and next_bpm and can_align and frames >= sample_rate:
        speed = 1.0
        if not rhythm_conflict and abs(ratio - 1.0) >= (0.003 if use_grid else 0.001):
            speed = ratio
        period = sample_rate * 60.0 / current_bpm / speed
        next_period = sample_rate * 60.0 / next_bpm
        limit = available / max(1.0, 1.0 + 0.8 * (speed - 1.0))
        best = float('inf')
        chosen = frames, center
        if use_grid:
            lower, upper = (0.25, 0.75) if rhythm_conflict else (0.4, 0.65)
            smooth_bars = rhythm_conflict and curve == 'smart'
            if smooth_bars:
                target = min(
                    available, max(frames, round((2 + 5 * strength) * sample_rate))
                )
                tail_rms, block = _block_rms(content[-available:][::-1], sample_rate)
                head_rms, _ = _block_rms(intro[:available], sample_rate)
                tail_power = (tail_rms * current_gain) ** 2
                head_power = (head_rms * next_gain) ** 2
                tenth = max(1, round(sample_rate / (10 * block)))
                window = np.ones(4 * tenth, dtype=np.float32) / (4 * tenth)
            for time_in, down_in in incoming_beats:
                anchor = time_in * sample_rate
                for time_out, down_out in outgoing_beats:
                    adjusted = round(anchor - time_out * sample_rate / speed)
                    if not 2 * period <= adjusted <= limit:
                        continue
                    if not lower * adjusted <= anchor <= upper * adjusted:
                        continue
                    if smooth_bars:
                        count = round(adjusted / block)
                        a, b = _build_fades(
                            curve, 'bar_match', count, anchor / adjusted
                        )
                        power = (
                            tail_power[:count][::-1] * a[:, 0] ** 2
                            + head_power[:count] * b[:, 0] ** 2
                        )
                        mid = round(anchor / block)
                        before = np.mean(power[max(0, mid - tenth) : mid]) + 1e-10
                        after = np.mean(power[mid : mid + tenth]) + 1e-10
                        jump = abs(10 * np.log10(after / before))
                        near = power[max(0, mid - 20 * tenth) : mid + 20 * tenth]
                        level = np.convolve(near, window, mode='valid')
                        spread = np.ptp(10 * np.log10(level + 1e-10))
                        score = (
                            abs(target - adjusted) / max(period, next_period)
                            + 6 * abs(anchor / adjusted - 0.5)
                            + 0.5 * max(0, jump - 4)
                            + max(0, spread - 6)
                        )
                    else:
                        score = (
                            abs(frames - adjusted) / period
                            + 6 * abs(anchor / adjusted - center)
                            + 2 * (down_in != down_out)
                            - 3 * (down_in and down_out)
                        )
                    if score < best:
                        best = score
                        chosen = adjusted, anchor / adjusted
        else:
            for i in range(1, ceil(limit / next_period)):
                anchor = (i + next_phase) * next_period
                beats = min(
                    round((frames - anchor) / period + beat_phase),
                    int(np.floor((limit - anchor) / period + beat_phase)),
                )
                adjusted = round(anchor + (beats - beat_phase) * period)
                if (
                    adjusted < 2 * period
                    or not 0.4 * adjusted <= anchor <= 0.65 * adjusted
                ):
                    continue
                score = abs(frames - adjusted) / period + 4 * abs(
                    anchor / adjusted - center
                )
                if score < best:
                    best = score
                    chosen = adjusted, anchor / adjusted
        if best < float('inf'):
            frames, center = chosen
            target_speed = speed
            aligned = True
    transition_type = _select_transition_type(ending_type, aligned, rhythm_conflict)
    _logger.debug(
        'crossfade ending=%s timbre=%.2f bpm=%.2f->%.2f speed=%.3f aligned=%s grid=%s',
        ending_type.value,
        timbre_similarity,
        current_bpm,
        next_bpm,
        target_speed,
        aligned,
        use_grid,
    )

    if curve == 'smart' and not aligned and frames >= sample_rate:
        mid = round(frames * center)
        radius = min(mid, frames - mid, sample_rate // 4)
        offset = min(sample_rate // 125, frames - mid - radius)
        begin = len(content) - frames + mid - radius
        left = content[begin : begin + 2 * radius + offset]
        right = intro[mid - radius : mid + radius]
        power = np.sqrt(np.sum(left[: len(right)] ** 2) * np.sum(right**2))
        if offset > 0 and np.sum(left[: len(right)] * right) < -0.4 * power:
            from scipy.signal import correlate

            scores = correlate(left, right, mode='valid')[:, 0]
            if np.max(scores) > 0.2 * power:
                frames -= int(np.argmax(scores))

    source_frames = round(frames * (1.0 + 0.8 * (target_speed - 1.0)))
    window_start = len(content) - source_frames
    start_seconds = max(0.0, content_duration - (lead + source_frames) / sample_rate)
    outgoing = _apply_speed_transition(
        content, target_speed, frames, window_start, sample_rate
    )
    incoming = intro[:frames]
    fade_out, fade_in = _build_fades(curve, transition_type, frames, center)
    outgoing *= current_gain
    incoming = incoming * next_gain
    mixed = outgoing * fade_out + incoming * fade_in
    if (aligned or rhythm_conflict) and curve == 'smart' and sample_rate > 400:
        from scipy.signal import butter, sosfiltfilt

        bass_filter = butter(2, 150, fs=sample_rate, output='sos').astype(np.float32)
        beat = min(
            sample_rate * 60.0 / next_bpm,
            frames * center,
            (frames - 1) * (1 - center) * 2,
        )
        if transition_type == 'bar_match':
            beat = min(3 * beat, 2 * frames * min(center, 1 - center))
        end = frames * center
        if not aligned or transition_type == 'bar_match':
            end += beat / 2
        swap = np.clip(
            (np.arange(frames, dtype=np.float32) - end) / beat + 1.0,
            0.0,
            1.0,
        )
        angle = (swap**2 * (3.0 - 2.0 * swap) * (pi / 2.0))[:, None]
        mixed += sosfiltfilt(bass_filter, outgoing, axis=0) * (
            np.maximum(0.0, np.cos(angle)) - fade_out
        )
        mixed += sosfiltfilt(bass_filter, incoming, axis=0) * (np.sin(angle) - fade_in)
    if agc:
        _apply_agc(
            mixed,
            outgoing,
            incoming,
            fade_out,
            fade_in,
            sample_rate,
            bar_match=transition_type == 'bar_match' and curve == 'smart',
        )
    if lead:
        mixed = np.concatenate((
            content[window_start - lead : window_start] * current_gain,
            mixed,
        ))
    mixed = _limit_samples(mixed, sample_rate)
    fade_seconds = len(mixed) / sample_rate
    fade_out_profile = _fade_profile(fade_out, lead)
    fade_in_profile = _fade_profile(fade_in, lead)

    info = CrossFadeInfo(
        start_seconds=start_seconds,
        fade_seconds=fade_seconds,
        end_seconds=fade_seconds,
        sample_rate=sample_rate,
        channels=channels,
        samples=mixed,
        target_speed=target_speed,
        ending_type=ending_type.value,
        fade_out_profile=fade_out_profile,
        fade_in_profile=fade_in_profile,
        transition_type=transition_type,
        timbre_similarity=timbre_similarity,
        beat_phase=beat_phase,
    )

    if cache_token is not None:
        info.save_to_cache(cache_token)

    return info


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def _target_channels(current: AudioSegment, next: AudioSegment) -> int:
    if current.channels > 1 or next.channels > 1:
        return 2
    return 1


def _segment_to_samples(
    segment: AudioSegment,
    sample_rate: int,
    channels: int,
) -> np.ndarray:
    raw = np.frombuffer(segment.raw_data, dtype=segment.array_type)
    if not raw.size:
        return np.zeros((0, channels), dtype=np.float32)
    samples = raw.reshape(-1, segment.channels).astype(np.float32)
    samples /= np.iinfo(raw.dtype).max if segment.sample_width != 4 else 2**31
    if segment.channels > 2:
        samples = np.column_stack((
            samples[:, ::2].mean(axis=1),
            samples[:, 1::2].mean(axis=1),
        ))
    if segment.frame_rate != sample_rate:
        from scipy.signal import resample_poly

        factor = gcd(segment.frame_rate, sample_rate)
        samples = resample_poly(
            samples, sample_rate // factor, segment.frame_rate // factor, axis=0
        )
    if samples.shape[1] != channels:
        samples = np.repeat(samples, channels, axis=1)
    return samples


def _bandPower(
    samples: np.ndarray, sample_rate: int, *, tail: bool = False
) -> np.ndarray:
    from scipy.fft import rfft, rfftfreq

    size = min(len(samples), max(4, round(sample_rate * 0.045)))
    hop = max(1, round(sample_rate * _ANALYSIS_BLOCK_MS / 1000))
    if tail:
        samples = samples[(len(samples) - size) % hop :]
    windows = np.lib.stride_tricks.sliding_window_view(samples, size, axis=0)[::hop]
    window = np.hanning(size).astype(np.float32) / size
    edges = [0, 150, 300, 600, 1200, 2400, 4800, 9600]
    starts = np.searchsorted(rfftfreq(size, 1 / sample_rate), edges)
    valid = np.flatnonzero(np.diff(starts, append=size // 2 + 1) > 0)
    bands = np.zeros((len(windows), len(edges)), dtype=np.float32)
    for i in range(0, len(windows), 64):
        spectrum = rfft(windows[i : i + 64] * window, axis=-1)
        power = np.mean(np.abs(spectrum) ** 2, axis=1)
        bands[i : i + 64, valid] = np.add.reduceat(power, starts[valid], axis=1)
    return bands


def _transitionFeatures(bands: np.ndarray) -> tuple[np.ndarray, ...]:
    from scipy.ndimage import gaussian_filter1d

    smooth = gaussian_filter1d(bands, 16, axis=0, mode='nearest')[::10]
    power = smooth @ np.array([0.38, 0.75, 1, 1, 1.2, 1.5, 1.35, 1.1])
    reference = max(float(np.percentile(power, 80)), 1e-10)
    shape = gaussian_filter1d(smooth**0.35, 0.6, axis=1)
    shape /= np.maximum(np.linalg.norm(shape, axis=1, keepdims=True), 1e-8)
    mid = np.sqrt(np.minimum(1, smooth[:, 1:5].sum(axis=1) / reference))
    level = np.sqrt(bands)
    attack = np.abs(level[2:] - level[:-2])
    flux = np.linalg.norm(attack, axis=1) / np.sqrt(reference)
    density = gaussian_filter1d(np.minimum(flux, 1), 20, mode='nearest')[::10]
    return power, shape, mid, np.minimum(1, density * 4)


def _adaptive_crossfade_frames(
    strength: float,
    ending_type: EndingType,
    bpm: float,
    curve: str,
    current_bands: np.ndarray,
    next_bands: np.ndarray,
    available: int,
    sample_rate: int,
    rhythm_conflict: bool,
    current_gain: float,
    next_gain: float,
) -> tuple[int, float, float]:
    base_seconds = 2.0 + 5.0 * strength
    if ending_type is EndingType.ABRUPT:
        base_seconds = 3.0 + 5.0 * strength
    elif ending_type is EndingType.SUSTAINED:
        base_seconds = max(base_seconds, 2.5 + 3.0 * strength)
    elif ending_type is EndingType.FADE_OUT:
        base_seconds = 2.0 + 3.0 * strength
    elif ending_type is EndingType.LIVE:
        base_seconds = 1.5 + 2.0 * strength

    if bpm > 0:
        phrase_seconds = 240.0 / bpm
        base_seconds = phrase_seconds * max(
            1, min(4, round(base_seconds / phrase_seconds))
        )

    frames = min(available, round(max(2.0, base_seconds) * sample_rate))
    if (
        curve != 'smart'
        or frames < sample_rate
        or min(len(current_bands), len(next_bands)) < 10
    ):
        return frames, 0.5, 0.0

    span = min(available, frames + round(sample_rate * (2 + 8 * strength)))
    block = max(1, round(sample_rate * _ANALYSIS_BLOCK_MS / 1000)) * 10
    context = (span + 2 * sample_rate) * 10 // block
    left, a_shape, a_mid, a_drums = _transitionFeatures(current_bands[-context:][::-1])
    right, b_shape, b_mid, b_drums = _transitionFeatures(next_bands[:context])
    left *= current_gain**2
    right *= next_gain**2
    a_ref = max(float(np.percentile(left, 80)), 1e-10)
    b_ref = max(float(np.percentile(right, 80)), 1e-10)
    centers = np.array([0.5, 0.42, 0.58, 0.34, 0.66, 0.26, 0.74])[:, None]
    best = float('inf')
    choice = frames, 0.5, 0.0
    step = max(1, block * 2)
    lower = max(sample_rate, round(frames * (0.32 if rhythm_conflict else 0.5)))
    candidates = range(frames - ((frames - lower) // step) * step, span, step)
    for count in (*candidates, span):
        n = min(len(a_drums), len(b_drums), round(count / block))
        t = np.linspace(0, 1, n)
        x = t / (t + (1 - t) * (centers / (1 - centers)))
        weight = np.sin(x * x * (3 - 2 * x) * (pi / 2)) ** 2
        power = left[:n][::-1] * (1 - weight) + right[:n] * weight
        level = 10 * np.log10(np.maximum(power, 1e-10))
        reference = np.linspace(10 * np.log10(a_ref), 10 * np.log10(b_ref), n)
        dip = np.clip(reference - level - 1.5, 0, 15)
        jumps = np.maximum(0, np.abs(level[:, 4:] - level[:, :-4]) - 3)
        overlap = weight * (1 - weight)
        overlap /= np.maximum(overlap.sum(axis=1, keepdims=True), 1e-8)
        color = np.sum(a_shape[:n][::-1] * b_shape[:n], axis=1)
        texture = np.abs(a_drums[:n][::-1] - b_drums[:n])
        similarity = np.clip(overlap @ (color - 0.45 * texture), 0, 1)
        melody = a_mid[:n][::-1] * b_mid[:n]
        drums = a_drums[:n][::-1] * b_drums[:n]
        clash = overlap @ (melody + 4 * rhythm_conflict * drums)
        target = frames * (0.65 + 0.35 * similarity)
        if rhythm_conflict:
            target *= 0.58
        score = (
            np.mean(dip**2, axis=1)
            + 0.15 * np.max(dip, axis=1) ** 2
            + 0.08 * np.max(jumps, axis=1, initial=0) ** 2
            + 0.16 * ((count - target) / sample_rate) ** 2
            + 10 * (centers[:, 0] - 0.5) ** 2
            + 3 * (1 - similarity)
            + clash
        )
        index = int(np.argmin(score))
        if score[index] < best:
            best = float(score[index])
            choice = count, float(centers[index, 0]), float(similarity[index])
    return choice


def _fade_profile(values: np.ndarray, lead: int) -> tuple[float, ...]:
    frames = np.linspace(-lead, len(values) - 1, 9, dtype=np.intp)
    sampled = values[np.maximum(frames, 0), 0]
    return tuple(float(value) for value in sampled)


def _select_transition_type(
    ending_type: EndingType,
    aligned: bool,
    rhythm_conflict: bool,
) -> str:
    if rhythm_conflict:
        return 'bar_match' if aligned else 'smart_crossfade'
    if aligned and ending_type in (EndingType.ABRUPT, EndingType.LIVE):
        return 'beat_cut'
    if aligned:
        return 'beat_match'
    return 'smart_crossfade'


def _build_fades(
    curve: str,
    transition_type: str,
    frames: int,
    center: float,
) -> tuple[np.ndarray, np.ndarray]:
    progress: np.ndarray = np.linspace(0.0, 1.0, frames, dtype=np.float32).reshape(
        -1, 1
    )
    if curve == 'smart' or transition_type == 'bar_match':
        progress = progress / (progress + (1.0 - progress) * (center / (1.0 - center)))
    if curve == 'linear':
        return 1.0 - progress, progress
    if curve == 'sigmoid':
        values = 1.0 / (1.0 + np.exp(4.0 - 8.0 * progress))
        fade_in = (values - values[0]) / (values[-1] - values[0])
        return 1.0 - fade_in, fade_in
    if curve == 'smart':
        if transition_type == 'beat_cut':
            progress = np.clip(2.0 * progress - 0.5, 0.0, 1.0)
        progress = progress * progress * (3.0 - 2.0 * progress)
    angle = progress * (pi / 2.0)
    return np.maximum(0.0, np.cos(angle)), np.sin(angle)


def _apply_agc(
    mixed: np.ndarray,
    outgoing: np.ndarray,
    incoming: np.ndarray,
    fade_out: np.ndarray,
    fade_in: np.ndarray,
    sample_rate: int,
    *,
    bar_match: bool = False,
) -> None:
    from scipy.ndimage import gaussian_filter1d

    if len(mixed) < max(3, sample_rate // 5):
        return
    actual, block = _block_rms(mixed, sample_rate, 20)
    left, _ = _block_rms(outgoing, sample_rate, 20)
    right, _ = _block_rms(incoming, sample_rate, 20)
    centers = np.minimum(np.arange(len(actual)) * block + block // 2, len(mixed) - 1)
    a = fade_out[centers, 0] ** 2
    b = fade_in[centers, 0] ** 2
    expected = (left**2 * a + right**2 * b) / (a + b)
    reference = gaussian_filter1d(expected, 6, mode='nearest')
    typical = (np.percentile(left, 70) ** 2 * a + np.percentile(right, 70) ** 2 * b) / (
        a + b
    )
    overlap = np.sqrt(a * b) * 2.0 / (a + b)
    shortfall = np.maximum(typical * 0.8 - reference, 0.0)
    reference += np.minimum(shortfall, reference) * overlap
    measured = gaussian_filter1d(actual**2, 6, mode='nearest')
    if bar_match:
        fast = gaussian_filter1d(actual**2, 2, mode='nearest')
        measured += overlap * (fast - measured)
    ratio = (reference + 1e-8) / (measured + 1e-8)
    correction = np.sqrt(np.clip(ratio, 0.5, 2.0)) - 1.0
    gain = np.interp(np.arange(len(mixed)), centers, correction).astype(np.float32)
    edge = min(len(mixed) // 2, max(1, sample_rate // 10))
    taper = np.sin(np.linspace(0, pi / 2, edge, dtype=np.float32)) ** 2
    gain[:edge] *= taper
    gain[-edge:] *= taper[::-1]
    mixed *= 1.0 + gain[:, None]


def _limit_samples(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    if not len(samples):
        return samples
    peaks = np.max(np.abs(samples), axis=1)
    if np.max(peaks) <= 1.0:
        return samples
    block = max(1, round(sample_rate / 1000))
    starts = np.arange(0, len(samples), block)
    peak = np.maximum.reduceat(peaks, starts)
    reduction = np.sqrt(1.0 - 1.0 / np.maximum(peak, 1.0))
    time = starts / sample_rate
    attack = (
        np.maximum.accumulate((reduction - time / 0.012)[::-1])[::-1] + time / 0.012
    )
    release = np.maximum.accumulate(reduction + time / 0.16) - time / 0.16
    envelope = np.maximum(attack, release) ** 2
    edges = np.maximum(np.r_[0, envelope], np.r_[envelope, 0])
    edges[0] = edges[-1] = 0.0
    gain = np.interp(
        np.arange(len(samples)), np.r_[starts, len(samples) - 1], 1.0 - edges
    )
    gain = np.minimum(gain, 1.0 / np.maximum(peaks, 1.0))
    samples *= gain[:, None]
    return samples


def _beatWindow(
    grid: BeatGrid, origin: float, seconds: int, *, tail: bool
) -> tuple[float, float, list[tuple[float, bool]]]:
    beats, downbeats = grid
    strong = set(downbeats)
    begin, end = (origin - seconds, origin) if tail else (origin, origin + seconds)
    points = [(t - origin, t in strong) for t in beats if begin <= t <= end]
    if len(points) < 4 or abs(points[-1 if tail else 0][0]) > 2:
        return 0.0, 0.0, []
    gaps = np.diff([t for t, _ in points])
    median = float(np.median(gaps))
    regular = gaps[np.abs(gaps - median) <= 0.1 * median]
    if len(regular) < 0.7 * len(gaps) or not 0.28 <= median <= 1.2:
        return 0.0, 0.0, []
    period = float(np.mean(regular))
    phase = (points[-1 if tail else 0][0] / period) % 1.0
    return 60.0 / period, phase, points


def _analyze_rhythm(
    samples: np.ndarray,
    sample_rate: int,
    analysis_seconds: int = 15,
    *,
    tail: bool = False,
    bands: np.ndarray | None = None,
) -> tuple[float, float]:
    from scipy.ndimage import gaussian_filter1d
    from scipy.signal import find_peaks

    if sample_rate <= 0:
        return 0.0, 0.0
    analysis_seconds = max(4, analysis_seconds)
    analysis_frames = min(len(samples), sample_rate * analysis_seconds)
    if analysis_frames < sample_rate * 4:
        return 0.0, 0.0
    window = samples[-analysis_frames:] if tail else samples[:analysis_frames]
    hop = max(1, round(sample_rate * _ANALYSIS_BLOCK_MS / 1000))
    size = max(4, round(sample_rate * 0.045))
    if bands is None:
        bands = _bandPower(window, sample_rate, tail=tail)
    count = (analysis_frames - size) // hop + 1
    bass = np.sqrt(bands[-count:, 0] if tail else bands[:count, 0])
    envelope = gaussian_filter1d(bass, 1)
    attacks = np.maximum(0, np.gradient(envelope))
    threshold = max(np.percentile(envelope, 95) * 0.09, attacks.max() * 0.18, 1e-4)
    peaks, _ = find_peaks(attacks, height=threshold, distance=18)
    if len(peaks) >= 5:
        times = (peaks * hop + size / 2) / sample_rate + 0.008
        if tail:
            times -= ((len(bass) - 1) * hop + size) / sample_rate
        weights = attacks[peaks] ** 0.7
        weights /= weights.sum()
        periods = 60.0 / np.arange(50, 210.25, 0.25)
        cycles = times / periods[:, None]
        votes = np.sum(np.exp(2j * pi * cycles) * weights, axis=1)
        cycles -= np.angle(votes)[:, None] / (2 * pi)
        error = np.abs(cycles - np.rint(cycles)) * periods[:, None]
        matches = error < np.minimum(0.042, periods * 0.09)[:, None]
        coverage = np.minimum(1, matches.sum(axis=1) * periods / np.ptp(times))
        support = np.sum(matches * weights, axis=1)
        best = np.argmax((0.7 * support + 0.3 * np.abs(votes)) * np.sqrt(coverage))
        mask = matches[best]
        hits = times[mask]
        if (
            len(hits) >= 5
            and coverage[best] >= 0.4
            and support[best] >= 0.55
            and abs(votes[best]) >= 0.33
            and np.min(np.abs(hits)) < 2
            and np.ptp(hits) >= 2
        ):
            ticks = np.rint(cycles[best, mask])
            period, phase = np.polyfit(ticks, hits, 1, w=weights[mask])
            if 60 / 210 <= period <= 60 / 50:
                return float(60 / period), float((phase / period) % 1)
    return 0.0, 0.0


def _apply_speed_transition(
    samples: np.ndarray,
    target_speed: float,
    frames: int,
    window_start: int,
    sample_rate: int,
) -> np.ndarray:
    if target_speed == 1.0 or frames <= 1:
        return samples[window_start : window_start + frames].copy()

    offsets = np.arange(frames, dtype=np.float64)
    ramp = 0.4 * frames
    elapsed = np.minimum(offsets, ramp)
    advance = elapsed**2 / (2.0 * ramp) + offsets - elapsed
    positions = window_start + offsets + (target_speed - 1.0) * advance

    stretcher = WsolaStretcher(
        lambda start, stop: samples[start:stop], lambda: len(samples)
    )
    return stretcher.warp(positions, sample_rate, samples.shape[1])
