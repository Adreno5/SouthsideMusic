from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from queue import Empty, Full, Queue
from typing import TYPE_CHECKING, override
from typing import cast as _cast

import PySide6
import numpy as np
from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    Qt,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)
from views.widgets.ui import (
    TransparentToolButton,
)

from core import theme
from core.app_context import AppContext
from core.audio_player import AudioPlayer
from core.color import mixColor
from core.config import cfg
from core.frame_profiler import frame_profiler
from core.free_threaded_worker import jsonFloatArray
from core.i18n import tr
from core.icons import bindIcon
from core.lyrics import LRCLyricParser, LyricInfo, YRCLyricInfo, YRCLyricParser
from core.models import SongStorable
from core.qt_utils import toQtInt
from core.smooth import EaseInOutTimer, EaseOutTimer
from core.time_format import float2time
from core.ws_server import QObjectHandler
from services.events import Events, event_bus
from views.widgets.image_label import SImageLabel
from views.pages.setting_page import SettingPage
from views.widgets.translation_handler import TranslationHandler

if TYPE_CHECKING:
    from views.windows.main_window import MainWindow
    from views.pages.playing_page import PlayingPage


class PlayingControllerLyricsViewer(QWidget):
    def __init__(
        self,
        ctx: AppContext,
    ):
        super().__init__()
        self._logger = logging.getLogger(__name__)
        self.ctx = ctx
        self._app = ctx.app
        self._mgr = ctx.mgr
        self._ymgr = ctx.ymgr
        self._player = ctx.player
        self._mwindow = ctx.main_window
        self._cfg = ctx.config
        self._dp = ctx.playing_page

        self.ft = QFont(ctx.harmony_font_family, 9)
        self.font_height = QFontMetricsF(self.ft).height()
        self.metri = QFontMetricsF(self.ft)

        self.last_draw: int = time.perf_counter_ns()

        self._lyrics_ready = True
        self._prewarm_version = 0
        self._current_line: LyricInfo | YRCLyricInfo | None = None
        self._draw_position = 0.0
        self._width_key: tuple[object, ...] = ()
        self._last_paint_state: tuple[object, ...] = ()

        self.refresh_rate = max(60, ctx.app.primaryScreen().refreshRate() / 2)
        self._logger.info(f'{self.refresh_rate=}')

        self.delta = 1 / self.refresh_rate

        event_bus.subscribe(Events.REFRESH_RATE_CHANGED, self._onRefreshRateChanged)
        event_bus.subscribe(Events.REPAINT, self._onRepaintTick)

    def prewarmFontMetrics(self):
        self._lyrics_ready = False
        self._prewarm_version += 1
        version = self._prewarm_version
        QTimer.singleShot(0, lambda: self._doPrewarm(version))

    def _doPrewarm(self, version: int):
        if version != self._prewarm_version:
            return
        all_texts: set[str] = set()
        for mgr in (self._mgr, self._ymgr):
            for line in mgr.parsed:
                content = line.content.strip()
                if content:
                    all_texts.add(content)
                if isinstance(line, YRCLyricInfo):
                    for ch in line.chars:
                        c = ch.char.strip()
                        if c:
                            all_texts.add(c)
        for text in all_texts:
            self.metri.horizontalAdvance(text)
        self._lyrics_ready = True
        self.update()

    def _onRepaintTick(self, _multiple_factor: float = 1.0) -> None:
        if not self.isVisible():
            return
        position = self.ctx.playing_manager.getDisplaySmoothPosition()
        current: LyricInfo | YRCLyricInfo | None
        if self._ymgr.hasYrcTiming():
            current = self._ymgr.getCurrentLyric(position)
        elif self._mgr.parsed:
            current = self._mgr.getCurrentLyric(position)
        else:
            current = None

        text = current.content.strip() if current else ''
        width_key = (text, self.ft.toString())
        if width_key != self._width_key:
            self._width_key = width_key
            target = math.ceil(self.metri.horizontalAdvance(text)) + 20 if text else 1
            if self.width() != target:
                self.setFixedWidth(target)
        self._current_line = current
        self._draw_position = position
        state = (
            id(current),
            position,
            self.size(),
            theme.isDark(),
            self._cfg.background_ratio,
        )
        if state != self._last_paint_state:
            self.update()
        self._last_paint_state = state

    def _lineColor(self, line: LyricInfo | YRCLyricInfo) -> QColor:
        if line.isMetadata:
            tar_color = QColor(255, 255, 255)
        else:
            tar_color = QColor(255, 255, 255) if theme.isDark() else QColor(0, 0, 0)

        return (
            mixColor(
                self._mwindow.song_theme, tar_color, self._cfg.background_ratio / 2
            )
            if self._mwindow and self._mwindow.song_theme
            else tar_color
        )

    def _onRefreshRateChanged(self) -> None:
        self.refresh_rate = max(60, self.window().screen().refreshRate() / 2)
        self._logger.info(f'{self.refresh_rate=}')
        self.delta = 1 / self.refresh_rate

    def _currentLineBaseline(self) -> float:
        return (self.height() - self.font_height) * 0.5 + self.metri.ascent()

    def paintEvent(self, event: QPaintEvent) -> None:
        current_line = self._current_line
        if current_line is None or not self._lyrics_ready:
            return
        if not self.isVisible():
            return

        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        painter.setFont(self.ft)

        y = self._currentLineBaseline()
        content = current_line.content.strip()
        color = self._lineColor(current_line)

        if isinstance(current_line, YRCLyricInfo) and not current_line.isMetadata:
            base_color = QColor(color)
            base_color.setAlpha(120)
            painter.setPen(base_color)
            painter.drawText(0, toQtInt(y), content)

            clip_y = toQtInt(y - self.metri.ascent())
            clip_h = toQtInt(self.font_height)
            x = 0.0
            for ch in current_line.chars:
                text_width = self.metri.horizontalAdvance(ch.char)
                if ch.duration <= 0:
                    progress = 1.0 if self._draw_position >= ch.start else 0.0
                else:
                    progress = (self._draw_position - ch.start) / ch.duration
                progress = max(0.0, min(1.0, progress))
                clip_w = text_width * progress
                if clip_w > 0:
                    painter.save()
                    painter.setClipRect(QRectF(x, clip_y, clip_w, clip_h))
                    painter.setPen(color)
                    painter.drawText(0, toQtInt(y), content)
                    painter.restore()
                x += text_width
        else:
            painter.setPen(color)
            painter.drawText(0, toQtInt(y), content)

        painter.end()


class PlayingController(QOpenGLWidget):
    _fftDisplayReady = Signal(int, object)

    def __init__(
        self,
        ctx: AppContext,
    ) -> None:
        super().__init__()
        surface_format = self.format()
        surface_format.setSwapInterval(0)
        surface_format.setAlphaBufferSize(8)
        surface_format.setSamples(4)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setFormat(surface_format)
        self.ctx = ctx
        self._app = ctx.app
        self._player: AudioPlayer = _cast(AudioPlayer, ctx.player)
        self._mgr: LRCLyricParser = _cast(LRCLyricParser, ctx.mgr)
        self._transmgr: LRCLyricParser = _cast(LRCLyricParser, ctx.transmgr)
        self._ymgr: YRCLyricParser = _cast(YRCLyricParser, ctx.ymgr)
        self._dp: PlayingPage = ctx.playing_page  # type: ignore
        self._mwindow: MainWindow = ctx.main_window  # type: ignore
        self._ws_handler: QObjectHandler = _cast(QObjectHandler, ctx.ws_handler)
        self._stp: SettingPage = ctx.setting_page  # type: ignore

        self.seeking = False
        self._seek_position = 0.0

        self.ft = QFont(ctx.harmony_font_family, 9)
        self.font_height = QFontMetricsF(self.ft).height()
        self.metri = QFontMetricsF(self.ft)

        self.norm_timer: EaseOutTimer = EaseOutTimer(0.5, 2)
        self.norm_timer.current_value = 100000
        self.norm_timer.target_value = 100000
        self.norm_buffer: deque[float] = deque()

        self.draw_ratio_timer = EaseOutTimer(0.25, 4)
        self.prepared_ratio_timer = EaseOutTimer(0.35, 4)
        self.overlay_alpha_timer = EaseOutTimer(0.4, 2)

        self.last_cover = time.time()
        self.last_play_time: int = time.perf_counter_ns()
        self.refresh_rate = max(60, self._app.primaryScreen().refreshRate() / 2)
        self.delta = 1 / self.refresh_rate
        self.setFFTBufferSeconds(self.ctx.config.fft_buffer_seconds)

        self.progress_bar_height = 8
        self.progress_expand = EaseInOutTimer(0.3, 3)
        self.progress_left_timer = EaseInOutTimer(0.225, 3)
        self.progress_left_timer.target_value = 52
        self.progress_left_timer.current_value = 52

        global_layout = QHBoxLayout()
        global_layout.setContentsMargins(0, 0, 0, 0)

        self.cur_freqs: np.ndarray | None = None
        self.cur_magnitudes: np.ndarray | None = None
        self.final_magnitudes: np.ndarray = np.zeros(2049, dtype=np.float32)
        self.smoothed_magnitudes: np.ndarray = np.zeros(2049, dtype=np.float32)
        self.draw_magnitudes: np.ndarray = np.zeros(2049, dtype=np.float64)
        self.fft_display_magnitudes: np.ndarray = np.zeros(768, dtype=np.float32)
        self._fft_path = QPainterPath()
        self._fft_gradient: QLinearGradient | None = None
        self._fft_gradient_key: tuple[object, ...] = ()
        self._draw_progress_left = 52
        self.last_lyric: LyricInfo | YRCLyricInfo | None = None
        self._last_ws_lyric_send = 0.0
        self._last_ws_fft_send = 0.0
        self._draw_current_x = 0
        self._prepared_lead_width = 0
        self._prepared_draw_end_x = 0
        self._overlay_alpha = 0
        self._draw_fft = False
        self._fft_kernel_size = 0
        self._fft_kernel = np.empty(0)
        self._fft_weights = np.empty(0)
        self._fft_centers_key: tuple[object, ...] = ()
        self._fft_centers = np.empty(0)
        self._fft_active = False
        self._fft_path_state: tuple[object, ...] = ()
        self._layout_dirty = True
        self._layout_width = -1
        self._layout_text_width = 0
        self._last_paint_state: tuple[object, ...] = ()
        self._fft_display_sequence = 0
        self._fft_display_applied = -1
        self._fft_display_queue: Queue[dict[str, object] | None] = Queue(maxsize=1)
        self._fft_display_thread = threading.Thread(
            target=self._fftDisplayWorker,
            daemon=True,
            name='southside-fft-display',
        )
        self._fft_display_thread.start()
        self._fftDisplayReady.connect(self._applyFFTDisplay)

        self.cover_label = SImageLabel()
        self.cover_label.setFixedWidth(52)
        self._cover_image: QImage | None = None
        self.song_title_label = QLabel()
        self.lyrics_viewer = PlayingControllerLyricsViewer(ctx)
        self.is_expended = True

        self.middle_widget = QWidget()
        self.middle_layout = QVBoxLayout()
        self.middle_container = QWidget()
        self.middle_layoutin = QVBoxLayout()
        self.middle_layoutin.setContentsMargins(0, 0, 0, 0)
        self.middle_layoutin.addWidget(self.song_title_label)
        self.middle_layoutin.addWidget(self.lyrics_viewer)
        self.middle_container.setLayout(self.middle_layoutin)
        self.middle_container.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.middle_layout.addWidget(self.middle_container)
        self.middle_widget.setLayout(self.middle_layout)

        self.last_btn = TransparentToolButton()
        bindIcon(self.last_btn, 'last')

        self.next_btn = TransparentToolButton()
        bindIcon(self.next_btn, 'next')

        self.play_pausebtn = TransparentToolButton()
        bindIcon(self.play_pausebtn, 'playa')

        self.playlist_btn = TransparentToolButton()
        bindIcon(self.playlist_btn, 'playlist')

        self.last_btn.setIconSize(QSize(30, 30))
        self.play_pausebtn.setIconSize(QSize(30, 30))
        self.next_btn.setIconSize(QSize(30, 30))
        self.playlist_btn.setIconSize(QSize(30, 30))
        self.play_pausebtn.clicked.connect(self.toggle)
        self.playlist_btn.clicked.connect(self.onTogglePlaylist)

        self.next_btn.clicked.connect(lambda: event_bus.emit(Events.PLAY_NEXT))
        self.last_btn.clicked.connect(lambda: event_bus.emit(Events.PLAY_LAST))

        global_layout.addWidget(self.cover_label)
        global_layout.addWidget(self.middle_widget)
        global_layout.addSpacerItem(
            QSpacerItem(
                0, 0, QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Minimum
            )
        )
        global_layout.addWidget(self.last_btn)
        global_layout.addWidget(self.play_pausebtn)
        global_layout.addWidget(self.next_btn)
        global_layout.addSpacerItem(
            QSpacerItem(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        )
        global_layout.addWidget(self.playlist_btn)

        self.bg_color = QColor(0, 0, 0)

        self.setLayout(global_layout)
        for widget in (
            self.cover_label,
            self.middle_container,
            self.middle_widget,
            self.song_title_label,
            self.lyrics_viewer,
            self.last_btn,
            self.play_pausebtn,
            self.next_btn,
            self.playlist_btn,
        ):
            widget.installEventFilter(self)

        event_bus.subscribe(Events.REPAINT, self._onRepaintTick)

        self._player.fftDataReady.connect(self.updateFFTData)
        event_bus.subscribe(Events.PLAYBACK_IMAGE_LOADED, self._onPlaybackImageLoaded)

        self.bar_alpha_timer = EaseOutTimer(0.3, 2)
        self.beat_flash_timer = EaseOutTimer(0.6, 2)
        self.beat_flash_timer.target_value = 1
        self.bar_alpha_timer.target_value = 1
        self.tip_handler = TranslationHandler()

        self.draw_x_acc = 0.0
        self.last_x_acc = 0.0
        self.draw_x_acc_timer = EaseOutTimer(0.1, 2)

        self.setMouseTracking(True)

        event_bus.subscribe(Events.PLAY_STATE_CHANGED, self._onPlayStateChanged)
        event_bus.subscribe(Events.SONG_CHANGED, self._updateDatas)
        event_bus.subscribe(Events.POST_THEME_CHANGED, self._updateDatas)
        event_bus.subscribe(Events.BACKGROUND_RATIO_CHANGED, self._updateDatas)
        event_bus.subscribe(Events.BEAT_POINT, self._onBeatPoint)
        self._finishInitSubscriptions()

    def _finishInitSubscriptions(self) -> None:
        event_bus.subscribe(Events.REFRESH_RATE_CHANGED, self._onRefreshRateChanged)
        event_bus.subscribe(
            Events.START_CROSSFADE,
            lambda: setattr(self.bar_alpha_timer, 'target_value', 0.2),
        )
        event_bus.subscribe(
            Events.FINISH_CROSSFADE,
            lambda: setattr(self.bar_alpha_timer, 'target_value', 1),
        )

        if self._mwindow:
            self.bg_color = mixColor(
                QColor(40, 40, 40) if theme.isDark() else QColor(230, 230, 230),
                self._mwindow.song_theme
                if self._mwindow.song_theme
                else QColor(0, 0, 0),
                1 - cfg.background_ratio * 0.5,
            )
        else:
            self.bg_color = (
                QColor(40, 40, 40) if theme.isDark() else QColor(230, 230, 230)
            )

    def emitDebugInfo(self):
        info = []
        info.extend(self.norm_timer.getDebugInfo())
        event_bus.emit(Events.EMIT_DEBUG_INFO, 'PlayingController', info)

    def _onRefreshRateChanged(self) -> None:
        self.refresh_rate = max(60, self.window().screen().refreshRate() / 2)
        self.delta = 1 / self.refresh_rate
        self.setFFTBufferSeconds(self.ctx.config.fft_buffer_seconds)

    def setFFTBufferSeconds(self, seconds: float) -> None:
        maxlen = max(1, int(self.refresh_rate * seconds))
        self.norm_buffer = deque(self.norm_buffer, maxlen=maxlen)

    def onTogglePlaylist(self):
        if self._mwindow and not self._mwindow.pl_animating:
            self._mwindow.togglePlaylistExpand()

    def hideLyrics(self) -> None:
        self.is_expended = False
        self.progress_left_timer.target_value = 0

    def showLyrics(self) -> None:
        self.middle_widget.show()
        self.cover_label.show()
        self.is_expended = True
        self.progress_left_timer.target_value = 52

    def _updateDatas(self, song: SongStorable | None = None):
        self.bg_color = mixColor(
            QColor(40, 40, 40) if theme.isDark() else QColor(230, 230, 230),
            self._mwindow.song_theme
            if self._mwindow and self._mwindow.song_theme
            else QColor(0, 0, 0),
            1 - cfg.background_ratio * 0.5,
        )

        self.norm_timer.current_value = 100000
        self.norm_timer.target_value = 100000

        if song:
            self._cover_image = None
            self.cover_label.clear()
            self.song_title_label.setText(song.name)

        self.update()

    def _onPlaybackImageLoaded(
        self,
        song: SongStorable,
        image_bytes: bytes,
        _avg_color: object = None,
        image: QImage | None = None,
        _image_png: bytes = b'',
    ) -> None:
        current = self.ctx.playing_manager.current_song
        if current is not song:
            return
        if image is None:
            image = QImage.fromData(image_bytes)
        if image.isNull():
            self._cover_image = None
            self.cover_label.clear()
            return
        self._cover_image = image
        self._applyPlaybackImage()

    def _applyPlaybackImage(self) -> None:
        image = self._cover_image
        target = self.cover_label.size()
        if image is None or target.isEmpty():
            return
        self.cover_label.setPixmap(
            QPixmap.fromImage(image).scaled(
                target,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    @override
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self.cover_label and event.type() == QEvent.Type.Resize:
            self._applyPlaybackImage()
        if event.type() in (
            QEvent.Type.LayoutRequest,
            QEvent.Type.FontChange,
            QEvent.Type.StyleChange,
        ):
            self._layout_dirty = True
        return super().eventFilter(obj, event)

    def _onRepaintTick(self, multiple_factor: float = 1) -> None:
        self._updateXAcc()
        self.progress_bar_height = 8 + int(14 * self.progress_expand.current_value)
        progress_left = self._progressLeft()
        factor = progress_left / 52
        if self._layout_dirty or self.width() != self._layout_width:
            self._layout_dirty = False
            self._layout_width = self.width()
            margins = self.middle_layout.contentsMargins()
            available_width = (
                self.width()
                - 52
                - margins.left()
                - margins.right()
                - _cast(QHBoxLayout, self.layout()).spacing() * 5
                - sum(
                    button.sizeHint().width()
                    for button in (
                        self.last_btn,
                        self.play_pausebtn,
                        self.next_btn,
                        self.playlist_btn,
                    )
                )
            )
            self._layout_text_width = min(
                self.middle_layoutin.sizeHint().width(), max(0, available_width)
            )
        if self.cover_label.width() != progress_left:
            self.cover_label.setFixedWidth(progress_left)
        text_width = int(self._layout_text_width * factor)
        if self.middle_container.width() != text_width:
            self.middle_container.setFixedWidth(text_width)
        visible = self.is_expended or self.progress_left_timer.is_animating
        if self.cover_label.isHidden() == visible:
            self.cover_label.setVisible(visible)
        if self.middle_widget.isHidden() == visible:
            self.middle_widget.setVisible(visible)
        if frame_profiler.isRecording():
            frame_profiler.beginSection(
                'views.components.playing_controller.PlayingController._updateFFTAndRepaint'
            )
            try:
                self._updateFFTAndRepaint(multiple_factor)
            finally:
                frame_profiler.endSection()
            frame_profiler.beginSection(
                'views.components.playing_controller.PlayingController._updateLyric'
            )
            try:
                self._updateLyric(multiple_factor)
            finally:
                frame_profiler.endSection()
        else:
            self._updateFFTAndRepaint(multiple_factor)
            self._updateLyric(multiple_factor)
        self.draw_x_acc = self.draw_x_acc_timer.current_value

    def _updateXAcc(self) -> None:
        draw_x = self._draw_current_x
        if not self.ctx.player.isPlaying():
            self.draw_x_acc_timer.target_value = 0
            return
        if self.seeking:
            if self.last_x_acc > draw_x:
                self.draw_x_acc_timer.target_value = 1
            elif self.last_x_acc < draw_x:
                self.draw_x_acc_timer.target_value = -1
        else:
            self.draw_x_acc_timer.target_value = -0.11
        self.last_x_acc = draw_x

    def updateFFTData(self, freqs: np.ndarray, magnitudes: np.ndarray) -> None:
        if len(magnitudes) != len(self.smoothed_magnitudes):
            self.final_magnitudes = np.zeros_like(magnitudes, dtype=np.float32)
            self.smoothed_magnitudes = np.zeros_like(magnitudes, dtype=np.float32)
            self.draw_magnitudes = np.zeros_like(magnitudes, dtype=np.float64)
        self.cur_freqs = freqs
        self.cur_magnitudes = magnitudes

    def _displayFFTMagnitudes(
        self,
        freqs_source: np.ndarray | None,
        draw_magnitudes: np.ndarray,
        centers_key: tuple[object, ...],
        centers: np.ndarray,
    ) -> tuple[np.ndarray, tuple[object, ...], np.ndarray]:
        if freqs_source is None or len(freqs_source) < 2:
            return np.zeros(0, dtype=np.float32), centers_key, centers
        size = min(len(freqs_source), len(draw_magnitudes))
        if size < 2:
            return np.zeros(0, dtype=np.float32), centers_key, centers

        freqs = freqs_source[:size]
        magnitudes = draw_magnitudes[:size]
        min_frequency = max(float(cfg.fft_min_frequency_hz), float(freqs[1]))
        max_frequency = min(float(cfg.fft_max_frequency_hz), float(freqs[-1]))
        if max_frequency <= min_frequency:
            return np.zeros(0, dtype=np.float32), centers_key, centers

        key = (size, float(freqs[1]), float(freqs[-1]), min_frequency, max_frequency)
        if key != centers_key:
            centers_key = key
            mel_min = np.log1p(min_frequency / 700)
            mel_max = np.log1p(max_frequency / 700)
            centers = 700 * np.expm1(np.linspace(mel_min, mel_max, 768))
        display = np.interp(centers, freqs, magnitudes).astype(
            np.float32,
            copy=False,
        )
        peak = float(np.max(display))
        if peak > 0:
            np.divide(display, peak, out=display)
            np.power(display, 1.6, out=display)
            np.multiply(display, peak, out=display)
        return display.astype(np.float32, copy=False), centers_key, centers

    def _requestFFTDisplay(self, multiple_factor: float) -> None:
        if self.cur_freqs is None or self.cur_magnitudes is None:
            return
        from views.components.song_card import DummyCard

        dummy_factor = 1.0
        if isinstance(self._dp.cur, DummyCard):
            gain = max(float(self._dp.cur.storable.loudness_gain), 1e-6)
            dummy_factor = (2 / gain) * 0.75
        self._fft_display_sequence += 1
        snapshot: dict[str, object] = {
            'sequence': self._fft_display_sequence,
            'freqs': np.array(self.cur_freqs, copy=True),
            'magnitudes': np.array(self.cur_magnitudes, copy=True),
            'smoothed': self.smoothed_magnitudes.copy(),
            'draw': self.draw_magnitudes.copy(),
            'centers_key': self._fft_centers_key,
            'centers': self._fft_centers.copy(),
            'weights': self._fft_weights.copy(),
            'norm_buffer': list(self.norm_buffer),
            'norm_maxlen': self.norm_buffer.maxlen,
            'norm_current': self.norm_timer.current_value,
            'playing': self.ctx.player.isPlaying(),
            'multiple_factor': multiple_factor,
            'height': self.height(),
            'dummy_factor': dummy_factor,
        }
        while True:
            try:
                self._fft_display_queue.put_nowait(snapshot)
                return
            except Full:
                try:
                    self._fft_display_queue.get_nowait()
                except Empty:
                    return

    def _fftDisplayWorker(self) -> None:
        while True:
            snapshot = self._fft_display_queue.get()
            if snapshot is None:
                return
            try:
                result = self._computeFFTDisplay(snapshot)
            except Exception as error:
                self._logger.exception(error)
                continue
            try:
                self._fftDisplayReady.emit(int(snapshot['sequence']), result)
            except RuntimeError:
                return

    def _computeFFTDisplay(self, snapshot: dict[str, object]) -> dict[str, object]:
        freqs = snapshot['freqs']
        magnitudes = snapshot['magnitudes']
        smoothed = snapshot['smoothed']
        draw = snapshot['draw']
        if not isinstance(freqs, np.ndarray) or not isinstance(magnitudes, np.ndarray):
            return {}
        if not isinstance(smoothed, np.ndarray) or not isinstance(draw, np.ndarray):
            return {}
        if len(magnitudes) != len(smoothed):
            smoothed = np.zeros_like(magnitudes, dtype=np.float32)
            draw = np.zeros_like(magnitudes, dtype=np.float64)
        playing = bool(snapshot.get('playing', False))
        active = (
            playing or bool(np.any(smoothed > 0.0001)) or bool(np.any(draw > 0.001))
        )
        norm_buffer = deque(
            snapshot.get('norm_buffer', []),  # type: ignore[arg-type]
            maxlen=snapshot.get('norm_maxlen'),  # type: ignore[arg-type]
        )
        norm_target = float(snapshot.get('norm_current', 1.0) or 1.0)
        centers_key = snapshot.get('centers_key', ())
        centers = snapshot.get('centers', np.empty(0, dtype=np.float64))
        weights = snapshot.get('weights')
        final = np.zeros(0, dtype=np.float32)
        if not isinstance(centers_key, tuple) or not isinstance(centers, np.ndarray):
            centers_key = ()
            centers = np.empty(0, dtype=np.float64)
        if not active:
            smoothed.fill(0)
            draw.fill(0)
            display = np.zeros(0, dtype=np.float32)
        else:
            multiple_factor = float(snapshot.get('multiple_factor', 1.0))
            smoothed += (magnitudes - smoothed) * (
                1 - pow(1 - cfg.fft_factor, multiple_factor)
            )
            window_size = int(cfg.fft_filtering_windowsize)
            kernel = np.ones(window_size) / window_size
            final = np.convolve(smoothed, kernel, mode='same')
            if not isinstance(weights, np.ndarray) or len(weights) != len(final):
                weights = np.arange(len(final), dtype=final.dtype)
                weights -= int(len(final) * 0.015)
                np.abs(weights, out=weights)
                weights += 1.0
                weights *= 1.05
            final *= weights
            final *= float(snapshot.get('dummy_factor', 1.0))
            if playing:
                norm_buffer.append(max(float(np.max(final)), 1))
                norm_target = max(norm_buffer)
                if len(norm_buffer) >= min(5, int(norm_buffer.maxlen or 1)):
                    final /= max(
                        float(snapshot.get('norm_current', 1.0)),
                        1e-6,
                    )
                    final *= max(1, int(snapshot.get('height', 1)) - 10)
            np.maximum(final, draw, out=draw)
            draw *= pow(0.93, multiple_factor)
            np.maximum(draw, 0, out=draw)
            display, centers_key, centers = self._displayFFTMagnitudes(
                freqs,
                draw,
                centers_key,
                centers,
            )
            weights = weights.astype(np.float32, copy=False)
        return {
            'smoothed': smoothed.astype(np.float32, copy=False),
            'final': final.astype(np.float32, copy=False),
            'draw': draw.astype(np.float64, copy=False),
            'display': display.astype(np.float32, copy=False),
            'weights': weights,
            'centers': centers.astype(np.float64, copy=False),
            'centers_key': centers_key,
            'norm_buffer': list(norm_buffer),
            'norm_maxlen': norm_buffer.maxlen,
            'norm_target': norm_target,
            'active': active,
        }

    def _applyFFTDisplay(self, sequence: int, result: object) -> None:
        if sequence < self._fft_display_applied or not isinstance(result, dict):
            return
        self._fft_display_applied = sequence
        smoothed = result.get('smoothed')
        final = result.get('final')
        draw = result.get('draw')
        display = result.get('display')
        centers = result.get('centers')
        weights = result.get('weights')
        if isinstance(smoothed, np.ndarray):
            self.smoothed_magnitudes = smoothed
        if isinstance(final, np.ndarray):
            self.final_magnitudes = final
        if isinstance(draw, np.ndarray):
            self.draw_magnitudes = draw
        if isinstance(display, np.ndarray):
            self.fft_display_magnitudes = display
        if isinstance(centers, np.ndarray):
            self._fft_centers = centers
        if isinstance(weights, np.ndarray):
            self._fft_weights = weights
        centers_key = result.get('centers_key')
        if isinstance(centers_key, tuple):
            self._fft_centers_key = centers_key
        norm_buffer = result.get('norm_buffer')
        if isinstance(norm_buffer, list):
            self.norm_buffer = deque(
                (float(value) for value in norm_buffer),
                maxlen=result.get('norm_maxlen'),  # type: ignore[arg-type]
            )
        norm_target = result.get('norm_target')
        if isinstance(norm_target, (int, float)):
            self.norm_timer.target_value = float(norm_target)
        self._fft_active = bool(result.get('active', False))
        self.update()

    def _updateFFTAndRepaint(self, multiple_factor: float = 1.0) -> None:
        self._draw_fft = (
            self._stp.enableFFT_box.isChecked()
            and self.cur_freqs is not None
            and self.cur_magnitudes is not None
        )
        playing = self._player.isPlaying()
        needs_fft = self._draw_fft and (self.isVisible() or self._ws_handler.is_open)
        if needs_fft:
            if (
                not playing
                and self.cur_magnitudes is not None
                and np.any(self.cur_magnitudes)
            ):
                self.cur_magnitudes = np.zeros_like(
                    self.cur_magnitudes, dtype=np.float32
                )
            self._requestFFTDisplay(multiple_factor)
        elif not self._draw_fft:
            self._fft_active = False
            self.fft_display_magnitudes.fill(0)

        if needs_fft and self._ws_handler.is_open:
            now = time.perf_counter()
            if now - self._last_ws_fft_send >= self.ctx.config.ws_fft_interval:
                self._last_ws_fft_send = now
                magnitudes = np.ascontiguousarray(
                    self.fft_display_magnitudes,
                    dtype=np.float32,
                )
                multiple = float(cfg.sfft_multiple)
                self._ws_handler.sendJsonFactory(
                    lambda magnitudes=magnitudes, multiple=multiple: {
                        'option': 'update_fft',
                        'magnitudes': jsonFloatArray(
                            magnitudes.tobytes(),
                            str(magnitudes.dtype),
                            int(magnitudes.size),
                            multiple,
                        ),
                    },
                    coalesce_key='update_fft',
                )

        progress_left = self._progressLeft()
        self._draw_progress_left = progress_left
        path_state = (progress_left, self.width(), self._draw_fft, self._fft_active)
        rebuild_path = self._fft_active or path_state != self._fft_path_state
        if self.isVisible() and rebuild_path:
            self._fft_path = QPainterPath(QPointF(progress_left, 0))
        if self._draw_fft and self.isVisible() and rebuild_path:
            total = len(self.fft_display_magnitudes)
            self._fft_path.reserve(total + 2)
            fft_width = self.width() - progress_left
            fft_multiple = float(cfg.cfft_multiple)
            for i, magnitude in enumerate(self.fft_display_magnitudes):
                x = progress_left + (i + 1) / total * fft_width
                self._fft_path.lineTo(x, float(magnitude) * fft_multiple + 3.5)
            self._fft_path.lineTo(QPointF(self.width(), 0))
        if self.isVisible():
            self._fft_path_state = path_state
        progress_width = self.width() - progress_left
        self._draw_current_x = progress_left
        self._prepared_draw_end_x = progress_left
        self._overlay_alpha = 0
        if self._dp.total_length > 0:
            loaded_time = self.ctx.playing_manager.getDisplayLoadedTime()
            current_time = max(
                0.0,
                min(
                    self._seek_position
                    if self.seeking
                    else self.ctx.playing_manager.getDisplayPosition(),
                    self._dp.total_length,
                ),
            )
            self.draw_ratio_timer.target_value = current_time / self._dp.total_length
            draw_ratio = max(0.0, min(self.draw_ratio_timer.current_value, 1.0))
            self._draw_current_x = (
                progress_left
                + int(progress_width * draw_ratio)
                - int((self.progress_bar_height - 8) / 2)
            )
            self.prepared_ratio_timer.target_value = (
                max(0.0, min(loaded_time, self._dp.total_length))
                / self._dp.total_length
            )
            self._prepared_draw_end_x = progress_left + int(
                progress_width * self.prepared_ratio_timer.current_value
            )

            if self.prepared_ratio_timer.current_value >= 0.99:
                self.overlay_alpha_timer.target_value = 0
            else:
                self.overlay_alpha_timer.target_value = 60
            self._overlay_alpha = int(self.overlay_alpha_timer.current_value)
            length = self.ctx.playing_manager.getDisplayLength()
            if length > 0:
                self._prepared_lead_width = int(
                    progress_width
                    * self.ctx.playing_manager.getDisplayPreparedLead()
                    / length
                )
            self._sendDrawPosition(draw_ratio)

        state = (
            self._draw_current_x,
            self._prepared_draw_end_x,
            self._overlay_alpha,
            self._prepared_lead_width,
            progress_left,
            self._draw_fft,
            self._fft_active,
            round(self.bar_alpha_timer.current_value, 3),
            round(self.beat_flash_timer.current_value, 3),
            self.bg_color.rgba(),
            self.size(),
            self.ctx.playing_manager.crossfading,
        )
        if self.isVisible() and (
            playing or self._fft_active or state != self._last_paint_state
        ):
            self.update()
        self._last_paint_state = state

    def _sendDrawPosition(self, draw_ratio: float) -> None:
        if not self._ws_handler.is_open:
            return

        duration = float(self._dp.total_length)
        position = draw_ratio * duration
        self.sendMainMenuPlayback(draw_ratio)
        self._ws_handler.sendJsonFactory(
            lambda position=position, duration=duration, ratio=draw_ratio: {
                'option': 'play_position',
                'position': position,
                'duration': duration,
                'ratio': ratio,
            },
            coalesce_key='play_position',
        )

    def _lyricLinePayload(
        self,
        line: LyricInfo | YRCLyricInfo | None,
        offset: int,
        index: int,
        use_yrc: bool,
    ) -> dict[str, object]:
        role_map = {
            -2: 'past2',
            -1: 'past1',
            0: 'current',
            1: 'next1',
            2: 'next2',
        }
        if line is None:
            return {
                'offset': offset,
                'role': role_map[offset],
                'index': index,
                'time': 0.0,
                'text': '',
                'translation': '',
                'is_metadata': False,
            }

        return {
            'offset': offset,
            'role': role_map[offset],
            'index': index,
            'time': line.time,
            'text': line.content.strip(),
            'translation': self._translationTextForLine(line, use_yrc),
            'is_metadata': line.isMetadata,
        }

    def _translationTextForLine(
        self, line: LyricInfo | YRCLyricInfo, use_yrc: bool
    ) -> str:
        try:
            return self._dp.viewer._translationTextForLine(line, use_yrc)
        except Exception:
            return ''

    def _lyricWindowPayload(
        self, position: float
    ) -> tuple[list[dict[str, object]], LyricInfo | YRCLyricInfo | None, int, bool]:
        use_yrc = self._ymgr.hasYrcTiming()
        lines: list[LyricInfo | YRCLyricInfo]
        if use_yrc:
            lines = self._ymgr.parsed  # type: ignore
            current_index = self._ymgr.getCurrentIndex(position)
        else:
            lines = self._mgr.parsed  # type: ignore
            current_index = self._mgr.getCurrentIndex(position)

        payload_lines: list[dict[str, object]] = []
        current_line: LyricInfo | YRCLyricInfo | None = None
        for offset in (-2, -1, 0, 1, 2):
            index = current_index + offset
            line = lines[index] if 0 <= index < len(lines) else None
            if offset == 0:
                current_line = line
            payload_lines.append(self._lyricLinePayload(line, offset, index, use_yrc))

        return payload_lines, current_line, current_index, use_yrc

    def _updateLyric(self, _multiple_factor: float = 1.0) -> None:
        position = self.ctx.playing_manager.getDisplayPosition()
        parser = self._ymgr if self._ymgr.hasYrcTiming() else self._mgr
        current_index = parser.getCurrentIndex(position)
        current_line = (
            parser.parsed[current_index]
            if 0 <= current_index < len(parser.parsed)
            else None
        )
        line_changed = current_line != self.last_lyric
        now = time.perf_counter()
        send_lyrics = (
            self._ws_handler.is_open
            and now - self._last_ws_lyric_send >= self.ctx.config.ws_lyrics_interval
        )
        if not line_changed and not send_lyrics:
            return
        lines, current_line, current_index, use_yrc = self._lyricWindowPayload(position)
        if send_lyrics:
            self._last_ws_lyric_send = now
            layout = self._dp.viewer.lyricLayoutPayload()
            translation_enabled = bool(cfg.show_translation)
            if self._ws_handler.protocol_version >= 2:
                self._ws_handler.sendJson(
                    {'option': 'lyric_layout', 'layout': layout},
                    coalesce_key='lyric_layout',
                )
                ratio, _width = (
                    self._dp.viewer._yrcClipPayload(current_line, position)
                    if current_line is not None and use_yrc
                    else (0.0, 0.0)
                )
                song = self._dp.cur.storable if self._dp.cur else None
                self._ws_handler.sendJson(
                    {
                        'option': 'main_menu_lyric',
                        'song_id': str(song.id) if song else '',
                        'index': current_index,
                        'text': current_line.content.strip() if current_line else '',
                        'translation': (
                            self._translationTextForLine(current_line, use_yrc)
                            if current_line is not None and translation_enabled
                            else ''
                        ),
                        'has_yrc': bool(
                            use_yrc
                            and current_line is not None
                            and not current_line.isMetadata
                        ),
                        'yrc_clip_ratio': ratio,
                    },
                    coalesce_key='main_menu_lyric',
                )
            else:
                legacy_layout = dict(layout, schema='southside_lyric_layout_v1')
                render_lines = _cast(list[dict[str, object]], layout['lines'])
                self._ws_handler.sendJson(
                    {
                        'option': 'update_lyric',
                        'position': position,
                        'current_index': current_index,
                        'use_yrc': use_yrc,
                        'yrc_clip_ratio': next(
                            (
                                line['yrc_clip_ratio']
                                for line in render_lines
                                if line['is_current']
                            ),
                            0.0,
                        ),
                        'translation_enabled': translation_enabled,
                        'lines': lines,
                        'layout': legacy_layout,
                        'render_lines': [
                            dict(
                                line,
                                alpha=_cast(dict[str, int], line['primary_color'])['a'],
                                translation_alpha=_cast(
                                    dict[str, int], line['translation_color']
                                )['a'],
                            )
                            for line in render_lines
                        ],
                    },
                    coalesce_key='update_lyric',
                )
        if line_changed:
            self.last_lyric = current_line
            current = lines[2]
            next_ = lines[3]
            third = lines[4]
            last = lines[1]
            event_bus.emit(
                Events.LYRIC_LINE_CHANGED,
                {
                    'content': current['text'],
                    'next': next_['text'],
                    'third': third['text'],
                    'last': last['text'],
                },
            )

    def sendMainMenuPlayback(self, ratio: float | None = None) -> None:
        if not self._ws_handler.is_open or self._ws_handler.protocol_version < 2:
            return
        position = self.ctx.playing_manager.getDisplayPosition()
        duration = self.ctx.playing_manager.getDisplayLength()
        song = self._dp.cur.storable if self._dp.cur else None
        self._ws_handler.sendJson(
            {
                'option': 'main_menu_playback',
                'song_id': str(song.id) if song else '',
                'is_playing': self._player.isPlaying(),
                'position': position,
                'duration': duration,
                'ratio': ratio
                if ratio is not None
                else (max(0.0, min(1.0, position / duration)) if duration > 0 else 0.0),
            },
            coalesce_key='main_menu_playback',
        )

    def _onPlayStateChanged(self, is_playing: bool) -> None:
        self.sendMainMenuPlayback()
        if is_playing:
            bindIcon(self.play_pausebtn, 'pause')
        else:
            bindIcon(self.play_pausebtn, 'playa')

    def _progressLeft(self) -> int:
        return int(self.progress_left_timer.current_value)

    def _crossfadeTipText(self) -> str:
        if cfg.show_advanced_settings:
            return tr('playing_controller.crossfading_tip')
        return tr('playing_controller.crossfading_tip_easy')

    def _eventPlayingTime(self, event: QMouseEvent) -> float:
        progress_left = self._progressLeft()
        progress_width = max(1, self.width() - progress_left)
        progress = (event.position().x() - progress_left) / progress_width
        progress = max(0.0, min(1.0, progress))
        loaded_time = self.ctx.playing_manager.getDisplayLoadedTime()
        if loaded_time < self._dp.total_length:
            loaded_time = max(0.0, loaded_time - 0.1)
        return min(progress * self._dp.total_length, loaded_time)

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.progress_expand.target_value = (
            1 if event.position().y() < self.progress_bar_height else 0
        )
        if (
            event.position().y() < self.progress_bar_height
            and event.position().x() > self._progressLeft()
            and not self.ctx.playing_manager.crossfading
        ):
            self._seek_position = self._eventPlayingTime(event)
            self.seeking = True
            event.accept()
            return
        elif event.position().y() > self.progress_bar_height:
            if self._mwindow and not self._mwindow.dp_animating:
                self._mwindow.togglePlayingPageExpand()
        return super().mousePressEvent(event)

    @override
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.progress_expand.target_value = (
            1 if event.position().y() < self.progress_bar_height else 0
        )
        if self.seeking:
            self.seeking = False
            self._player.setPosition(self._eventPlayingTime(event))
            event.accept()
            return
        return super().mouseReleaseEvent(event)

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self.progress_expand.target_value = (
            1 if event.position().y() < self.progress_bar_height else 0
        )
        if self.seeking:
            self._seek_position = self._eventPlayingTime(event)
            event.accept()
            return
        return super().mouseMoveEvent(event)

    def leaveEvent(self, event: PySide6.QtCore.QEvent, /) -> None:
        self.progress_expand.target_value = 0
        return super().leaveEvent(event)

    def toggle(self):
        if self._dp.cur is None:
            event_bus.emit(Events.PLAY_START_PLAYLIST)
            return
        if self._player.isPlaying():
            self._player.pause()
            event_bus.emit(Events.PLAY_STATE_CHANGED, False)
        else:
            self._player.resume()
            event_bus.emit(Events.PLAY_STATE_CHANGED, True)

    @override
    def paintGL(self) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        painter.setPen(Qt.PenStyle.NoPen)
        self.bg_color.setAlpha(255)
        painter.setBrush(self.bg_color)
        painter.drawRoundedRect(self.rect(), 10, 10)

        isDark = theme.isDark()

        if self._draw_fft and self.cur_magnitudes is not None:
            painter.setPen(QPen(QColor(120, 120, 120), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(self._fft_path)
            gradient_key = (self.height(), isDark)
            if gradient_key != self._fft_gradient_key:
                self._fft_gradient_key = gradient_key
                gradient = QLinearGradient(0, self.height(), 0, 0)
                gradient.setColorAt(
                    1,
                    QColor(
                        QColor(255, 255, 255, 150) if isDark else QColor(0, 0, 0, 150)
                    ),
                )
                gradient.setColorAt(0.5, QColor(0, 0, 0, 0))
                self._fft_gradient = gradient
            if self._fft_gradient is not None:
                painter.fillPath(self._fft_path, self._fft_gradient)

        bar_alpha = int(self.bar_alpha_timer.current_value * 255)
        painter.setPen(QPen(QColor(120, 120, 120, bar_alpha), self.progress_bar_height))
        progress_left = self._draw_progress_left
        painter.drawLine(progress_left, 0, self.width(), 0)
        if self.ctx.playing_manager.crossfading or bar_alpha < 255:
            painter.setPen(
                QPen(
                    QColor(255, 255, 255, 255 - bar_alpha)
                    if isDark
                    else QColor(0, 0, 0, 255 - bar_alpha),
                    self.progress_bar_height,
                )
            )
            metrics = QFontMetricsF(painter.font())
            tip_text = self._crossfadeTipText()
            painter.drawText(
                int((self.width() - metrics.horizontalAdvance(tip_text)) * 0.5),
                int(10 + metrics.ascent()),
                tip_text,
            )

        if self._dp.total_length > 0:
            painter.setPen(
                QPen(
                    QColor(255, 255, 255, self._overlay_alpha)
                    if isDark
                    else QColor(0, 0, 0, self._overlay_alpha),
                    self.progress_bar_height,
                )
            )
            painter.drawLine(
                0,
                0,
                self._prepared_draw_end_x,
                0,
            )
            painter.setPen(
                QPen(
                    QColor(255, 255, 255, 80) if isDark else QColor(0, 0, 0, 80),
                    self.progress_bar_height,
                )
            )
            offset = max(int((self.progress_bar_height - 8) / 2) - 8, 0)
            painter.drawLine(
                0,
                0,
                self._draw_current_x + self._prepared_lead_width - offset,
                0,
            )

            painter.setPen(
                QPen(
                    QColor(255, 255, 255, bar_alpha)
                    if isDark
                    else QColor(0, 0, 0, bar_alpha),
                    self.progress_bar_height,
                )
            )
            painter.drawLine(
                progress_left,
                0,
                self._draw_current_x - offset,
                0,
            )

        flash = self.beat_flash_timer.current_value
        theme_color = self.ctx.main_window.song_theme
        if flash > 0 and theme_color:
            expand_offset = int((self.progress_bar_height - 8) / 2)
            width = self.width() * 0.1
            gradient = QLinearGradient(
                self._draw_current_x - width + expand_offset,
                0,
                self._draw_current_x + 5 + expand_offset,
                0,
            )
            gradient.setColorAt(0, QColor(255, 255, 255, 0))
            mixed = mixColor(
                QColor(255, 255, 255), theme_color, 1 - (flash * 0.5 + 0.1)
            )
            gradient.setColorAt(1, mixed)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(gradient)
            painter.drawRect(
                QRectF(
                    self._draw_current_x - width + expand_offset,
                    -self.progress_bar_height / 2,
                    width + 5 + expand_offset,
                    self.progress_bar_height,
                )
            )
            offset = max(
                -self.width() * 0.05, min(self.width() * 0.05, self.draw_x_acc * 100)
            )
            gradient = QLinearGradient(
                self._draw_current_x + 5 + expand_offset,
                0,
                self._draw_current_x + offset + 5 + expand_offset,
                0,
            )
            gradient.setColorAt(0, mixed)
            gradient.setColorAt(1, QColor(mixed.red(), mixed.green(), mixed.blue(), 0))
            painter.setBrush(gradient)
            rect_left = min(self._draw_current_x, self._draw_current_x + offset) + 5
            rect_width = abs(offset)
            painter.drawRect(
                QRectF(rect_left + expand_offset, 0, rect_width, self.height())
            )

        if self.progress_expand.current_value > 0:
            i = float2time(
                self._seek_position if self.seeking else self.ctx.player.getPosition()
            )
            s = f'{f"{i.minutes}".zfill(2)}:{f"{i.seconds}".zfill(2)}'
            width = self.metri.horizontalAdvance(s)
            bar_height = int(self.progress_bar_height / 2)
            right = self.last_btn.x() - 5
            text_x = max(
                min(self._draw_current_x - 16, right - width),
                progress_left,
            )
            painter.save()
            painter.setFont(self.ft)
            t_alpha = int(255 * self.progress_expand.current_value)
            painter.setPen(
                QColor(0, 0, 0, t_alpha) if isDark else QColor(255, 255, 255, t_alpha)
            )
            painter.setClipRect(QRectF(text_x, 0, right - text_x, bar_height))
            painter.drawText(
                QPointF(
                    text_x,
                    (bar_height - self.font_height) * 0.5 + self.metri.ascent(),
                ),
                s,
            )
            painter.restore()

        painter.end()

    def _onBeatPoint(self) -> None:
        if not cfg.beat_detection_visual_flash:
            return
        self.beat_flash_timer.current_value = 0
