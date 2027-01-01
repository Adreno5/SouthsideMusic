from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core.audio.ring import AudioRing


class AudioRingTests(unittest.TestCase):
    def testWrapAndMetadata(self) -> None:
        ring = AudioRing(4, 8, channels=2)
        processed = np.arange(16, dtype=np.float32).reshape(8, 2)
        original = np.linspace(0.0, 1.0, 8, dtype=np.float32)
        for index in range(4):
            ring.writeBlock(
                processed + index,
                original + index,
                index * 8,
                8,
                None if index < 2 else 1.0,
            )
        self.assertFalse(ring.canWrite)
        out_processed = np.zeros((8, 2), dtype=np.float32)
        out_original = np.zeros(8, dtype=np.float32)
        blocks = []
        for _ in range(2):
            block = ring.consume(out_processed, out_original)
            self.assertIsNotNone(block)
            blocks.append((block, out_processed.copy(), out_original.copy()))
        self.assertTrue(ring.canWrite)
        ring.writeBlock(processed + 4, original + 4, 32, 8, 1.0)
        ring.writeBlock(processed + 5, original + 5, 40, 8, 1.0)
        self.assertFalse(ring.canWrite)
        for _ in range(4):
            block = ring.consume(out_processed, out_original)
            self.assertIsNotNone(block)
            blocks.append((block, out_processed.copy(), out_original.copy()))
        self.assertIsNone(ring.consume(out_processed, out_original))
        for index, (block, pcm, orig) in enumerate(blocks):
            self.assertEqual(block.frames, 8)
            self.assertEqual(block.start_index, index * 8)
            self.assertEqual(block.src_frames, 8)
            self.assertEqual(block.block_gain, None if index < 2 else 1.0)
            np.testing.assert_array_equal(pcm, processed + index)
            np.testing.assert_array_equal(orig, original + index)

    def testTrimTailKeepsPrefixFrontier(self) -> None:
        ring = AudioRing(4, 8, channels=2)
        pcm = np.ones((8, 2), dtype=np.float32)
        orig = np.ones(8, dtype=np.float32)
        for index in range(4):
            ring.writeBlock(pcm, orig, index * 8, 8, None)
        frontier = ring.trimTail(24, 0)
        self.assertEqual(frontier, 24)
        self.assertEqual(ring.availableBlocks, 3)
        out_p = np.zeros((8, 2), dtype=np.float32)
        out_o = np.zeros(8, dtype=np.float32)
        for index in range(3):
            block = ring.consume(out_p, out_o)
            self.assertIsNotNone(block)
            self.assertEqual(block.start_index, index * 8)
        self.assertIsNone(ring.consume(out_p, out_o))
        frontier = ring.trimTail(0, 0)
        self.assertEqual(frontier, 0)
        self.assertEqual(ring.availableBlocks, 0)

    def testResetAndFinishedState(self) -> None:
        ring = AudioRing(4, 8, channels=2)
        pcm = np.ones((8, 2), dtype=np.float32)
        orig = np.ones(8, dtype=np.float32)
        ring.writeBlock(pcm, orig, 0, 8, None)
        ring.markFinished()
        self.assertTrue(ring.finished)
        ring.reset()
        self.assertFalse(ring.finished)
        self.assertEqual(ring.availableBlocks, 0)
        out_p = np.zeros((8, 2), dtype=np.float32)
        out_o = np.zeros(8, dtype=np.float32)
        self.assertIsNone(ring.consume(out_p, out_o))
        ring.writeBlock(pcm, orig, 100, 8, None)
        self.assertFalse(ring.finished)
        block = ring.consume(out_p, out_o)
        self.assertIsNotNone(block)
        self.assertEqual(block.start_index, 100)

    def testPartialBlockFrames(self) -> None:
        ring = AudioRing(2, 8, channels=2)
        processed = np.ones((5, 2), dtype=np.float32) * 0.5
        original = np.ones(5, dtype=np.float32) * 0.25
        ring.writeBlock(processed, original, 0, 5, None)
        out_p = np.zeros((8, 2), dtype=np.float32)
        out_o = np.zeros(8, dtype=np.float32)
        block = ring.consume(out_p, out_o)
        self.assertIsNotNone(block)
        self.assertEqual(block.frames, 5)
        np.testing.assert_array_equal(out_p[:5], processed)
        np.testing.assert_array_equal(out_o[:5], original)


if __name__ == '__main__':
    unittest.main()
