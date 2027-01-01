from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QTransform

from core.beat_this import (
    VISUAL_INTENSITY_BASELINE,
    VISUAL_INTENSITY_TIME_SHIFT,
    BeatThisResult,
    visualIntensityAt,
)
from core.config import cfg

if TYPE_CHECKING:
    from core.app_context import AppContext


def _beatSpikeAt(result: BeatThisResult, position: float) -> float:
    intensity = visualIntensityAt(result, position)
    span = 1.0 - VISUAL_INTENSITY_BASELINE
    return max(0.0, min(1.0, (intensity - VISUAL_INTENSITY_BASELINE) / span))


def _beatPlayback(ctx: AppContext) -> tuple[BeatThisResult, float] | None:
    if not cfg.beat_detection_enabled:
        return None
    manager = getattr(ctx, 'playing_manager', None)
    player = getattr(ctx, 'player', None)
    if manager is None or player is None:
        return None
    try:
        if not player.isPlaying():
            return None
        result = manager.beatThisResult
        if result is None:
            return None
        position = float(player.getSmoothPosition())
    except Exception:
        return None
    return (result, position) if math.isfinite(position) else None


def currentBeatSpike(ctx: AppContext) -> float:
    playback = _beatPlayback(ctx)
    return _beatSpikeAt(*playback) if playback else 0.0


@dataclass
class BeatWave:
    age: float
    strength: float
    origin: QPointF
    word: tuple[int, int] | None = None


def beatSpringDuration() -> float:
    return 0.5 / math.sqrt(cfg.beat_effect_wave_stiffness)


def beatWaves(ctx: AppContext) -> dict[float, tuple[float, float]]:
    if not cfg.beat_effect_wave_enabled or cfg.beat_effect_wave_intensity <= 0:
        return {}
    playback = _beatPlayback(ctx)
    if playback is None:
        return {}
    result, position = playback
    time = position - VISUAL_INTENSITY_TIME_SHIFT
    first = bisect_right(result.beats, time - 1.0 - beatSpringDuration())
    last = bisect_right(result.beats, time)
    return {
        beat: (
            time - beat,
            cfg.beat_effect_wave_intensity
            * _beatSpikeAt(result, beat + VISUAL_INTENSITY_TIME_SHIFT),
        )
        for beat in result.beats[first:last]
    }


def beatWaveTransform(
    waves: Iterable[BeatWave],
    offset: QPointF,
    center: QPointF,
    width: float,
    height: float,
) -> QTransform:
    lift = min(1.0, height / max(1.0, width))
    half_w = max(1.0, width * 0.4)
    half_h = max(1.0, height * 0.4)
    bounce = cfg.beat_effect_wave_bounce
    speed = 0.5 / beatSpringDuration()
    x = y = torque = 0.0
    for wave in waves:
        dx = center.x() - offset.x() - wave.origin.x()
        dy = center.y() - offset.y() - wave.origin.y()
        if abs(dx) + abs(dy) < 0.01:
            continue
        for arm_x in (-half_w, half_w):
            for arm_y in (-half_h, half_h):
                distance = math.hypot(dx + arm_x, dy + arm_y)
                t = (wave.age - min(1.0, distance / 1850.0)) * speed
                if distance < 0.01 or not 0.0 < t < 0.5:
                    continue
                fx = (dx + arm_x) / distance
                fy = (dy + arm_y) / distance
                force = wave.strength / (1.0 + distance / 450.0)
                force *= min(1.0, (0.5 - t) * 10.0) ** 2
                phase = t / 0.06
                smooth = force * (1.0 - bounce) * phase**2 * math.exp(2.0 - 2.0 * phase)
                spring = (
                    2.0
                    * force
                    * bounce
                    * math.exp(-9.0 * t)
                    * (1.0 - math.exp(-65.0 * t))
                )
                x += fx * (smooth + spring * math.sin(18.0 * t))
                y += fy * (smooth + spring * math.sin(20.0 * t))
                torque += (arm_x * (fy - lift) - arm_y * fx) * (
                    smooth + spring * math.sin(23.0 * t)
                )
    if x == y == torque == 0.0:
        return QTransform()
    travel = min(14.0, width * 0.24)
    tilt = min(6.0, 480.0 / max(1.0, width))
    rotation = math.degrees(0.4 * torque * travel / (half_w**2 + half_h**2))
    transform = QTransform()
    transform.translate(
        center.x() + travel * math.tanh(x / 4), center.y() + travel * math.tanh(y / 4)
    )
    transform.rotate(tilt * math.tanh(rotation / tilt))
    transform.translate(-center.x(), -center.y())
    return transform


def backgroundFlashAmount(ctx: AppContext) -> float:
    if not cfg.beat_effect_bg_flash_enabled:
        return 0.0
    strength = max(0.0, min(1.0, float(cfg.beat_effect_bg_flash_intensity)))
    if strength <= 0.0:
        return 0.0
    return currentBeatSpike(ctx) * strength


def flashWhite(color: QColor, amount: float) -> QColor:
    amount = max(0.0, min(1.0, amount))
    if amount <= 0.0:
        return QColor(color)
    return QColor(
        round(color.red() + (255 - color.red()) * amount),
        round(color.green() + (255 - color.green()) * amount),
        round(color.blue() + (255 - color.blue()) * amount),
        color.alpha(),
    )
