from __future__ import annotations

import time
from typing import Any


class PlaybackClock:
    def __init__(self) -> None:
        self._playing = False
        self._static_frame = 0.0
        self._block_end = 0
        self._anchor: tuple[int, int, int, float, int] | None = None

    def reset(self, frame: int) -> None:
        self._anchor = None
        self._static_frame = float(frame)
        self._block_end = int(frame)

    def onBlock(
        self,
        start_index: int,
        src_frames: int,
        frames: int,
        time_info: Any,
        rate: int,
    ) -> None:
        latency = 0.0
        try:
            latency = max(
                0.0,
                float(time_info.outputBufferDacTime)
                - float(time_info.currentTime),
            )
        except (AttributeError, TypeError, ValueError):
            latency = 0.0
        wall_start = time.perf_counter() + latency
        self._anchor = (
            int(start_index),
            int(src_frames),
            max(1, int(frames)),
            wall_start,
            int(rate),
        )
        self._block_end = int(start_index) + int(src_frames)

    def onUnderrun(self) -> None:
        self._anchor = None
        self._static_frame = float(self._block_end)

    def setPlaying(self, playing: bool) -> None:
        if not playing and self._playing:
            self._static_frame = float(self._block_end)
        self._playing = bool(playing)

    def pause(self) -> None:
        self.setPlaying(False)

    def resume(self) -> None:
        self._playing = True

    def positionFrames(self, now: float | None = None) -> float:
        anchor = self._anchor
        if not self._playing or anchor is None:
            return self._static_frame
        start, src_frames, frames, wall_start, rate = anchor
        if now is None:
            now = time.perf_counter()
        progress = (now - wall_start) * rate / frames
        progress = max(0.0, min(1.0, progress))
        return start + src_frames * progress

    def blockEnd(self) -> int:
        return self._block_end

    def blockStart(self) -> int:
        if self._anchor is None:
            return self._block_end
        return self._anchor[0]
