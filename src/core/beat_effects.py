from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtGui import QColor

from core.beat_this import VISUAL_INTENSITY_BASELINE, BeatThisResult, visualIntensityAt
from core.config import cfg

if TYPE_CHECKING:
    from core.app_context import AppContext


def _beatSpikeAt(result: BeatThisResult, position: float) -> float:
    intensity = visualIntensityAt(result, position)
    span = 1.0 - VISUAL_INTENSITY_BASELINE
    return max(0.0, min(1.0, (intensity - VISUAL_INTENSITY_BASELINE) / span))


def currentBeatSpike(ctx: AppContext) -> float:
    if not cfg.beat_detection_enabled:
        return 0.0
    manager = getattr(ctx, 'playing_manager', None)
    player = getattr(ctx, 'player', None)
    if manager is None or player is None:
        return 0.0
    try:
        if not player.isPlaying():
            return 0.0
        result = manager.beatThisResult
    except Exception:
        return 0.0
    if result is None:
        return 0.0
    try:
        position = float(player.getSmoothPosition())
    except Exception:
        return 0.0
    return _beatSpikeAt(result, position)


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
