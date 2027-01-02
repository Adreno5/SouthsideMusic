from __future__ import annotations

import io
from collections.abc import Callable
from dataclasses import dataclass
from itertools import chain
from typing import TYPE_CHECKING, Any

import av
import numpy as np

from core.pcm_buffer import PcmBuffer, PcmFile

if TYPE_CHECKING:
    from core.audio.growing import GrowingSource

OUTPUT_SAMPLE_RATE = 48000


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
            source = io.BytesIO(bytes(source))
        seek = getattr(source, 'seek', None)
        if callable(seek):
            try:
                seek(0)
            except Exception:
                pass
        return av.open(
            source, options={'probesize': '32768', 'analyzeduration': '50000'}
        )
    except Exception as error:
        raise AudioDecodeError(str(error)) from error


def decodeTrack(
    source: Any,
    sample_rate: int | Callable[[int], int] | None = OUTPUT_SAMPLE_RATE,
    progress: Callable[[PreparedAudioBuffer], bool] | None = None,
) -> PreparedAudioBuffer:
    container = _openContainer(source)
    try:
        streams = container.streams.audio
        if not streams:
            raise AudioDecodeError('audio stream not found')
        stream = streams[0]
        if callable(sample_rate):
            sample_rate = sample_rate(stream.codec_context.sample_rate)
        sample_rate = sample_rate or stream.codec_context.sample_rate
        if sample_rate <= 0:
            raise AudioDecodeError('invalid sample rate')
        layout = stream.codec_context.layout
        source_channels = layout.nb_channels if layout is not None else 1
        channels = 1 if source_channels == 1 else 2
        layout_name = 'mono' if channels == 1 else 'stereo'
        resampler = av.AudioResampler(
            format='flt', layout=layout_name, rate=sample_rate
        )
        buffer = PcmBuffer(PcmFile(), channels)
        track = PreparedAudioBuffer(buffer, sample_rate, channels)
        pending: list[np.ndarray] = []
        pending_frames = 0

        try:
            for frame in chain(container.decode(stream), (None,)):
                for output in resampler.resample(frame):
                    pending.append(output.to_ndarray().reshape(-1, channels))
                    pending_frames += output.samples
                if not pending or (
                    frame is not None and pending_frames < sample_rate // 16
                ):
                    continue
                buffer.append(
                    pending[0] if len(pending) == 1 else np.concatenate(pending)
                )
                pending.clear()
                pending_frames = 0
                if progress is not None and not progress(track):
                    raise InterruptedError
        except av.FFmpegError as error:
            raise AudioDecodeError(str(error)) from error

        if len(buffer) == 0:
            raise AudioDecodeError('decoded audio is empty')
        return track
    finally:
        try:
            container.close()
        except Exception:
            pass
