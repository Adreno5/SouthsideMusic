from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True, slots=True)
class RingBlock:
    frames: int
    start_index: int
    src_frames: int
    block_gain: float | None


class AudioRing:
    def __init__(
        self, capacity_blocks: int, blocksize: int, channels: int = 2
    ) -> None:
        self.capacity_blocks = capacity_blocks
        self.blocksize = blocksize
        self.channels = channels
        self._processed = np.zeros(
            (capacity_blocks, blocksize, channels), dtype=np.float32
        )
        self._original = np.zeros((capacity_blocks, blocksize), dtype=np.float32)
        self._frames = [0] * capacity_blocks
        self._starts = [0] * capacity_blocks
        self._sources = [0] * capacity_blocks
        self._gains: list[float | None] = [None] * capacity_blocks
        self._read_index = 0
        self._write_index = 0
        self.finished = False
        self._reconfiguring = False
        self._in_consume = False

    @property
    def availableBlocks(self) -> int:
        return self._write_index - self._read_index

    @property
    def canWrite(self) -> bool:
        return self.availableBlocks < self.capacity_blocks

    @contextmanager
    def reconfigure(self) -> Iterator[None]:
        self._reconfiguring = True
        deadline = time.perf_counter() + 0.05
        while self._in_consume and time.perf_counter() < deadline:
            time.sleep(0)
        try:
            yield
        finally:
            self._reconfiguring = False

    def reset(self) -> None:
        with self.reconfigure():
            self._read_index = 0
            self._write_index = 0
            self.finished = False

    def markFinished(self) -> None:
        self.finished = True

    def clearFinished(self) -> None:
        self.finished = False

    def writeBlock(
        self,
        processed: np.ndarray,
        original: np.ndarray,
        start_index: int,
        src_frames: int,
        block_gain: float | None,
    ) -> None:
        slot = self._write_index % self.capacity_blocks
        frames = min(len(processed), self.blocksize)
        self._processed[slot, :frames, :] = processed[:frames, : self.channels]
        self._original[slot, :frames] = original[:frames]
        self._frames[slot] = frames
        self._starts[slot] = start_index
        self._sources[slot] = src_frames
        self._gains[slot] = block_gain
        self._write_index += 1
        self.finished = False

    def consume(
        self, processed_out: np.ndarray, original_out: np.ndarray
    ) -> RingBlock | None:
        if self._reconfiguring:
            return None
        self._in_consume = True
        try:
            if self._reconfiguring:
                return None
            if self._write_index <= self._read_index:
                return None
            slot = self._read_index % self.capacity_blocks
            frames = self._frames[slot]
            np.copyto(processed_out[:frames], self._processed[slot, :frames])
            np.copyto(original_out[:frames], self._original[slot, :frames])
            block = RingBlock(
                frames=frames,
                start_index=self._starts[slot],
                src_frames=self._sources[slot],
                block_gain=self._gains[slot],
            )
            self._read_index += 1
            return block
        finally:
            self._in_consume = False

    def trimTail(self, guard_frame: int, floor_frame: int) -> int:
        with self.reconfigure():
            read = self._read_index
            write = self._write_index
            kept = 0
            frontier = floor_frame
            for offset in range(write - read):
                slot = (read + offset) % self.capacity_blocks
                end = self._starts[slot] + self._sources[slot]
                if end > guard_frame:
                    break
                kept += 1
                frontier = end
            self._write_index = read + kept
            self.finished = False
            return frontier
