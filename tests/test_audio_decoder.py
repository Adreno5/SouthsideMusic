from __future__ import annotations

import io
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core.audio.decoder import (
    AudioDecodeError,
    PreparedAudioBuffer,
    decodeTrack,
)
from core.audio.growing import GrowingReader, GrowingSource, StreamingDecoder
from core.loudness import Meter, getAdjustedGainFactor
from core.pcm_buffer import PcmBuffer


def wavBytes(
    rate: int = 48000,
    channels: int = 2,
    seconds: float = 1.0,
    frequency: float = 440.0,
) -> bytes:
    frames = int(rate * seconds)
    timeline = np.arange(frames) / rate
    mono = (np.sin(2 * np.pi * frequency * timeline) * 0.4 * 32767).astype('<i2')
    data = (
        np.repeat(mono[:, None], channels, axis=1)
        if channels > 1
        else mono.reshape(-1, 1)
    )
    output = io.BytesIO()
    with wave.open(output, 'wb') as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(data.tobytes())
    return output.getvalue()


class AudioDecoderTests(unittest.TestCase):
    def testDecodeRatesAndChannelsAtFixedOutputRate(self) -> None:
        for rate in (44100, 48000, 96000, 192000):
            for channels in (1, 2):
                with self.subTest(rate=rate, channels=channels):
                    track = decodeTrack(wavBytes(rate, channels), 48000)
                    self.assertIsInstance(track, PreparedAudioBuffer)
                    self.assertEqual(track.sample_rate, 48000)
                    self.assertEqual(track.channels, channels)
                    self.assertIsInstance(track.samples, PcmBuffer)
                    frames = len(track.samples)
                    self.assertLessEqual(abs(frames - 48000), 256)
                    chunk = track.samples[1000:2000]
                    self.assertEqual(chunk.shape, (1000, channels))
                    self.assertGreater(float(np.max(np.abs(chunk))), 0.2)

    def testDecodePathAndErrors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'tone.wav'
            path.write_bytes(wavBytes(44100, 2, 0.5))
            track = decodeTrack(path, 48000)
            self.assertEqual(track.sample_rate, 48000)
            self.assertEqual(track.channels, 2)
            self.assertLessEqual(abs(len(track.samples) - 24000), 256)
        with self.assertRaises(AudioDecodeError):
            decodeTrack(b'not audio at all', 48000)
        with self.assertRaises(AudioDecodeError):
            decodeTrack(b'', 48000)

    def testLoudnessAcceptsPreparedBufferAndGrowingSource(self) -> None:
        track = decodeTrack(wavBytes(48000, 2, 2.0, 330.0), 48000)
        gain = getAdjustedGainFactor(-16, track)
        self.assertTrue(np.isfinite(gain))
        self.assertGreater(gain, 0.0)
        loudness = Meter(48000).integratedLoudness(track.samples[:])
        self.assertAlmostEqual(gain, 10 ** ((-16 - loudness) / 20))
        growing = GrowingSource(2)
        growing.append(np.ones((96000, 2), dtype=np.float32) * 0.2)
        growing.markComplete()
        streaming = PreparedAudioBuffer(growing, 48000, 2)
        growing_gain = getAdjustedGainFactor(-16, streaming)
        self.assertTrue(np.isfinite(growing_gain))
        self.assertGreater(growing_gain, 0.0)

    def testGrowingSourceGrowthAndComplete(self) -> None:
        source = GrowingSource(2)
        self.assertTrue(source.isGrowing)
        block = np.ones((100, 2), dtype=np.float32) * 0.25
        self.assertEqual(source.append(block), 100)
        self.assertEqual(len(source), 100)
        np.testing.assert_array_equal(source[10:20], block[10:20])
        source.markComplete()
        self.assertTrue(source.complete)
        self.assertEqual(source.append(block), 100)
        self.assertEqual(len(source), 100)
        source.abort()
        self.assertTrue(source.isAborted())

    def testGrowingSourceWaitWakesOnAppend(self) -> None:
        source = GrowingSource(2)
        done = threading.Event()

        def unlock() -> None:
            time.sleep(0.02)
            source.append(np.ones((10, 2), dtype=np.float32))
            done.set()

        threading.Thread(target=unlock, daemon=True).start()
        started = time.perf_counter()
        source.waitForData(2.0)
        self.assertTrue(done.wait(1.0))
        self.assertLess(time.perf_counter() - started, 1.0)

    def testStreamingDecoderProducesPcmBeforeComplete(self) -> None:
        encoded = wavBytes(44100, 2, 5.0, 880.0)
        expected = len(decodeTrack(encoded, 48000).samples)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'stream.part'
            source = GrowingSource(2)
            reader = GrowingReader(path)
            decoder = StreamingDecoder(reader, source, sample_rate=48000, channels=2)
            decoder.start()
            seen_early = False
            done_download = threading.Event()
            chunk_size = 16384

            def feed() -> None:
                nonlocal seen_early
                for offset in range(0, len(encoded), chunk_size):
                    if not decoder.isRunning():
                        break
                    if not reader.write(encoded[offset : offset + chunk_size]):
                        break
                    time.sleep(0.005)
                    if len(source) > 0:
                        seen_early = True
                reader.closeWrite()
                done_download.set()

            downloader = threading.Thread(target=feed, daemon=True)
            downloader.start()
            deadline = time.perf_counter() + 10.0
            while decoder.isRunning() and time.perf_counter() < deadline:
                time.sleep(0.005)
            downloader.join(2.0)
            self.assertTrue(done_download.is_set())
            self.assertIsNone(decoder.error)
            self.assertTrue(source.complete)
            self.assertLessEqual(abs(len(source) - expected), 256)
            self.assertTrue(seen_early)
            chunk = source[48000:49000]
            self.assertEqual(chunk.shape, (1000, 2))
            self.assertGreater(float(np.max(np.abs(chunk))), 0.2)

    def testStreamingDecoderStopsCleanly(self) -> None:
        encoded = wavBytes(48000, 2, 3.0, 440.0)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cancel.part'
            source = GrowingSource(2)
            reader = GrowingReader(path)
            decoder = StreamingDecoder(reader, source, sample_rate=48000, channels=2)
            decoder.start()
            reader.write(encoded[:65536])
            deadline = time.perf_counter() + 2.0
            while len(source) == 0 and time.perf_counter() < deadline:
                time.sleep(0.005)
            decoder.stop()
            decoder.wait(2.0)
            self.assertFalse(decoder.isRunning())
            self.assertTrue(source.isAborted())


if __name__ == '__main__':
    unittest.main()
