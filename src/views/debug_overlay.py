import math
import os
import time
from bisect import bisect_left, bisect_right
from collections import deque
from typing import override

import numpy as np
import psutil
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QHideEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QShowEvent,
    Qt,
    QWheelEvent,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QWidget

from core import theme
from core.app_context import AppContext
from core.beat_this import visualIntensityAt
from core.config import cfg
from core.downloader import asyncTask
from core.lyric_video_export import (
    lyricVideoExportDebugInfo,
    lyricVideoExportDebugProcessPids,
)
from core.smooth import EaseOutTimer
from services.events import Events, event_bus


class DebugOverlay(QOpenGLWidget):
    _exclude_from_profile = True

    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(parent)
        surface_format = self.format()
        surface_format.setSwapInterval(0)
        surface_format.setAlphaBufferSize(8)
        surface_format.setSamples(4)
        self.setFormat(surface_format)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysStackOnTop)
        self.ctx = ctx
        self._updateFonts()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        self.dragging = False
        self.drag_pos: QPoint = QPoint(0, 0)
        self.resizing = False
        self.resize_edges: tuple[bool, bool] = (False, False)
        self.resize_origin = QPoint(0, 0)
        self.geometry_origin = self.geometry()
        self.resize_margin = 10
        self.setMinimumSize(420, 360)

        self.mem_datas: dict[str, deque[int]] = {}
        self.noise_datas: deque[tuple[float, float]] = deque(maxlen=200)
        self._noise_entropy = 0.0
        self._noise_value = 0.0
        player = getattr(ctx, 'player', None)
        if player is not None:
            player.fftDataReady.connect(self._onFFTData)
        self._ticks_active = False
        self.total_mem = psutil.virtual_memory().total
        self.mmax_value: EaseOutTimer = EaseOutTimer(1, 2)

        self.cpu_datas: dict[str, deque[float]] = {}
        self.cpu_cores = os.cpu_count() or 1
        self.last_cpu_time: dict[int, float] = {}
        self.last_wall: dict[int, float] = {}
        self.cmax_value: EaseOutTimer = EaseOutTimer(1, 2)
        self.tracked_pids: dict[str, set[int]] = {}

        self.process_cache: dict[int, psutil.Process] = {}
        self._sampling = False
        self._sampling_pending = False

        self.offset_timer = EaseOutTimer(0.3, 2)
        self._last_refresh = 0.0

        self.last_update_cpu = -1.0
        self.hide()

    def _updateFonts(self) -> None:
        self.title_ft = theme.uiFont(15, QFont.Weight.Bold)
        self.content_ft = theme.uiFont(10)
        self.content_metri = QFontMetricsF(self.content_ft)
        self.title_height = int(QFontMetricsF(self.title_ft).height())
        self.content_height = int(self.content_metri.height())

    @override
    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._updateFonts()

    def showEvent(self, event: QShowEvent) -> None:
        self._startTicks()
        return super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._stopTicks()
        self.ctx.debugging = False
        return super().hideEvent(event)

    def _startTicks(self) -> None:
        if self._ticks_active:
            return
        self._ticks_active = True
        event_bus.subscribe(Events.REPAINT_ALWAYS, self.refresh)
        event_bus.subscribe(Events.TICK_50MS, self.updateDatas)
        event_bus.subscribe(Events.SECOND_TICK, self.tryRaise)

    def _stopTicks(self) -> None:
        if not self._ticks_active:
            return
        self._ticks_active = False
        event_bus.unsubscribe(Events.REPAINT_ALWAYS, self.refresh)
        event_bus.unsubscribe(Events.TICK_50MS, self.updateDatas)
        event_bus.unsubscribe(Events.SECOND_TICK, self.tryRaise)

    def tryRaise(self):
        if self.isHidden():
            return
        self.raise_()

    def updateDatas(self) -> None:
        if not self.ctx.debugging:
            return
        self._sampleNoise()
        if self._sampling:
            self._sampling_pending = True
            return
        self._sampling = True

        def _sample() -> None:
            pids = self._activeProcessPids()
            self._clearStaleProcessData(pids)
            self.updateMemories(pids)
            if time.perf_counter() - self.last_update_cpu >= 0.2:
                self.updateCpus(pids)
                self.last_update_cpu = time.perf_counter()

        def _finish() -> None:
            self._sampling = False
            if self._sampling_pending:
                self._sampling_pending = False
                self.updateDatas()

        asyncTask(_sample, (), self, _finish)

    def _onFFTData(self, _freqs: object, magnitudes: np.ndarray) -> None:
        spectrum = np.asarray(magnitudes, dtype=np.float64)
        if spectrum.size < 4:
            return
        energy = np.square(spectrum[1:])
        total = float(energy.sum())
        if total <= 0.0:
            self._noise_entropy = 0.0
            return
        shares = energy / total
        shares = shares[shares > 0.0]
        entropy = float(-(shares * np.log(shares)).sum())
        self._noise_entropy = max(0.0, min(1.0, entropy / math.log(energy.size)))

    def _sampleNoise(self) -> None:
        player = getattr(self.ctx, 'player', None)
        if player is None or not player.isPlaying():
            return
        try:
            position = float(player.getSmoothPosition())
            db = float(player.db)
        except Exception:
            return
        if self.noise_datas and abs(position - self.noise_datas[-1][0]) > 0.5:
            self.noise_datas.clear()
            self._noise_value = 0.0
        loudness = max(0.0, min(1.0, (db + 55.0) / 45.0))
        noisy = min(
            1.0,
            self._noise_entropy * self._noise_entropy * loudness * 2.5,
        )
        self._noise_value += (noisy - self._noise_value) * 0.35
        self.noise_datas.append((position, self._noise_value))

    def _processPids(self) -> dict[str, int]:
        pids = dict(self.ctx.process_pids)
        pids.update(lyricVideoExportDebugProcessPids())
        return pids

    def _activeProcessPids(self) -> dict[str, int]:
        active_pids: dict[str, int] = {}
        for name, pid in self._processPids().items():
            try:
                if not self.process_cache.get(pid):
                    self.process_cache[pid] = psutil.Process(pid)
                if not self.process_cache[pid].is_running():
                    continue
            except psutil.Error:
                continue
            active_pids[name] = pid
        return active_pids

    def _clearStaleProcessData(self, pids: dict[str, int]) -> None:
        stale_names = (
            set(self.mem_datas) | set(self.cpu_datas) | set(self.tracked_pids)
        ) - set(pids)
        for name in stale_names:
            self.mem_datas.pop(name, None)
            self.cpu_datas.pop(name, None)
            for pid in self.tracked_pids.pop(name, set()):
                self.last_cpu_time.pop(pid, None)
                self.process_cache.pop(pid, None)

        active_parent_pids = set(pids.values())
        for pid in list(self.last_wall):
            if pid not in active_parent_pids:
                self.last_wall.pop(pid, None)

    def _shouldTrackChildren(self, name: str) -> bool:
        return name.startswith('lyric-video-')

    def _trackedProcesses(self, name: str, pid: int) -> list[psutil.Process]:
        if not self.process_cache.get(pid):
            self.process_cache[pid] = psutil.Process(pid)
        process = self.process_cache[pid]
        if not self._shouldTrackChildren(name):
            return [process]
        return [process, *process.children(recursive=True)]

    def _updateTrackedPids(self, name: str, processes: list[psutil.Process]) -> None:
        pids = {process.pid for process in processes}
        for pid in self.tracked_pids.get(name, set()) - pids:
            self.last_cpu_time.pop(pid, None)
            self.process_cache.pop(pid, None)
        self.tracked_pids[name] = pids

    def updateMemories(self, pids: dict[str, int]) -> None:
        if not self.ctx.debugging:
            return

        for name, pid in pids.items():
            if not self.mem_datas.get(name):
                self.mem_datas[name] = deque(maxlen=200)
            try:
                processes = self._trackedProcesses(name, pid)
                rss = sum(process.memory_info().rss for process in processes)
                self.mem_datas[name].append(rss)
            except psutil.Error:
                continue

        max_v = 0
        for lst in self.mem_datas.values():
            for v in lst:
                max_v = max(max_v, v)
        self.mmax_value.target_value = max_v

    def updateCpus(self, pids: dict[str, int]) -> None:
        if not self.ctx.debugging:
            return

        for name, pid in pids.items():
            if not self.cpu_datas.get(name):
                self.cpu_datas[name] = deque(maxlen=200)
            try:
                processes = self._trackedProcesses(name, pid)
                self._updateTrackedPids(name, processes)
                cpu_delta = 0.0
                for process in processes:
                    times = process.cpu_times()
                    cpu_time = times.user + times.system
                    last_cpu_time = self.last_cpu_time.get(process.pid)
                    if last_cpu_time is not None:
                        cpu_delta += max(0.0, cpu_time - last_cpu_time)
                    self.last_cpu_time[process.pid] = cpu_time
            except psutil.Error:
                continue
            now = time.perf_counter()
            elapsed = max(now - self.last_wall.get(pid, 0.0), 0.001)
            cpu_percent = cpu_delta / elapsed / self.cpu_cores * 100
            self.cpu_datas[name].append(cpu_percent)
            self.last_wall[pid] = now

        max_v = 0.0
        for lst in self.cpu_datas.values():
            for v in lst:
                max_v = max(max_v, v)
        self.cmax_value.target_value = max_v

    def wheelEvent(self, event: QWheelEvent) -> None:
        self.offset_timer.target_value += event.angleDelta().y()
        return super().wheelEvent(event)

    def refresh(
        self, _multiple_factor: float = 1.0, raise_overlay: bool = False
    ) -> None:
        visible = self.ctx.debugging
        if self.isVisible() != visible:
            self.setVisible(visible)
        if not visible:
            return
        if raise_overlay:
            self.raise_()
        now = time.perf_counter()
        if now - self._last_refresh < 1.0 / 60.0:
            return
        self._last_refresh = now
        self.update()

    def adjustToParent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        bounds = parent.rect()
        width = min(self.width(), bounds.width())
        height = min(self.height(), bounds.height())
        x = max(0, min(self.x(), bounds.width() - width))
        y = max(0, min(self.y(), bounds.height() - height))
        self.setGeometry(
            x, y, max(self.minimumWidth(), width), max(self.minimumHeight(), height)
        )

    def _resizeEdges(self, position: QPoint) -> tuple[bool, bool]:
        return (
            position.x() >= self.width() - self.resize_margin,
            position.y() >= self.height() - self.resize_margin,
        )

    def _updateResizeCursor(self, position: QPoint) -> None:
        right, bottom = self._resizeEdges(position)
        if right and bottom:
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif right:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif bottom:
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.unsetCursor()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        event.accept()
        edges = self._resizeEdges(event.pos())
        if any(edges):
            self.resizing = True
            self.resize_edges = edges
            self.resize_origin = event.globalPosition().toPoint()
            self.geometry_origin = self.geometry()
            return
        self.dragging = True
        self.drag_pos = QPoint(event.x(), event.y())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self.resizing:
            delta = event.globalPosition().toPoint() - self.resize_origin
            right, bottom = self.resize_edges
            width = self.geometry_origin.width() + (delta.x() if right else 0)
            height = self.geometry_origin.height() + (delta.y() if bottom else 0)
            self.resize(
                max(self.minimumWidth(), width), max(self.minimumHeight(), height)
            )
            self.adjustToParent()
            event.accept()
            return
        if not self.dragging:
            self._updateResizeCursor(event.pos())
            return super().mouseMoveEvent(event)
        event.accept()
        self.move(self.pos() + event.pos() - self.drag_pos)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        event.accept()
        self.dragging = False
        self.resizing = False
        self._updateResizeCursor(event.pos())

    def _drawText(self, painter: QPainter, x: int, y: int, text: str) -> bool:
        bounds = painter.fontMetrics().boundingRect(text).translated(x, y)
        if not self.rect().contains(painter.worldTransform().mapRect(bounds)):
            return False
        if painter.hasClipping() and not painter.clipBoundingRect().contains(bounds):
            return False
        painter.drawText(x, y, text)
        return True

    @override
    def paintGL(self) -> None:
        painter = QPainter(self)
        try:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_SourceOver
            )
            if not self.ctx.debugging:
                return
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.translate(0, 50 + self.offset_timer.current_value)

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(
                QColor(255, 255, 255, 100) if theme.isLight() else QColor(0, 0, 0, 100)
            )

            y = 0
            column_width = 420
            chart_width = column_width - 10
            mem_rect = QRect(5, y - 215, chart_width, 200)
            cpu_rect = QRect(5, y - 430, chart_width, 200)
            beat_height = 100
            beat_rect = QRect(5, y - 445 - beat_height, chart_width, beat_height)

            painter.drawRect(
                0,
                -int(self.offset_timer.current_value) - 50,
                self.width(),
                self.height(),
            )
            painter.drawRect(mem_rect)  # make the
            painter.drawRect(mem_rect)  # color darker
            painter.drawRect(cpu_rect)  # make the
            painter.drawRect(cpu_rect)  # color darker
            painter.drawRect(beat_rect)  # make the
            painter.drawRect(beat_rect)  # color darker

            painter.setPen(
                QPen(
                    QColor(255, 255, 255) if theme.isDark() else QColor(0, 0, 0),
                    1,
                )
            )
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setFont(self.content_ft)

            mem_max = self.mmax_value.current_value * 1.1
            if mem_max > 0:
                painter.save()
                painter.setClipRect(mem_rect)
                for name, values in self.mem_datas.items():
                    path = QPainterPath()
                    if not values:
                        continue
                    path.moveTo(5, values[0] / mem_max * -200 + y - 15)
                    for i, v in enumerate(values):
                        x = 5 + chart_width * (i / 200)
                        y_ = v / mem_max * -200 - 15
                        path.lineTo(x, y_)
                    txt = f'{name} - {(values[-1] / 1024 / 1024):.2f} MB'
                    self._drawText(
                        painter,
                        int(
                            max(
                                0,
                                x - self.content_metri.horizontalAdvance(txt) - 5,
                            )
                        ),
                        int(y_ - 5),
                        txt,
                    )
                    painter.drawPath(path)
                painter.restore()

            cpu_max = self.cmax_value.current_value
            if cpu_max > 0:
                painter.save()
                painter.setClipRect(cpu_rect)
                for name, cpu_values in self.cpu_datas.items():
                    path = QPainterPath()
                    if not cpu_values:
                        continue
                    path.moveTo(5, cpu_values[0] / cpu_max * -200 + y - 230)
                    for i, cpu_value in enumerate(cpu_values):
                        x = 5 + chart_width * (i / 200)
                        y_ = cpu_value / cpu_max * -200 - 230
                        path.lineTo(x, y_)
                    txt = f'{name} - {(cpu_values[-1]):.2f}%'
                    self._drawText(
                        painter,
                        int(
                            max(
                                0,
                                x - self.content_metri.horizontalAdvance(txt) - 5,
                            )
                        ),
                        int(y_ - 5),
                        txt,
                    )
                    painter.drawPath(path)
                painter.restore()

            painter.save()
            painter.setClipRect(beat_rect)
            center_x = beat_rect.left() + beat_rect.width() / 2.0
            top = float(beat_rect.top())
            height = float(beat_rect.height())
            manager = getattr(self.ctx, 'playing_manager', None)
            result = getattr(manager, 'beatThisResult', None)
            player = getattr(self.ctx, 'player', None)
            position = 0.0
            if player is not None:
                try:
                    position = float(player.getSmoothPosition())
                except Exception:
                    position = 0.0
            scale = (beat_rect.width() / 2.0) / 2.0
            if result is not None and cfg.beat_detection_enabled:
                first = bisect_left(result.beats, position - 2.5)
                last = bisect_right(result.beats, position + 2.5)
                visible_events = result.events[first:last]
                for event in visible_events:
                    if event.duration <= 0:
                        continue
                    color = (
                        QColor(255, 170, 70) if event.downbeat else QColor(80, 200, 255)
                    )
                    color.setAlpha(52)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(color)
                    left = center_x + (event.time - position) * scale
                    right = center_x + (event.time + event.duration - position) * scale
                    painter.drawRect(QRectF(left, top + 2, right - left, height - 4))
                for event in visible_events:
                    x = center_x + (event.time - position) * scale
                    if x < beat_rect.left() or x > beat_rect.right():
                        continue
                    color = (
                        QColor(255, 170, 70) if event.downbeat else QColor(80, 200, 255)
                    )
                    painter.setPen(QPen(color, 2))
                    painter.drawLine(QPointF(x, top), QPointF(x, top + height))
            if self.noise_datas:
                noise_path = QPainterPath()
                value_height = max(1.0, height - 20.0)
                value_bottom = top + height - 16.0
                started = False
                for sample_position, noisy in self.noise_datas:
                    if (
                        sample_position < position - 2.2
                        or sample_position > position + 2.2
                    ):
                        continue
                    x = center_x + (sample_position - position) * scale
                    y_ = value_bottom - noisy * value_height
                    if started:
                        noise_path.lineTo(x, y_)
                    else:
                        noise_path.moveTo(x, y_)
                        started = True
                painter.setPen(
                    QPen(
                        QColor(140, 255, 170)
                        if theme.isDark()
                        else QColor(20, 160, 90),
                        2,
                    )
                )
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(noise_path)
            if result is not None and cfg.beat_detection_enabled:
                intensity_path = QPainterPath()
                value_height = max(1.0, height - 20.0)
                value_bottom = top + height - 16.0
                steps = 220
                for step in range(steps + 1):
                    sample_time = position - 2.2 + 4.4 * step / steps
                    x = center_x + (sample_time - position) * scale
                    y_ = (
                        value_bottom
                        - visualIntensityAt(result, sample_time) * value_height
                    )
                    if step == 0:
                        intensity_path.moveTo(x, y_)
                    else:
                        intensity_path.lineTo(x, y_)
                painter.setPen(
                    QPen(
                        QColor(255, 120, 200)
                        if theme.isDark()
                        else QColor(200, 40, 130),
                        2,
                    )
                )
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(intensity_path)
            painter.setPen(
                QPen(
                    QColor(255, 255, 255) if theme.isDark() else QColor(0, 0, 0),
                    1,
                )
            )
            painter.setBrush(Qt.BrushStyle.NoBrush)
            self._drawText(
                painter,
                10,
                beat_rect.bottom() - 9,
                f'Beat This! · {result.model}'
                if result is not None and cfg.beat_detection_enabled
                else 'Beat This!',
            )
            painter.setPen(QPen(QColor(255, 255, 255), 2))
            painter.drawLine(QPointF(center_x, top), QPointF(center_x, top + height))
            painter.restore()

            y += 10
            export_info = lyricVideoExportDebugInfo()
            blocks: list[tuple[str, list[str]]] = []
            if export_info:
                blocks.append(('Lyric Video Export', export_info))
            for info in self.ctx.debugging_obj.infos:
                name, lines = next(iter(info.items()))
                blocks.append((name, lines))

            if blocks:
                available_width = max(1, self.width() - 20)
                column_count = max(1, available_width // column_width)
                column_heights = [y for _ in range(column_count)]
                columns = list(range(column_count))

                for name, lines in blocks:
                    column = min(columns, key=column_heights.__getitem__)
                    x = int(10 + column * column_width)
                    block_y = column_heights[column]
                    text_width = max(1, int(column_width) - 20)
                    painter.setFont(self.title_ft)
                    self._drawText(painter, x, block_y, name)
                    block_y += self.title_height + 10
                    painter.setFont(self.content_ft)
                    for line in lines:
                        self._drawText(
                            painter,
                            x + 10,
                            block_y,
                            self.content_metri.elidedText(
                                line, Qt.TextElideMode.ElideRight, text_width
                            ),
                        )
                        block_y += self.content_height + 1
                    column_heights[column] = block_y + 12
        finally:
            painter.end()
