from __future__ import annotations

import logging
import math
import time
from bisect import bisect_left, bisect_right
from typing import cast, override

import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRectF
from PySide6.QtGui import (
    QColor,
    QEnterEvent,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPen,
    Qt,
    QWheelEvent,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from core import theme
from core.app_context import AppContext
from core.color import mixColor
from core.downloader import asyncTask
from core.lyrics import LyricInfo, YRCLyricInfo
from core.qt_utils import toQtInt
from core.smooth import EaseOutTimer, SScrollTimer
from core.time_format import float2time
from services.events import Events, event_bus

_HORIZONTAL_SCROLL_MARGIN = 12.0
_X_SCROLL_SMOOTH_DURATION = 0.3
_X_SCROLL_SMOOTH_POWER = 2
_X_SCROLL_FLIP_RATIO = 0.95


class LyricsViewer(QOpenGLWidget):
    _TRANSLATION_TIME_TOLERANCE = 0.02

    def __init__(
        self,
        ctx: AppContext,
        ft_size: int | None = None,
        transft_size: int | None = None,
        *,
        compact: bool = False,
    ) -> None:
        super().__init__()
        surface_format = self.format()
        surface_format.setSwapInterval(0)
        surface_format.setAlphaBufferSize(8)
        surface_format.setSamples(4)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setFormat(surface_format)
        self._logger = logging.getLogger(__name__)
        self.ctx = ctx
        self._app = ctx.app
        self._mgr = ctx.mgr
        self._transmgr = ctx.transmgr
        self._ymgr = ctx.ymgr
        self._player = ctx.player
        self._mwindow = ctx.main_window
        self._cfg = ctx.config
        self._dp = ctx.playing_page

        self.current_index: int = 0
        self.yrc_current_ratio: float = 0

        self.draw_offset: float = 0
        self.target_draw_offset: float = 0
        self.last_target_draw_offset: float = 0

        self.acc: float = 0
        self.target_acc: float = 0

        self.clip_w_timer = EaseOutTimer(0.09, 2)

        self._compact = compact
        self.ft = QFont(ctx.harmony_font_family, ft_size or (14 if compact else 24))
        if not compact:
            self.ft.setFamilies([
                'Georgia',
                'Noto Serif',
                'Songti SC',
                'Noto Serif CJK SC',
                'Source Han Serif SC',
                'SimSun',
                ctx.harmony_font_family,
            ])
            self.ft.setStyleHint(QFont.StyleHint.Serif)
        self.font_height = QFontMetricsF(self.ft).height()
        self.metri = QFontMetricsF(self.ft)

        self.tft = QFont(
            ctx.harmony_font_family, transft_size or (10 if compact else 11)
        )
        self.theight = QFontMetricsF(self.tft).height()
        self.tmetri = QFontMetricsF(self.tft)

        self.db_ft = QFont(ctx.harmony_font_family, 10)
        self._time_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        self._time_font.setPointSize(9)
        self._time_metrics = QFontMetricsF(self._time_font)
        self._ink = QColor()
        self._accent = QColor()

        self.selecting: bool = False
        self.hovering_lyric: LyricInfo | YRCLyricInfo | None = None
        self.mouse_pos: QPointF | None = None
        self.last_wheel: float = time.time()

        self.x_pad: float = 0
        self.draw_x_offset: float = 0

        self.last_draw: int = time.perf_counter_ns()

        self.setMouseTracking(True)

        self._translation_lookup_key: tuple[int, int] | None = None
        self._translation_by_time: dict[int, str] = {}
        self._shifted_translation_by_time: dict[int, str] = {}
        self._translation_timing_shifted = False
        self._translation_line_times: list[float] = []
        self._translation_lines: list[LyricInfo] = []
        self._text_width_map: dict[str, float] = {}
        self._yrc_width_cache: dict[
            int, tuple[list[float], list[float], list[float]]
        ] = {}

        self.hovering = False

        self.translation_timer = EaseOutTimer(0.4, 4)

        self.x_scroll_timer = EaseOutTimer(
            _X_SCROLL_SMOOTH_DURATION, _X_SCROLL_SMOOTH_POWER
        )
        self._x_scroll_current_index = -1

        self._view_position = 0.0
        self._view_lines: list[LyricInfo | YRCLyricInfo] = []
        self._view_current_index = -1
        self._view_use_yrc = False
        self._view_y_offsets: list[float] = []
        self._view_top_offset = 0.0
        self._view_total_height = 0.0
        self._shown_lines: list[int] = []
        self._line_alphas: dict[int, EaseOutTimer] = {}
        self._layout_key: tuple[object, ...] = ()
        self._line_base_offsets = np.empty(0)
        self._line_translation_offsets = np.empty(0)
        self._layout_translation_factor = -1.0
        self._cached_offsets: list[float] = []
        self._cached_total_height = 0.0
        self._last_layout_ns = time.perf_counter_ns()
        self._last_paint_state: tuple[object, ...] = ()

        self.beat_flash_timer = EaseOutTimer(0.6, 2)
        self.beat_flash_timer.target_value = 0

        self.last_lyric: YRCLyricInfo | LyricInfo | None = None

        self.scroller = SScrollTimer()

        event_bus.subscribe(Events.REPAINT, self._onRepaintTick)
        event_bus.subscribe(Events.PLAY_STORABLE, lambda _: self.prewarmFontMetrics())
        event_bus.subscribe(Events.BEAT_POINT, self._onBeatPoint)
        event_bus.subscribe(
            Events.LYRICS_SCROLLING_DURATION_CHANGED,
            lambda v: setattr(self.scroller, 'duration', int(v)),
        )

    def _onBeatPoint(self):
        if not self.ctx.config.beat_detection_visual_lyrics:
            return
        self.beat_flash_timer.current_value = 1

    def prewarmFontMetrics(self):
        self._text_width_map.clear()
        asyncTask(self._doPrewarm, (), self)

    def _doPrewarm(self):
        time.sleep(2)
        all_texts: set[str] = set()
        for line in self._mgr.parsed:
            all_texts.add(line.content)
        for line in self._transmgr.parsed:
            all_texts.add(line.content)
        for line in self._ymgr.parsed:
            all_texts.add(line.content)
            for char in line.chars:
                all_texts.add(char.char)
        for text in all_texts:
            self._text_width_map[text] = self.metri.horizontalAdvance(text)

    def _onRepaintTick(self, multiple_factor: float = 1.0) -> None:
        if not self.isVisible():
            return
        self.updateDatas(multiple_factor)

    def updateDatas(self, multiple_factor: float = 1.0) -> None:
        self._updateViewLayout(multiple_factor)
        state = (
            self._layout_key,
            self._view_current_index,
            self._view_position if self._view_current_index >= 0 else None,
            round(self.draw_offset, 3),
            round(self.draw_x_offset, 3),
            round(self.translation_timer.current_value, 3),
            round(self.clip_w_timer.current_value, 3),
            round(self.beat_flash_timer.current_value, 3),
            tuple(
                (i, int(timer.current_value)) for i, timer in self._line_alphas.items()
            ),
            self.size(),
            self.mouse_pos,
            self.selecting,
            self._ink.rgba(),
            self.ctx.debugging,
            theme.isDark(),
            self.ctx.config.background_ratio,
            self.ctx.main_window.song_theme.rgba()
            if self.ctx.main_window and self.ctx.main_window.song_theme
            else 0,
        )
        if self.ctx.player.isPlaying() or state != self._last_paint_state:
            self.update()
        self._last_paint_state = state

    def _viewPosition(self) -> float:
        position = self.ctx.playing_manager.getDisplaySmoothPosition()
        if self._usesHandoff():
            return self.ctx.lyrics_manager.timelinePosition(position)
        return position

    def _usesHandoff(self) -> bool:
        return self.ctx.config.enable_lyric_handoff and self is getattr(
            self.ctx.playing_page, 'viewer', None
        )

    def _contentWidth(self) -> float:
        return float(self.width())

    def _contentHeight(self) -> float:
        return float(self.height())

    def _updateViewLayout(self, multiple_factor: float = 1.0) -> None:
        self._last_layout_ns = time.perf_counter_ns()
        if not self._compact:
            background = self._backgroundColor()
            light_paper = (
                0.2126 * background.red()
                + 0.7152 * background.green()
                + 0.0722 * background.blue()
            ) > 145
            self._ink = QColor('#201d19' if light_paper else '#fff8e9')
            dye = self._mwindow.song_theme if self._mwindow else None
            self._accent = mixColor(dye or QColor('#c98748'), self._ink, 0.42)
            self.x_pad = min(110.0, max(12.0, self.width() * 0.16))
        position = self._viewPosition()
        lines, current_index, use_yrc = self._lyricsForPosition(position)
        if not lines:
            self.hovering_lyric = None
            self._view_position = position
            self._view_lines = []
            self._view_current_index = -1
            self._view_use_yrc = False
            self._view_y_offsets = []
            self._view_top_offset = 0.0
            self._view_total_height = 0.0
            self._shown_lines = []
            return

        self.translation_timer.target_value = (
            1.0 if self.ctx.config.show_translation else 0.0
        )
        y_offsets, total_height = self._lineOffsets(lines, use_yrc)
        if not self.selecting:
            self.target_draw_offset = (
                -y_offsets[current_index] if 0 <= current_index < len(y_offsets) else 0
            )
        elif time.time() - self.last_wheel > 3:
            self.selecting = False

        limit = y_offsets[-1]
        self.target_draw_offset = max(-limit, min(0.0, self.target_draw_offset))
        self.scroller.setValue(max(-limit, min(0.0, self.scroller.getValue())))
        self._updateDrawOffset(lines, current_index, multiple_factor)
        if not all(
            math.isfinite(value)
            for value in (self.draw_offset, self.target_draw_offset, self.acc)
        ):
            self.draw_offset = 0
            self.target_draw_offset = 0
            self.acc = 0

        current_baseline = self._currentBaseline(lines, current_index, use_yrc)
        top_offset = self.draw_offset + current_baseline
        self._view_position = position
        self._view_lines = lines
        self._view_current_index = current_index
        self._view_use_yrc = use_yrc
        self._view_y_offsets = y_offsets
        self._view_top_offset = top_offset
        self._view_total_height = total_height
        self._shown_lines = self._visibleIndexes(lines, y_offsets, top_offset)
        for i in self._shown_lines:
            if i not in self._line_alphas:
                self._line_alphas[i] = EaseOutTimer(0.32, 3)
                self._line_alphas[i].target_value = 120
                self._line_alphas[i].current_value = 120
            self._line_alphas[i].target_value = 255 if i == current_index else 120
        for i in list(self._line_alphas):
            if i not in self._shown_lines:
                self._line_alphas.pop(i)
        self._updateXScroll(lines, current_index, position)

    def _hasTranslation(self) -> bool:
        return (
            bool(self._transmgr.parsed) if self.ctx.config.show_translation else False
        )

    def _timeKey(self, value: float) -> int:
        return round(value * 1000)

    def _timesClose(self, left: float, right: float) -> bool:
        return abs(left - right) <= self._TRANSLATION_TIME_TOLERANCE

    def _translationLookupKey(self) -> tuple[int, int]:
        return (
            getattr(self._mgr, 'version', 0),
            getattr(self._transmgr, 'version', 0),
        )

    def _ensureTranslationLookup(self) -> None:
        key = self._translationLookupKey()
        if key == self._translation_lookup_key:
            return

        self._translation_lookup_key = key
        self._translation_by_time = {}
        self._shifted_translation_by_time = {}
        self._translation_timing_shifted = False

        original_lines = [
            line
            for line in self._mgr.parsed
            if line.content.strip() and not line.isMetadata
        ]
        translated_lines = [
            line
            for line in self._transmgr.parsed
            if line.content.strip() and not line.isMetadata
        ]
        self._translation_lines = translated_lines
        self._translation_line_times = [line.time for line in translated_lines]

        for line in translated_lines:
            self._translation_by_time[self._timeKey(line.time)] = line.content.strip()

        missing_lines = len(original_lines) - len(translated_lines)
        if not translated_lines or missing_lines < 1:
            return

        empty_times = getattr(self._transmgr, 'empty_times', [])
        if not all(
            any(self._timesClose(empty_time, line.time) for empty_time in empty_times)
            for line in original_lines[:missing_lines]
        ):
            return

        shifted_timestamps_match = all(
            self._timesClose(translated_line.time, original_line.time)
            for translated_line, original_line in zip(
                translated_lines, original_lines[missing_lines:]
            )
        )
        if not shifted_timestamps_match:
            return

        self._translation_timing_shifted = True
        self._shifted_translation_by_time = {
            self._timeKey(original_line.time): translated_line.content.strip()
            for original_line, translated_line in zip(original_lines, translated_lines)
        }

    def _translationTimeForLine(
        self,
        line: LyricInfo | YRCLyricInfo,
        use_yrc: bool | None = None,
    ) -> float:
        if not hasattr(line, 'chars'):
            return line.time
        yrc_time = line.time
        if self._translationLineAt(yrc_time) is not None:
            return yrc_time
        if use_yrc and self._mgr.parsed:
            lrc_line = self._mgr.getCurrentLyric(yrc_time)
            if lrc_line.content.strip():
                return lrc_line.time
        return yrc_time

    def _translationLineAt(self, time_value: float) -> LyricInfo | None:
        times = self._translation_line_times
        if not times:
            return None
        index = bisect_left(times, time_value)
        for pair_index in (index - 1, index):
            if 0 <= pair_index < len(times):
                line = self._translation_lines[pair_index]
                if abs(line.time - time_value) <= self._TRANSLATION_TIME_TOLERANCE:
                    return line
        return None

    def _translationTextForLine(
        self,
        line: LyricInfo | YRCLyricInfo,
        use_yrc: bool | None = None,
    ) -> str:
        if self._usesHandoff():
            return '' if line.isMetadata else line.translation
        if not line.content.strip() or line.isMetadata or not self._transmgr.parsed:
            return ''
        self._ensureTranslationLookup()
        trans_time = self._translationTimeForLine(line, use_yrc)

        if self._translation_timing_shifted:
            return self._shifted_translation_by_time.get(self._timeKey(trans_time), '')

        direct_match = self._translation_by_time.get(self._timeKey(trans_time))
        if direct_match is not None:
            return direct_match

        trans_line = self._translationLineAt(trans_time)
        if trans_line is not None:
            return trans_line.content.strip()
        return ''

    def _shouldDrawTranslationForLine(
        self,
        line: LyricInfo | YRCLyricInfo,
        use_yrc: bool,
        is_current_line: bool,
    ) -> bool:
        return bool(self._translationTextForLine(line, use_yrc))

    def _currentLineBaseline(self, has_translation: bool = False) -> float:
        cur = self.translation_timer.current_value
        block_height = self.font_height + (
            (2 + self.theight) * cur if has_translation else 0
        )
        anchor = 0.5 if self._compact else 0.43
        return (self._contentHeight() - block_height) * anchor + self.metri.ascent()

    def _lyricsForPosition(
        self, position: float
    ) -> tuple[list[LyricInfo | YRCLyricInfo], int, bool]:
        if self._usesHandoff():
            manager = self.ctx.lyrics_manager
            return manager.parsed, manager.getCurrentIndex(position), True
        use_yrc = self._ymgr.hasYrcTiming()
        if use_yrc:
            return (
                cast(list[LyricInfo | YRCLyricInfo], self._ymgr.parsed),
                self._ymgr.getCurrentIndex(position),
                use_yrc,
            )  # type: ignore
        return (
            cast(list[LyricInfo | YRCLyricInfo], self._mgr.parsed),
            self._mgr.getCurrentIndex(position),
            use_yrc,
        )  # type: ignore

    def _lineOffsets(
        self,
        lines: list[LyricInfo | YRCLyricInfo],
        use_yrc: bool,
    ) -> tuple[list[float], float]:
        key = (
            id(lines),
            len(lines),
            use_yrc,
            getattr(self._ymgr, 'cur', ''),
            id(lines[0]) if lines else 0,
            id(lines[-1]) if lines else 0,
            self._translationLookupKey(),
            self.ft.toString(),
            self.tft.toString(),
            self.font_height,
            self.theight,
            self.ctx.config.lyrics_line_spacing,
            self.ctx.config.lyrics_animation_type,
        )
        if key != self._layout_key:
            self._layout_key = key
            self._yrc_width_cache.clear()
            spacing = self.ctx.config.lyrics_line_spacing
            steps = np.full(len(lines), self.font_height * (1 + 0.95 * spacing))
            translated = np.array(
                [bool(self._translationTextForLine(line, use_yrc)) for line in lines],
                dtype=np.float64,
            )
            self._line_base_offsets = np.concatenate(([0.0], np.cumsum(steps)))
            self._line_translation_offsets = np.concatenate((
                [0.0],
                np.cumsum(translated * (self.theight + 2)),
            ))
            self._layout_translation_factor = -1.0
        factor = (
            self.translation_timer.current_value
            if self.ctx.config.lyrics_animation_type == 'physics'
            else self.translation_timer.target_value
        )
        if factor != self._layout_translation_factor:
            offsets = self._line_base_offsets + self._line_translation_offsets * factor
            self._cached_offsets = offsets[:-1].tolist()
            self._cached_total_height = float(offsets[-1])
            self._layout_translation_factor = factor
        return self._cached_offsets, self._cached_total_height

    def _currentBaseline(
        self,
        lines: list[LyricInfo | YRCLyricInfo],
        current_index: int,
        use_yrc: bool,
    ) -> float:
        current_has_trans = (
            bool(self._translationTextForLine(lines[current_index], use_yrc))
            if 0 <= current_index < len(lines)
            else False
        )
        return self._currentLineBaseline(current_has_trans)

    def _updateDrawOffset(
        self,
        lines: list[LyricInfo | YRCLyricInfo],
        current_index: int,
        multiple_factor: float = 1.0,
    ) -> None:
        if self.ctx.config.lyrics_animation_type == 'scrolling':
            duration = int(self._cfg.lyrics_scrolling_duration)
            if 0 <= current_index < len(lines) - 1:
                line_duration = max(
                    1,
                    int(
                        (lines[current_index + 1].time - lines[current_index].time)
                        * 1000
                    ),
                )
                duration = min(duration, line_duration)
            if (
                not self.selecting
                and self.last_target_draw_offset != self.target_draw_offset
            ):
                event_bus.emit(Events.LYRICS_LINE_DURATION, duration)
                self.scroller.scrollTo(int(self.target_draw_offset), duration=duration)
                self.last_target_draw_offset = self.target_draw_offset
            if (
                len(self.scroller.animating_objs) == 0
                and self.scroller.getValue() != int(self.target_draw_offset)
                and not self.selecting
            ):
                event_bus.emit(Events.LYRICS_LINE_DURATION, duration)
                self.scroller.scrollTo(int(self.target_draw_offset), duration=duration)
            self.draw_offset = self.scroller.getValue()
        else:
            self.target_acc = (
                (self.target_draw_offset - self.draw_offset)
                * self._cfg.lyrics_smooth_factor
                * multiple_factor
            )
            self.acc += (
                (self.target_acc - self.acc)
                * self._cfg.acceleration_smooth_factor
                * multiple_factor
            )

            if self.draw_offset != self.target_draw_offset:
                self.draw_offset += self.acc

    def _xScrollClipWidth(self) -> float:
        inset = 0.0 if self._compact else self.x_pad
        return max(1.0, self._contentWidth() - inset - _HORIZONTAL_SCROLL_MARGIN)

    def _updateXScroll(
        self,
        lines: list[LyricInfo | YRCLyricInfo],
        current_index: int,
        position: float,
    ) -> None:
        if current_index < 0 or current_index >= len(lines):
            self._x_scroll_current_index = -1
            self.x_scroll_timer.reset()
            self.draw_x_offset = 0.0
            return
        if current_index != self._x_scroll_current_index:
            self._x_scroll_current_index = current_index
            self.x_scroll_timer.reset()

        line = lines[current_index]
        content = line.content.strip()
        text_width = self._textWidth(content)
        clip_width = self._xScrollClipWidth()
        overflow = max(0.0, text_width - clip_width)
        if overflow <= 0:
            self.x_scroll_timer.reset()
            self.draw_x_offset = 0.0
            return

        has_word_timing = bool(
            self._view_use_yrc and not line.isMetadata and getattr(line, 'chars', None)
        )
        if has_word_timing:
            _ratio, clip_w = self._yrcClipPayload(line, position)
            if not self._compact:
                self.draw_x_offset = -min(
                    overflow, max(0.0, clip_w - clip_width * 0.66)
                )
                return
            page_width = clip_width * _X_SCROLL_FLIP_RATIO
            page = int(clip_w // page_width)
            target = max(-overflow, min(0.0, -page * page_width))
            self.x_scroll_timer.target_value = target
            self.draw_x_offset = self.x_scroll_timer.current_value
        else:
            progress = self._linePlaybackProgress(lines, current_index, position)
            eased = 1.0 - pow(1.0 - progress, 3)
            self.draw_x_offset = -overflow * eased

    def _linePlaybackProgress(
        self,
        lines: list[LyricInfo | YRCLyricInfo],
        current_index: int,
        position: float,
    ) -> float:
        if current_index < 0 or current_index >= len(lines):
            return 0.0
        line = lines[current_index]
        if current_index + 1 < len(lines):
            next_time = lines[current_index + 1].time
        else:
            next_time = line.time + max(
                float(getattr(line, 'duration', 0.0)),
                3.0,
            )
        line_duration = getattr(line, 'duration', 0.0)
        if line_duration > 0:
            next_time = max(next_time, line.time + line_duration)
        duration = max(0.001, next_time - line.time)
        return max(0.0, min(1.0, (position - line.time) / duration))

    def _visibleIndexes(
        self,
        lines: list[LyricInfo | YRCLyricInfo],
        y_offsets: list[float],
        top_offset: float,
    ) -> list[int]:
        start = bisect_left(y_offsets, -top_offset - self.font_height - self.theight)
        end = bisect_right(
            y_offsets, self._contentHeight() - top_offset + self.font_height
        )
        return list(range(start, min(end, len(lines))))

    def _colorPayload(self, color: QColor) -> dict[str, int]:
        return {
            'r': color.red(),
            'g': color.green(),
            'b': color.blue(),
            'a': color.alpha(),
        }

    def _payloadColor(self, payload: dict[str, int]) -> QColor:
        return QColor(payload['r'], payload['g'], payload['b'], payload['a'])

    def _primaryColorForLine(
        self,
        line: LyricInfo | YRCLyricInfo,
        is_current_line: bool,
        alpha: float,
    ) -> QColor:
        if not self._compact:
            color = QColor(self._ink)
            color.setAlpha(int(alpha))
            return color
        if is_current_line:
            if line.isMetadata:
                tar_color = QColor(255, 255, 255)
            else:
                tar_color = QColor(255, 255, 255) if theme.isDark() else QColor(0, 0, 0)
        else:
            tar_color = (
                QColor(240, 240, 240, 120)
                if theme.isDark()
                else QColor(55, 55, 55, 120)
            )
        tar_color.setAlpha(int(alpha))

        return (
            mixColor(
                self._mwindow.song_theme, tar_color, self._cfg.background_ratio / 2
            )
            if self._mwindow and self._mwindow.song_theme
            else tar_color
        )

    def _translationColor(self, alpha: float) -> QColor:
        if not self._compact:
            color = QColor(self._ink)
            color.setAlpha(round(alpha * self.translation_timer.current_value * 0.78))
            return color
        cur = self.translation_timer.current_value * 0.6
        return (
            QColor(255, 255, 255, int(alpha * cur))
            if theme.isDark()
            else QColor(0, 0, 0, int(alpha * cur))
        )

    def _textWidth(self, text: str) -> float:
        width = self._text_width_map.get(text)
        if width is None:
            width = self.metri.horizontalAdvance(text)
            self._text_width_map[text] = width
        return width

    def _yrcClipPayload(
        self,
        line: LyricInfo | YRCLyricInfo,
        position: float,
    ) -> tuple[float, float]:
        if not isinstance(line, YRCLyricInfo) or line.isMetadata:
            return 0.0, 0.0

        content = line.content.strip()
        if not content:
            return 0.0, 0.0

        total_width = self._textWidth(content)
        if total_width <= 0:
            return 0.0, 0.0
        if not line.chars:
            if line.duration <= 0:
                return 0.0, 0.0
            ratio = max(0.0, min(1.0, (position - line.time) / line.duration))
            return ratio, total_width * ratio

        cached = self._yrc_width_cache.get(id(line))
        if cached is None:
            starts: list[float] = []
            widths: list[float] = []
            cumulative = [0.0]
            for ch in line.chars:
                starts.append(ch.start)
                width = self._textWidth(ch.char)
                widths.append(width)
                cumulative.append(cumulative[-1] + width)
            cached = (starts, widths, cumulative)
            self._yrc_width_cache[id(line)] = cached
        starts, widths, cumulative = cached
        index = max(0, bisect_right(starts, position) - 1)
        while index > 0 and starts[index - 1] == starts[index]:
            index -= 1
        filled_width = cumulative[index]
        for char_index in range(index, len(line.chars)):
            ch = line.chars[char_index]
            if ch.start > position:
                break
            if ch.duration <= 0:
                progress = 1.0
            else:
                progress = (position - ch.start) / ch.duration
            if progress >= 1.0:
                filled_width = cumulative[char_index + 1]
                continue
            filled_width += widths[char_index] * max(0.0, progress)
            break

        ratio = max(0.0, min(1.0, filled_width / total_width))
        return ratio, filled_width

    def _renderLinePayload(self, index: int) -> dict[str, object]:
        line = self._view_lines[index]
        is_current = index == self._view_current_index
        timer = self._line_alphas.get(index)
        alpha = int(
            timer.current_value if timer is not None else (255 if is_current else 120)
        )
        baseline = toQtInt(self._view_top_offset + self._view_y_offsets[index])
        center_y = self.height() * 0.5
        indent = 0.0
        if not self._compact:
            focus = max(0.0, min(1.0, (alpha - 120) / 135))
            distance = abs(baseline - self.height() * 0.43) / max(
                1, self.height() * 0.57
            )
            context_alpha = 165 - 95 * min(1.0, distance)
            if self.selecting:
                context_alpha = max(150, context_alpha)
            alpha = round(context_alpha + (255 - context_alpha) * focus)
            indent = (1.0 - focus) * min(16.0, self.x_pad * 0.24)
        color = self._primaryColorForLine(line, is_current, alpha)
        if is_current and self.ctx.debugging:
            color = QColor(0, 255, 0)
        base_color = QColor(color)
        base_color.setAlpha(90 + int(30 * self.beat_flash_timer.current_value))
        has_yrc = bool(
            is_current
            and self._view_use_yrc
            and isinstance(line, YRCLyricInfo)
            and not line.isMetadata
            and line.content.strip()
        )
        clip_width = 0.0
        clip_ratio = 0.0
        if has_yrc:
            ratio, target = self._yrcClipPayload(line, self._view_position)
            self.clip_w_timer.target_value = target
            self.clip_w_timer.current_value = min(
                target, self.clip_w_timer.current_value
            )
            clip_width = self.clip_w_timer.current_value
            width = self._textWidth(line.content.strip())
            clip_ratio = max(0.0, min(1.0, clip_width / width)) if width else 0.0
            self.current_index = index
            self.yrc_current_ratio = ratio
            if self._compact:
                color.setAlpha(200 + int(55 * self.beat_flash_timer.current_value))
            else:
                base_color.setAlpha(145)
        elif self._compact:
            beat_alpha = 55 if is_current else 10
            color.setAlpha(
                max(
                    0,
                    color.alpha()
                    - beat_alpha
                    + int(beat_alpha * self.beat_flash_timer.current_value),
                )
            )
        translation = (
            self._translationTextForLine(line, self._view_use_yrc)
            if self._shouldDrawTranslationForLine(line, self._view_use_yrc, is_current)
            else ''
        )
        translation_x = self.x_pad + indent
        if translation and is_current and not self._compact:
            overflow = (
                self.tmetri.horizontalAdvance(translation) - self._xScrollClipWidth()
            )
            if overflow > 0:
                progress = self._linePlaybackProgress(
                    self._view_lines, index, self._view_position
                )
                translation_x -= overflow * progress * progress * (3 - 2 * progress)
        return {
            'index': index,
            'time': line.time,
            'text': line.content.strip(),
            'is_current': is_current,
            'is_metadata': line.isMetadata,
            'x': float(
                toQtInt(
                    self.x_pad + indent + (self.draw_x_offset if is_current else 0.0)
                )
            ),
            'baseline_y_from_center': baseline - center_y,
            'top_y_from_center': toQtInt(baseline - self.metri.ascent()) - center_y,
            'bottom_y_from_center': (
                toQtInt(baseline - self.metri.ascent())
                + toQtInt(self.font_height)
                - center_y
            ),
            'primary_color': self._colorPayload(color),
            'yrc_base_color': self._colorPayload(base_color),
            'has_yrc': has_yrc,
            'yrc_clip_ratio': clip_ratio,
            'yrc_clip_width': clip_width,
            'translation': translation,
            'translation_x': float(toQtInt(translation_x)),
            'translation_baseline_y_from_center': toQtInt(
                baseline + self.metri.descent() + 2 + self.tmetri.ascent()
            )
            - center_y,
            'translation_color': self._colorPayload(self._translationColor(alpha)),
        }

    def lyricLayoutPayload(self) -> dict[str, object]:
        if not self.isVisible():
            now = time.perf_counter_ns()
            screen = self.window().screen()
            elapsed = min((now - self._last_layout_ns) / 1_000_000_000, 0.1)
            self._updateViewLayout(elapsed * (screen.refreshRate() if screen else 60))
        return {
            'schema': 'southside_lyric_layout_v2',
            'ready': bool(self._view_lines),
            'position': self._view_position,
            'use_yrc': self._view_use_yrc,
            'translation_enabled': bool(self._cfg.show_translation),
            'current_index': self._view_current_index,
            'canvas_width': self.width(),
            'canvas_height': self.height(),
            'center_y': self.height() * 0.5,
            'primary_font_size_px': (
                self.ft.pixelSize()
                if self.ft.pixelSize() > 0
                else self.ft.pointSizeF() * self.logicalDpiY() / 72.0
            ),
            'translation_font_size_px': (
                self.tft.pixelSize()
                if self.tft.pixelSize() > 0
                else self.tft.pointSizeF() * self.logicalDpiY() / 72.0
            ),
            'lines': [self._renderLinePayload(i) for i in self._shown_lines],
        }

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self.mouse_pos = event.position()
        return super().mouseMoveEvent(event)

    def _backgroundColor(self) -> QColor:
        background = getattr(self.parentWidget(), 'bg_color', None)
        if background is None:
            mwindow = self.ctx.main_window
            if mwindow:
                window_color = QColor(mwindow.backgroundColor)
                background = mixColor(
                    mwindow.song_theme or window_color,
                    window_color,
                    self._cfg.background_ratio,
                )
            else:
                background = self.palette().window().color()
        return background

    @override
    def paintGL(self) -> None:
        painter = QPainter(self)
        try:
            background = self._backgroundColor()
            painter.fillRect(self.rect(), background)
            self._paintLyrics(painter)
            self._paintMargin(painter)
            if self._shown_lines and self.height() > 0:
                edge = min(0.095, self.font_height / self.height())
                transparent = QColor(background)
                transparent.setAlpha(0)
                fade = QLinearGradient(0, 0, 0, self.height())
                fade.setColorAt(0, background)
                fade.setColorAt(edge, transparent)
                fade.setColorAt(1 - edge, transparent)
                fade.setColorAt(1, background)
                painter.fillRect(self.rect(), fade)
        finally:
            painter.end()

    def _lineIndexAt(self, y: float) -> int:
        local_y = y - self._view_top_offset + self.metri.ascent() + 3
        offsets = self._view_y_offsets
        index = bisect_right(offsets, local_y) - 1
        if (
            index < 0
            or local_y >= self._view_total_height
            or index not in self._shown_lines
        ):
            return -1
        return index

    def _paintMargin(self, painter: QPainter) -> None:
        painter.setFont(self._time_font)
        right = self.x_pad - 12
        for index in self._shown_lines:
            line = self._view_lines[index]
            if not line.content.strip():
                continue
            baseline = self._view_top_offset + self._view_y_offsets[index]
            y = baseline - self.metri.capHeight() * 0.45
            active = index == self._view_current_index
            hovered = line is self.hovering_lyric
            if not active and not hovered:
                tick = QColor(self._ink)
                tick.setAlpha(54)
                painter.fillRect(QRectF(right - 5, y, 5, 1), tick)
                continue
            color = self._accent if active else self._ink
            info = float2time(line.song_time if self._usesHandoff() else line.time)
            label = f'{info.minutes:02d}:{info.seconds:02d}'
            left = right - max(
                self._time_metrics.horizontalAdvance(label), self.x_pad * 0.62
            )
            if left < 4:
                painter.fillRect(QRectF(max(1.0, right - 7), y - 1, 7, 2), color)
                continue
            painter.setPen(color)
            painter.drawText(QPointF(left, y - 3), label)
            width = right - left
            quiet = QColor(color)
            quiet.setAlpha(72)
            y += 4
            if (
                active
                and isinstance(line, YRCLyricInfo)
                and line.chars
                and line.duration > 0
            ):
                for word in line.chars:
                    start = max(0.0, min(1.0, (word.start - line.time) / line.duration))
                    end = max(
                        start,
                        min(
                            1.0,
                            (word.start + word.duration - line.time) / line.duration,
                        ),
                    )
                    sounding = (
                        word.start <= self._view_position < word.start + word.duration
                    )
                    height = (
                        5.0 + 2 * self.beat_flash_timer.current_value
                        if sounding
                        else 1.5
                    )
                    painter.fillRect(
                        QRectF(
                            left + start * width,
                            y - height,
                            max(0.8, (end - start) * width - 1),
                            height,
                        ),
                        color if self._view_position >= word.start else quiet,
                    )
            elif active:
                progress = self._linePlaybackProgress(
                    self._view_lines, index, self._view_position
                )
                painter.fillRect(QRectF(left, y, width, 1), quiet)
                painter.fillRect(QRectF(left, y - 1, width * progress, 2), color)

    def _paintLyrics(self, painter: QPainter) -> None:
        if not self.isVisible():
            return

        lines = self._view_lines
        if not lines:
            return
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        painter.setFont(self.ft)
        self.hovering_lyric = None
        if self.mouse_pos is not None:
            hovered = self._lineIndexAt(self.mouse_pos.y())
            if hovered >= 0:
                self.hovering_lyric = lines[hovered]
        painter.save()
        if not self._compact:
            painter.setClipRect(
                QRectF(self.x_pad, 0, self._xScrollClipWidth(), self.height()),
                Qt.ClipOperation.IntersectClip,
            )

        for i in self._shown_lines:
            line = lines[i]
            render_line = self._renderLinePayload(i)
            y = cast(float, render_line['baseline_y_from_center']) + self.height() * 0.5
            x = cast(float, render_line['translation_x'])
            text_x = cast(float, render_line['x'])
            color = self._payloadColor(
                cast(dict[str, int], render_line['primary_color'])
            )

            if self.ctx.debugging:
                painter.setPen(QPen(QColor(255, 0, 0), 1))
                painter.drawLine(0, toQtInt(y), self.width(), toQtInt(y))
                painter.setFont(self.db_ft)
                painter.drawText(10, toQtInt(y + 15), f'Baseline {toQtInt(y)}')
                painter.setFont(self.ft)

            content = line.content.strip()
            if render_line['has_yrc']:
                base_color = self._payloadColor(
                    cast(dict[str, int], render_line['yrc_base_color'])
                )
                painter.setPen(base_color)
                painter.drawText(toQtInt(text_x), toQtInt(y), content)

                yrc_current_ratio = cast(float, render_line['yrc_clip_ratio'])
                clip_w = cast(float, render_line['yrc_clip_width'])
                if clip_w > 0:
                    clip_y = (
                        cast(float, render_line['top_y_from_center'])
                        + self.height() * 0.5
                    )
                    clip_h = cast(float, render_line['bottom_y_from_center']) - cast(
                        float, render_line['top_y_from_center']
                    )
                    painter.save()
                    if self.ctx.debugging and 0.0 < yrc_current_ratio < 1.0:
                        painter.setPen(QPen(QColor(120, 0, 255), 1))
                        _x = toQtInt(text_x + clip_w)
                        painter.drawLine(_x, clip_y, _x, clip_y + clip_h)
                        painter.setFont(self.db_ft)
                        painter.drawText(
                            _x + 5,
                            clip_y,
                            f'YRC Clip Progress: {yrc_current_ratio:.3f}',
                        )
                        painter.setFont(self.ft)
                    painter.setClipRect(
                        QRectF(text_x, clip_y, clip_w, clip_h),
                        Qt.ClipOperation.IntersectClip,
                    )
                    painter.setPen(color)
                    painter.drawText(toQtInt(text_x), toQtInt(y), content)
                    painter.restore()
            else:
                painter.setPen(color)
                painter.drawText(
                    toQtInt(text_x),
                    toQtInt(y),
                    content,
                )

            if self.ctx.debugging:
                center = self.height() // 2

                painter.setPen(QPen(QColor(255, 120, 120), 1))
                delta_ = -int(self.target_draw_offset - self.draw_offset) + center
                painter.drawLine(self.width() - 200, delta_, self.width(), delta_)
                painter.setFont(self.db_ft)
                painter.drawText(self.width() - 200, delta_ + 15, 'Offset Target')

                painter.setPen(QPen(QColor(120, 255, 255), 1))
                painter.drawLine(self.width() - 200, center, self.width(), center)
                painter.drawText(self.width() - 200, center + 15, 'Offset')

                painter.setPen(QPen(QColor(255, 75, 255), 1))
                delta_ = -int(self.target_acc) + center
                painter.drawLine(self.width() - 400, delta_, self.width() - 200, delta_)
                painter.drawText(self.width() - 400, delta_ + 15, 'Acceleration Target')

                painter.setPen(QPen(QColor(75, 75, 255), 1))
                delta_ = -int(self.target_acc - self.acc) + center
                painter.drawLine(self.width() - 400, delta_, self.width() - 200, delta_)
                painter.drawText(self.width() - 400, delta_ + 15, 'Acceleration')

            translation_text = cast(str, render_line['translation'])
            translation_color = self._payloadColor(
                cast(dict[str, int], render_line['translation_color'])
            )
            if translation_text and translation_color.alpha() > 0:
                translation_y = (
                    cast(float, render_line['translation_baseline_y_from_center'])
                    + self.height() * 0.5
                )
                painter.setFont(self.tft)
                painter.setPen(translation_color)
                painter.drawText(
                    toQtInt(x),
                    toQtInt(translation_y),
                    translation_text,
                )
                painter.setFont(self.ft)

        painter.restore()

    def enterEvent(self, event: QEnterEvent) -> None:
        self.hovering = True
        return super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self.mouse_pos = None
        self.selecting = False
        self.hovering_lyric = None
        self.hovering = False
        return super().leaveEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        self.selecting = True
        self.mouse_pos = event.position()
        delta = event.pixelDelta().y() or event.angleDelta().y()
        if self.ctx.config.lyrics_animation_type == 'scrolling':
            self.scroller.scrollValue(delta)
        else:
            self.target_draw_offset += delta
        self.last_wheel = time.time()
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        index = self._lineIndexAt(event.position().y())
        if index >= 0 and event.button() == Qt.MouseButton.LeftButton:
            line = self._view_lines[index]
            if self._usesHandoff():
                manager = self.ctx.lyrics_manager
                if line.track_index == manager.current_track:
                    self._player.setPosition(line.song_time)
                elif 0 <= line.track_index < len(manager.tracks):
                    self.ctx.playing_manager.playStorable(
                        manager.tracks[line.track_index].song,
                        restore_position=line.song_time,
                    )
            else:
                self._player.setPosition(line.time)
            self.selecting = False
            self.hovering_lyric = None
            self.mouse_pos = None
        return super().mousePressEvent(event)
