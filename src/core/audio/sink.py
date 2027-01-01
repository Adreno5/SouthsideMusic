from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import sounddevice as sd

_logger = logging.getLogger(__name__)


@dataclass
class DevicesInfo:
    display_name: str
    index: int


def getAudioDevices() -> list[DevicesInfo]:
    devices = sd.query_devices()
    result: list[DevicesInfo] = []
    for index, device in enumerate(devices):
        if device['max_output_channels'] > 0:
            result.append(DevicesInfo(display_name=device['name'], index=index))
    return result


def resolveOutputRate(device_id: int) -> int:
    try:
        sd.check_output_settings(
            device=device_id,
            channels=2,
            samplerate=48000,
            dtype='float32',
        )
        return 48000
    except Exception:
        _logger.debug('48 kHz output not available, falling back to device rate')
    try:
        device = sd.query_devices(device_id)
        rate = int(round(float(device.get('default_samplerate', 48000))))
        if rate > 0:
            return rate
    except Exception:
        _logger.debug('failed to query device default sample rate', exc_info=True)
    return 48000


class SoundDeviceSink:
    def __init__(
        self,
        sample_rate: int,
        channels: int,
        blocksize: int,
        callback: Callable[..., None],
        device_id: int,
    ) -> None:
        self.sample_rate = sample_rate
        self.output_channels = channels
        self.blocksize = blocksize
        self.callback = callback
        self.device_id = device_id
        self.stream: Any | None = None

    @property
    def active(self) -> bool:
        stream = self.stream
        if stream is None:
            return False
        try:
            return bool(stream.active)
        except Exception:
            return False

    @property
    def samplerate(self) -> int:
        stream = self.stream
        rate = getattr(stream, 'samplerate', None) if stream is not None else None
        if rate is None and stream is not None:
            settings = getattr(stream, 'settings', None)
            if isinstance(settings, dict):
                rate = settings.get('samplerate')
        return int(rate) if rate else self.sample_rate

    def open(self) -> None:
        if self.stream is not None:
            return
        self.stream = self._createStream(self.output_channels)

    def _createStream(self, channels: int) -> Any:
        try:
            return sd.OutputStream(
                samplerate=self.sample_rate,
                channels=channels,
                callback=self.callback,
                blocksize=self.blocksize,
                dtype='float32',
                device=self.device_id,
            )
        except sd.PortAudioError:
            if channels == 1:
                raise
            self.output_channels = 1
            return self._createStream(1)

    def start(self) -> None:
        self.open()
        stream = self.stream
        if stream is not None:
            stream.start()

    def stop(self) -> None:
        stream = self.stream
        if stream is not None and self.active:
            stream.stop()

    def abort(self) -> None:
        stream = self.stream
        if stream is not None:
            try:
                if self.active:
                    stream.abort()
            except Exception:
                _logger.debug('failed to abort audio stream', exc_info=True)

    def close(self) -> None:
        stream = self.stream
        if stream is None:
            return
        try:
            if self.active:
                stream.stop()
            stream.close()
        except Exception:
            _logger.debug('failed to close audio stream', exc_info=True)
        self.stream = None

    def detachStream(self) -> Any | None:
        stream = self.stream
        self.stream = None
        return stream
