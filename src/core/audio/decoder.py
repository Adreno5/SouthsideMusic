from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import av
import numpy as np

from core.pcm_buffer import PcmBuffer, PcmFile

if TYPE_CHECKING:
    from core.audio.growing import GrowingSource

OUTPUT_SAMPLE_RATE = 48000
_DECODE_BATCH_FRAMES = 65536


class AudioDecodeError(Exception):
    pass


@dataclass(frozen=True)
class PreparedAudioBuffer:
    samples: np.ndarray | PcmBuffer | GrowingSource
    sample_rate: int
    channels: int


def _openContainer(source: Any) -> av.container.InputContainer:
    try:
        if isinstance(source, (bytes, bytearray, memoryview)):
            return av.open(io.BytesIO(bytes(source)))
        if isinstance(source, (str, Path)):
            return av.open(str(source))
        seek = getattr(source, 'seek', None)
        if callable(seek):
            try:
                seek(0)
            except Exception:
                pass
        return av.open(source)
    except Exception as error:
        raise AudioDecodeError(str(error)) from error


def decodeTrack(
    source: Any,
    sample_rate: int = OUTPUT_SAMPLE_RATE,
) -> PreparedAudioBuffer:
    container = _openContainer(source)
    buffer: PcmBuffer | None = None
    try:
        streams = container.streams.audio
        if not streams:
            raise AudioDecodeError('audio stream not found')
        stream = streams[0]
        layout = stream.codec_context.layout
        source_channels = layout.nb_channels if layout is not None else 1
        channels = 1 if source_channels == 1 else 2
        layout_name = 'mono' if channels == 1 else 'stereo'
        resampler = av.AudioResampler(
            format='fltp', layout=layout_name, rate=sample_rate
        )
        buffer = PcmBuffer(PcmFile(), channels)
        pending: list[np.ndarray] = []
        pending_frames = 0

        def flushPending(force: bool = False) -> None:
            nonlocal pending, pending_frames
            if pending_frames == 0:
                return
            if not force and pending_frames < _DECODE_BATCH_FRAMES:
                return
            block = (
                pending[0]
                if len(pending) == 1
                else np.concatenate(pending, axis=0)
            )
            assert buffer is not None
            for start in range(0, len(block), _DECODE_BATCH_FRAMES):
                buffer.append(block[start : start + _DECODE_BATCH_FRAMES])
            pending = []
            pending_frames = 0

        def handleFrame(frame: av.AudioFrame) -> None:
            nonlocal pending_frames
            array = frame.to_ndarray()
            if array.ndim == 1:
                samples = np.ascontiguousarray(array.reshape(-1, 1), dtype=np.float32)
            else:
                samples = np.ascontiguousarray(array.T, dtype=np.float32)
            if samples.shape[1] != channels:
                if samples.shape[1] == 1:
                    samples = np.repeat(samples, channels, axis=1)
                elif channels == 1:
                    samples = samples.mean(axis=1, keepdims=True)
                else:
                    samples = np.column_stack((
                        samples[:, ::2].mean(axis=1),
                        samples[:, 1::2].mean(axis=1),
                    )).astype(np.float32, copy=False)
            pending.append(samples)
            pending_frames += len(samples)
            flushPending()

        try:
            for frame in container.decode(stream):
                for output in resampler.resample(frame):
                    handleFrame(output)
            for output in resampler.resample(None):
                handleFrame(output)
            flushPending(force=True)
        except AudioDecodeError:
            raise
        except Exception as error:
            raise AudioDecodeError(str(error)) from error

        assert buffer is not None
        if len(buffer) == 0:
            raise AudioDecodeError('decoded audio is empty')
        return PreparedAudioBuffer(buffer, sample_rate, channels)
    finally:
        try:
            container.close()
        except Exception:
            pass
