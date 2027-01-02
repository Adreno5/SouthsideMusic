from __future__ import annotations

import io
import threading
from pathlib import Path
from typing import Any

import av
import numpy as np

from core.pcm_buffer import PcmBuffer, PcmFile


class GrowingSource:
    def __init__(self, channels: int = 2) -> None:
        self.channels = channels
        self._buffer = PcmBuffer(PcmFile(), channels)
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._complete = False
        self._aborted = False

    @property
    def isGrowing(self) -> bool:
        return not self._complete

    @property
    def complete(self) -> bool:
        return self._complete

    def isAborted(self) -> bool:
        with self._lock:
            return self._aborted

    def __len__(self) -> int:
        with self._lock:
            return len(self._buffer)

    def __getitem__(self, key: slice) -> np.ndarray:
        if not isinstance(key, slice):
            raise TypeError('GrowingSource requires a slice')
        with self._lock:
            start, stop, _step = key.indices(len(self._buffer))
            if start >= stop:
                return np.zeros((0, self.channels), dtype=np.float32)
            return self._buffer[start:stop]

    def append(self, block: np.ndarray) -> int:
        if block.ndim != 2 or block.shape[0] == 0:
            return len(self)
        with self._condition:
            if self._complete or self._aborted:
                return len(self._buffer)
            self._buffer.append(
                np.ascontiguousarray(block[:, : self.channels], dtype=np.float32)
            )
            self._condition.notify_all()
            return len(self._buffer)

    def markComplete(self) -> None:
        with self._condition:
            self._complete = True
            self._condition.notify_all()

    def abort(self) -> None:
        with self._condition:
            self._aborted = True
            self._complete = True
            self._condition.notify_all()

    def waitForData(self, timeout: float = 0.05) -> None:
        with self._condition:
            if self._complete or self._aborted:
                return
            self._condition.wait(timeout)


class GrowingReader(io.RawIOBase):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        self._condition = threading.Condition()
        self._size = 0
        self._complete = False
        self._aborted = False
        self._position = 0
        try:
            self._writer = open(path, 'wb')
            self._reader = open(path, 'rb')
        except OSError:
            self.close()
            raise

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return self._complete

    def write(self, data: bytes) -> int:
        if not data:
            return 0
        with self._condition:
            if self._complete or self._aborted:
                return 0
            written = self._writer.write(data)
            self._writer.flush()
            self._size += written
            self._condition.notify_all()
            return written

    def closeWrite(self) -> None:
        with self._condition:
            if self._complete:
                return
            self._complete = True
            self._condition.notify_all()
        try:
            self._writer.close()
        except Exception:
            pass

    def abort(self) -> None:
        with self._condition:
            self._aborted = True
            self._complete = True
            self._condition.notify_all()
        for handle in (self._writer, self._reader):
            try:
                handle.close()
            except Exception:
                pass

    def _readAvailable(self, size: int) -> bytes:
        if size < 0:
            return self._reader.read()
        if size == 0:
            return b''
        return self._reader.read(size)

    def _syncReader(self) -> None:
        try:
            self._reader.seek(self._position)
        except Exception:
            pass

    def read(self, size: int = -1) -> bytes:
        with self._condition:
            if self._aborted:
                return b''
            if size is None or size < 0:
                while self._position >= self._size and not self._complete:
                    self._condition.wait(0.1)
                    if self._aborted:
                        return b''
            else:
                while self._position >= self._size and not self._complete:
                    self._condition.wait(0.1)
                    if self._aborted:
                        return b''
            self._syncReader()
            data = self._readAvailable(size)
            self._position += len(data)
            return data

    def readinto(self, buffer: Any) -> int:
        data = self.read(len(buffer))
        count = len(data)
        buffer[:count] = data
        return count

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        with self._condition:
            if whence == io.SEEK_SET:
                target = offset
            elif whence == io.SEEK_CUR:
                target = self._position + offset
            elif whence == io.SEEK_END:
                if not self._complete:
                    target = self._size + offset
                else:
                    target = self._size + offset
            else:
                raise ValueError('invalid whence')
            self._position = max(0, target)
            self._syncReader()
            return self._position

    def tell(self) -> int:
        return self._position

    def close(self) -> None:
        if self.closed:
            return
        self.closeWrite()
        try:
            self._reader.close()
        except Exception:
            pass
        super().close()


class StreamingDecoder:
    def __init__(
        self,
        reader: GrowingReader,
        target: GrowingSource,
        *,
        sample_rate: int = 48000,
        channels: int = 2,
    ) -> None:
        self.reader = reader
        self.target = target
        self.sample_rate = sample_rate
        self.channels = channels
        self.error: Exception | None = None
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        self.reader.abort()
        self.target.abort()

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def isRunning(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def _convertFrame(self, output: av.AudioFrame) -> np.ndarray:
        array = output.to_ndarray()
        if array.ndim == 1:
            samples = np.ascontiguousarray(array.reshape(-1, 1), dtype=np.float32)
        else:
            samples = np.ascontiguousarray(array.T, dtype=np.float32)
        if samples.shape[1] != self.channels:
            if samples.shape[1] == 1:
                samples = np.repeat(samples, self.channels, axis=1)
            elif self.channels == 1:
                samples = samples.mean(axis=1, keepdims=True)
            else:
                samples = np.column_stack((
                    samples[:, ::2].mean(axis=1),
                    samples[:, 1::2].mean(axis=1),
                )).astype(np.float32, copy=False)
        return samples

    def _run(self) -> None:
        try:
            container = av.open(self.reader)
            try:
                streams = container.streams.audio
                if not streams:
                    raise RuntimeError('audio stream not found')
                stream = streams[0]
                layout = stream.codec_context.layout
                source_channels = layout.nb_channels if layout is not None else 2
                layout_name = 'mono' if source_channels == 1 else 'stereo'
                resampler = av.AudioResampler(
                    format='fltp', layout=layout_name, rate=self.sample_rate
                )
                for frame in container.decode(stream):
                    if self._stopped.is_set():
                        break
                    for output in resampler.resample(frame):
                        self.target.append(self._convertFrame(output))
                if not self._stopped.is_set():
                    for output in resampler.resample(None):
                        self.target.append(self._convertFrame(output))
            finally:
                try:
                    container.close()
                except Exception:
                    pass
        except Exception as error:
            if not self._stopped.is_set():
                self.error = error
        finally:
            try:
                self.reader.close()
            except Exception:
                pass
            if not self._stopped.is_set():
                self.target.markComplete()
