from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Callable, cast, override

import shiboken6
from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QKeyEvent,
    QMouseEvent,
    QPaintEvent,
    QPainter,
    QPen,
    QPixmap,
    QResizeEvent,
    Qt,
)
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QSlider,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon,
    InfoBar,
    LineEdit,
    PasswordLineEdit,
    PushButton,
    SearchLineEdit,
    Slider,
    SubtitleLabel,
    TitleLabel,
    TransparentPushButton,
    TransparentToolButton,
)

from core import theme
from core.app_context import AppContext
from core.audio_player import getAudioDevices
from core.beat_this import (
    BEAT_THIS_MODELS,
    BeatThisModelSpec,
    getBeatThisModel,
    installBeatThis,
    isBeatThisReady,
)
from core.config import cfg, decryptSecret, encryptSecret, scheduleConfigSave
from core.downloader import DownloadDetail, asyncTask
from core.i18n import (
    Language,
    bindText,
    hasTranslation,
    refreshBoundTexts,
    setBoundText,
    setLanguage,
    tr,
)
from core.icons import bindIcon
from core.llm import LLM
from core.models import CurveInfo
from core.model_proxy import checkModelNetwork, proxyAddress
from core.onnx_runtime import (
    OnnxRuntimeHardware,
    getOnnxRuntimeHardware,
    installOnnxRuntime,
    isOnnxRuntimeReady,
)
from core.whisper_lyrics import (
    WHISPER_MODELS,
    WhisperHardware,
    getWhisperHardware,
    getWhisperModel,
    installWhisper,
    isWhisperReady,
)
from core.ws_server import (
    WebSocketServer,
    QObjectHandler,
)
from services.events import Events, event_bus
from views.eq_editor import EQEditor
from views.error_popup import ErrorPopupWindow
from views.list_widget import SScrollArea, setTransparentBackground
from views.number_viewer import NumberViewer, SettableNumberViewer
from views.playlist_import_dialog import PlaylistImportDialog

if TYPE_CHECKING:
    from core.audio_player import AudioPlayer


class SectionSeparator(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(27)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(
            QColor(255, 255, 255, 120) if theme.isDark() else QColor(0, 0, 0, 120)
        )
        line_width = max(0, self.width() - 30)
        if line_width:
            painter.drawRoundedRect(15, 12, line_width, 3, 1, 1)
        painter.end()


class SectionContainer(QWidget):
    expandedChanged = Signal(str, bool)

    def __init__(
        self, title: str, description: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._expanded = True
        self._searching = False
        self._content_height = 0
        self._content_offset = 0
        self._height_from = 0
        self._height_to = 0
        self._offset_from = 0
        self._offset_to = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)

        self.header = QWidget()
        self.header.setCursor(Qt.CursorShape.PointingHandCursor)
        header_layout = QVBoxLayout(self.header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(2)

        self.title_l = SubtitleLabel()
        self.desc_l = QLabel()
        bindText(self.title_l, title)
        bindText(self.desc_l, description)
        desc_l = self.desc_l
        desc_l.setWordWrap(True)
        desc_l.setStyleSheet(f'color: {"#A8A8A8" if theme.isDark() else "#666666"};')
        title_layout = QHBoxLayout()
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.addWidget(self.title_l, 1)
        self.expand_button = TransparentToolButton()
        self.expand_button.setFixedSize(32, 32)
        self.expand_button.setIconSize(QSize(24, 24))
        title_layout.addWidget(self.expand_button)
        header_layout.addLayout(title_layout)
        header_layout.addWidget(desc_l)

        self.content_view = QWidget()
        self.content_view.setMaximumHeight(16777215)
        self.content_view.setMinimumHeight(0)

        self.content_widget = QWidget(self.content_view)
        self.content_layout = QVBoxLayout(self.content_widget)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(10)

        self.overlay = QWidget(self.content_view)
        self.overlay.setStyleSheet('background: black;')
        self.overlay.hide()

        self.anim = QPropertyAnimation(self, b'contentHeight')
        self.anim.setDuration(375)
        self.anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.anim.finished.connect(self._onAnimFinished)

        layout.addWidget(self.header)
        layout.addWidget(self.content_view)
        self.header.mousePressEvent = lambda e: self._onHeaderClicked()
        self.expand_button.clicked.connect(self._onHeaderClicked)
        self._refreshExpandButton()

    def addWidget(self, widget: QWidget) -> None:
        self.content_layout.addWidget(widget)
        if self._expanded:
            self.content_view.setFixedHeight(self._contentHeightHint())
        self._syncContentGeometry()

    def refreshContentHeight(self) -> None:
        self._refreshExpandButton()
        if not self._expanded and not self._searching:
            self.content_widget.hide()
            self.content_view.setFixedHeight(0)
            return
        self.content_layout.invalidate()
        self.content_layout.activate()
        self._content_height = self._contentHeightHint()
        self.content_view.setFixedHeight(self._content_height)
        self._syncContentGeometry()
        self.content_widget.show()
        self.updateGeometry()

    def setSearching(self, searching: bool) -> None:
        self.anim.stop()
        self._searching = searching
        self._content_offset = 0
        self.header.setCursor(
            Qt.CursorShape.ArrowCursor
            if searching
            else Qt.CursorShape.PointingHandCursor
        )
        self.overlay.hide()

    def collapseNow(self) -> None:
        self._expanded = False
        self._content_offset = 0
        self.refreshContentHeight()

    def isExpanded(self) -> bool:
        return self._expanded

    @property
    def title(self) -> str:
        return self._title

    def _onHeaderClicked(self) -> None:
        if not self._searching:
            self.toggle()

    def _refreshExpandButton(self) -> None:
        expanded = self._expanded or self._searching
        self.expand_button.setEnabled(not self._searching)
        bindIcon(self.expand_button, 'drop_up' if expanded else 'drop_down')
        label = tr(
            'setting_page.collapse_section'
            if expanded
            else 'setting_page.expand_section'
        )
        self.expand_button.setToolTip(label)
        self.expand_button.setAccessibleName(f'{self.title_l.text()} · {label}')

    def toggle(self) -> None:
        self.setExpanded(not self._expanded)

    def setExpanded(self, expanded: bool) -> None:
        if (
            expanded == self._expanded
            and self.anim.state() != QPropertyAnimation.State.Running
        ):
            return
        self._expanded = expanded
        self._refreshExpandButton()
        self.expandedChanged.emit(self._title, expanded)
        self._content_height = self._contentHeightHint()
        self.content_view.setFixedHeight(max(0, self.content_view.height()))
        self._height_from = self.content_view.height()
        self._height_to = self._content_height if expanded else 0
        if self._height_from == 0:
            self._content_offset = 0
        self._offset_from = self._content_offset
        self._offset_to = 0 if expanded else -self._height_from
        self._syncContentGeometry()
        self.content_widget.show()
        self.overlay.setGeometry(self.content_view.rect())
        self.overlay.hide()

        self.anim.stop()
        self.anim.setStartValue(self._height_from)
        self.anim.setEndValue(self._height_to)
        self.anim.start()

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._syncContentGeometry()

    def _syncContentGeometry(self) -> None:
        self.header.setFixedHeight(self.header.heightForWidth(self.width()))
        height = self._contentHeightHint()
        self.content_widget.setGeometry(
            0, self._content_offset, self.content_view.width(), height
        )
        self.overlay.setGeometry(self.content_view.rect())

    def _contentHeightHint(self) -> int:
        return max(
            self.content_widget.sizeHint().height(),
            self.content_layout.sizeHint().height(),
        )

    def _onAnimFinished(self) -> None:
        if self._expanded:
            self.content_view.setFixedHeight(self._content_height)
            self.overlay.hide()
        else:
            self.content_widget.hide()

    def getContentHeight(self) -> int:
        return self.content_view.height()

    def setContentHeight(self, value: int) -> None:
        height = max(0, value)
        self.content_view.setFixedHeight(height)
        span = self._height_to - self._height_from
        ratio = 0.0 if span == 0 else (height - self._height_from) / span
        self._content_offset = round(
            self._offset_from + (self._offset_to - self._offset_from) * ratio
        )
        self._syncContentGeometry()
        layout = self.layout()
        if layout is not None:
            layout.activate()
        parent = self.parentWidget()
        if parent is not None:
            layout = parent.layout()
            if layout is not None:
                layout.activate()

    contentHeight = Property(int, getContentHeight, setContentHeight)


class FontGrid(QAbstractScrollArea):
    fontSelected = Signal(str)
    _ROW_HEIGHT = 86

    def __init__(self, default_family: str) -> None:
        super().__init__()
        self._fallback = QFont(default_family)
        self._fallback.setPixelSize(22)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFixedHeight(3 * self._ROW_HEIGHT)
        self.viewport().setAutoFillBackground(False)
        self.viewport().setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.verticalScrollBar().setSingleStep(self._ROW_HEIGHT // 2)
        self._families: list[str] = []
        self._matches: list[str] = []
        self._columns = 1
        self._current = 0
        self._hovered = -1

    def filterFonts(self, text: str) -> None:
        if not self._families:
            self._families = QFontDatabase.families()
        query = text.strip().casefold()
        self._matches = [f for f in self._families if query in f.casefold()]
        current = self.font().family()
        if not query and current in self._matches:
            self._matches.remove(current)
            self._matches.insert(0, current)
        self._current = 0
        self._hovered = -1
        self.verticalScrollBar().setValue(0)
        self._layoutGrid()

    def _layoutGrid(self) -> None:
        self._columns = max(1, self.viewport().width() // 190)
        rows = (len(self._matches) + self._columns - 1) // self._columns
        bar = self.verticalScrollBar()
        bar.setPageStep(self.viewport().height())
        bar.setRange(0, max(0, rows * self._ROW_HEIGHT - bar.pageStep()))
        self.viewport().update()

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._layoutGrid()

    def _cardRect(self, index: int) -> QRect:
        row, column = divmod(index, self._columns)
        width = self.viewport().width() // self._columns
        y = row * self._ROW_HEIGHT - self.verticalScrollBar().value()
        return QRect(column * width, y, width, self._ROW_HEIGHT).adjusted(4, 4, -4, -4)

    def _indexAt(self, pos: QPoint) -> int:
        row = (pos.y() + self.verticalScrollBar().value()) // self._ROW_HEIGHT
        column = pos.x() // max(1, self.viewport().width() // self._columns)
        index = row * self._columns + column
        if 0 <= index < len(self._matches) and self._cardRect(index).contains(pos):
            return index
        return -1

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        hovered = self._indexAt(event.position().toPoint())
        if hovered != self._hovered:
            self._hovered = hovered
            self.viewport().setCursor(
                Qt.CursorShape.PointingHandCursor
                if hovered >= 0
                else Qt.CursorShape.ArrowCursor
            )
            self.viewport().update()

    @override
    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = -1
        self.viewport().update()
        super().leaveEvent(event)

    @override
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        index = self._indexAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and index >= 0:
            self._current = index
            self.fontSelected.emit(self._matches[index])
            self.viewport().update()

    @override
    def keyPressEvent(self, event: QKeyEvent) -> None:
        steps = {
            Qt.Key.Key_Left: -1,
            Qt.Key.Key_Right: 1,
            Qt.Key.Key_Up: -self._columns,
            Qt.Key.Key_Down: self._columns,
        }
        if self._matches and event.key() in steps:
            self._current = max(
                0, min(len(self._matches) - 1, self._current + steps[event.key()])
            )
            bar = self.verticalScrollBar()
            top = self._current // self._columns * self._ROW_HEIGHT
            bottom = top + self._ROW_HEIGHT
            bar.setValue(max(bottom - bar.pageStep(), min(top, bar.value())))
            self.viewport().update()
        elif self._matches and event.key() in (
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
        ):
            self.fontSelected.emit(self._matches[self._current])
        else:
            super().keyPressEvent(event)

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = QColor('white' if theme.isDark() else 'black')
        accent = theme.getSystemThemeColor()
        center = Qt.AlignmentFlag.AlignCenter
        if not self._matches:
            painter.setPen(ink)
            painter.drawText(
                self.viewport().rect(), center, tr('setting_page.font_empty')
            )
        offset = self.verticalScrollBar().value()
        first = (offset + event.rect().top()) // self._ROW_HEIGHT
        end = (offset + event.rect().bottom()) // self._ROW_HEIGHT + 1
        for index in range(
            first * self._columns, min(len(self._matches), end * self._columns)
        ):
            family = self._matches[index]
            rect = self._cardRect(index)
            selected = family == self.font().family()
            focused = self.hasFocus() and index == self._current
            fill = QColor(accent if selected else ink)
            fill.setAlpha(
                36 if selected else 22 if index == self._hovered or focused else 10
            )
            border = QColor(ink)
            border.setAlpha(70 if focused else 30)
            painter.setPen(QPen(accent, 2) if selected else QPen(border, 1))
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 8, 8)
            painter.setPen(ink)
            preview = QFont(self._fallback)
            preview.setFamily(family)
            preview.setStyleStrategy(QFont.StyleStrategy.NoFontMerging)
            painter.setFont(preview)
            sample = rect.adjusted(6, 4, -6, -27)
            metrics = painter.fontMetrics()
            if metrics.inFont('你') and metrics.inFont('好'):
                painter.drawText(sample, center, 'Abc123你好')
            else:
                painter.setFont(self._fallback)
                suffix = painter.fontMetrics().horizontalAdvance('你好')
                prefix = metrics.horizontalAdvance('Abc123')
                painter.drawText(sample.adjusted(prefix, 0, 0, 0), center, '你好')
                painter.setFont(preview)
                painter.drawText(sample.adjusted(0, 0, -suffix, 0), center, 'Abc123')
            painter.setFont(self.font())
            label = painter.fontMetrics().elidedText(
                family, Qt.TextElideMode.ElideRight, rect.width() - 16
            )
            painter.drawText(rect.adjusted(8, 47, -8, -7), center, label)
        painter.end()


class ModelInstallPanel(QWidget):
    detailReceived = Signal(object)

    def __init__(self, status: QLabel) -> None:
        super().__init__()
        self.status = status
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setStyleSheet('font-weight: 600;')
        self.elapsed = QLabel()
        self.elapsed.hide()
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(16)
        self.bar.setValue(0)
        self.bar.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        progress_row = QHBoxLayout()
        progress_row.setSpacing(12)
        progress_row.addWidget(self.bar, 1)
        progress_row.addWidget(self.elapsed)
        layout.addLayout(progress_row)
        stats = QHBoxLayout()
        self.amount = QLabel()
        self.speed = QLabel()
        self.eta = QLabel()
        for key, label, stretch in (
            ('file', self.amount, 6),
            ('speed', self.speed, 3),
            ('eta', self.eta, 3),
        ):
            column = QVBoxLayout()
            column.setSpacing(3)
            caption = QLabel()
            bindText(caption, 'setting_page.transfer_' + key)
            caption.setWordWrap(True)
            caption.setStyleSheet('font-size: 12px;')
            label.setStyleSheet('font-size: 15px; font-weight: 600;')
            label.setWordWrap(True)
            column.addWidget(caption)
            column.addWidget(label)
            stats.addLayout(column, stretch)
        layout.addLayout(stats)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(400)
        self.log.setFixedHeight(124)
        layout.addWidget(self.log)
        self.detailReceived.connect(self._detail, Qt.ConnectionType.QueuedConnection)
        self._running = False
        self._failed = False
        self.hide()

    def _tick(self) -> None:
        now = time.monotonic()
        seconds = int(now - self._start_time)
        setBoundText(
            self.elapsed,
            'setting_page.transfer_elapsed',
            duration=f'{seconds // 60:02}:{seconds % 60:02}',
        )
        if now - self._last_update >= 30 and not self._warned:
            self._warned = True
            self._append(tr('setting_page.install_silent'))
        if self._filename and now - self._last_update > 5:
            self.speed.setText('—')
            self.eta.setText('—')

    def updateTheme(self) -> None:
        dark = theme.isDark()
        color = (
            ('#ff99a4' if dark else '#c42b1c')
            if self._failed
            else theme.getSystemThemeColor().name()
        )
        track = 'rgba(255,255,255,40)' if dark else 'rgba(0,0,0,28)'
        self.bar.setStyleSheet(
            f'QProgressBar {{background: {track}; border: none; border-radius: 8px;}}'
            f'QProgressBar::chunk {{background: {color}; border-radius: 8px;}}'
        )
        self.log.setStyleSheet(
            f'background: rgba(0,0,0,{55 if dark else 10}); color: {"#eeeeee" if dark else "#303030"};'
            f'border: 1px solid {track}; border-radius: 8px; padding: 6px; font-size: 13px;'
        )

    def start(self) -> None:
        self._running = True
        self._failed = False
        self._stage = ''
        self._filename = ''
        self._received = 0
        self._start_time = time.monotonic()
        self._warned = False
        self._last_update = self._start_time
        self._tick()
        self.timer.start()
        self.elapsed.show()
        self.status.setStyleSheet('font-size: 17px; font-weight: 600;')
        self.amount.setText('—')
        self.speed.setText('—')
        self.eta.setText('—')
        self.log.clear()
        self.bar.setValue(0)
        self.updateTheme()
        self.bar.show()
        self.show()
        self._append(self.status.text())

    def stage(self, fraction: float) -> None:
        self._last_update = time.monotonic()
        self._warned = False
        self.bar.setValue(round(fraction * 1000))
        text = self.status.text().rsplit(' · ', 1)[0]
        if self._stage != text:
            self._stage = text
            self._append(text)

    def finish(self, error: str) -> None:
        self._running = False
        self.timer.stop()
        self._tick()
        self.status.setStyleSheet('font-weight: 600;')
        self._failed = bool(error)
        if not error:
            self.bar.setValue(1000)
        self.speed.setText('—')
        self.eta.setText('—')
        self.updateTheme()
        self._append(tr(error) if error else self.status.text())

    def report(self, detail: DownloadDetail) -> None:
        if shiboken6.isValid(self):
            self.detailReceived.emit(detail)

    def _append(self, line: str) -> None:
        self.log.appendPlainText(time.strftime('%H:%M:%S  ') + line)

    @staticmethod
    def _size(value: float) -> str:
        for unit in ('B', 'KB', 'MB', 'GB'):
            if value < 1000 or unit == 'GB':
                return f'{value:.1f} {unit}' if unit != 'B' else f'{value:.0f} B'
            value /= 1000
        return '—'

    def _detail(self, detail: DownloadDetail) -> None:
        if not self._running:
            return
        self._last_update = time.monotonic()
        self._warned = False
        received, total = detail.received, detail.total
        if received is None:
            self._append(detail.text)
            self.speed.setText('—')
            self.eta.setText('—')
            return
        now = self._last_update
        if self._filename != detail.text or received < self._received:
            self._filename = detail.text
            self._started = now
            self._base = received
            self._append(tr('setting_page.transfer_start', filename=detail.text))
            self.speed.setText('—')
            self.eta.setText('—')
        self._received = received
        amount = self._size(received)
        if total:
            amount += f' / {self._size(total)}  ·  {received / total:.1%}'
        self.amount.setText(amount)
        elapsed = now - self._started
        if elapsed >= 0.2 and received > self._base:
            speed = (received - self._base) / elapsed
            self.speed.setText(self._size(speed) + '/s')
            if total:
                seconds = max(0, round((total - received) / speed))
                self.eta.setText(f'{seconds // 60:02}:{seconds % 60:02}')


class SettingPage(QWidget):
    whisperInstallProgress = Signal(str, float)
    whisperInstallFinished = Signal(str)
    onnxRuntimeInstallProgress = Signal(str, float)
    onnxRuntimeInstallFinished = Signal(str)
    beatThisInstallProgress = Signal(str, float)
    beatThisInstallFinished = Signal(str)

    def __init__(
        self,
        ctx: AppContext,
    ) -> None:
        super().__init__()
        self.now_volume = QLabel(tr('setting_page.current_volume_db_value', value=0))

        self._logger = logging.getLogger(__name__)
        self.ctx = ctx
        self._launchwindow = ctx.launch_window
        self._ws_server: WebSocketServer = ctx.ws_server  # type: ignore
        self._ws_handler: QObjectHandler = ctx.ws_handler  # type: ignore
        self._app = ctx.app

        global_layout = QVBoxLayout(self)
        global_layout.setContentsMargins(0, 0, 0, 0)

        self.scroller = SScrollArea()

        self.setObjectName('SettingPage')
        self._separators: list[SectionSeparator] = []
        self._subtitle_labels: list[QLabel] = []
        self._groups: list[QWidget] = []
        self._current_group_layout: QVBoxLayout | None = None
        self._search_widgets: list[
            tuple[QWidget, SectionContainer | None, tuple[str, ...]]
        ] = []
        self.lyrics_physics_boxes: list[CardWidget] = []
        self.lyrics_scrolling_boxes: list[CardWidget] = []

        self._search_shadow = QLabel(self)
        self._search_shadow.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        self.search_input = SearchLineEdit(self)
        self.search_input.setObjectName('SettingSearchInput')
        self.search_input.setPlaceholderText(tr('setting_page.search_placeholder'))
        self.search_input.setAccessibleName(tr('setting_page.search_placeholder'))
        self.search_input.setFixedHeight(44)

        self.options_layout = QVBoxLayout()
        self.options_layout.setContentsMargins(24, 84, 24, 24)
        self.options_layout.setSpacing(24)
        self.options_layout.setVerticalSizeConstraint(
            QLayout.SizeConstraint.SetFixedSize
        )
        self._current_section: SectionContainer | None = None
        self._sections: list[SectionContainer] = []
        self._advanced_widgets: list[QWidget] = []
        self._easy_text_widgets: list[QWidget] = []
        self.options_widget = QWidget()
        self.options_widget.setLayout(self.options_layout)
        self.no_results_label = QLabel()
        bindText(self.no_results_label, 'setting_page.search_no_results')
        self.no_results_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.no_results_label.setWordWrap(True)
        self.no_results_label.setContentsMargins(16, 32, 16, 32)
        self._subtitle_labels.append(self.no_results_label)
        self.no_results_label.hide()
        self._initOptions()
        for section in self._sections:
            if section is self.whisper_section or cfg.setting_section_expanded.get(
                section.title, False
            ):
                continue
            section.collapseNow()
        self._syncSectionExpandedConfig()
        self.options_layout.addWidget(self.no_results_label)

        self.scroller.setWidget(self.options_widget)
        self.scroller.setWidgetResizable(True)

        global_layout.addWidget(self.scroller)
        self._applyAdvancedSettingsVisibility()
        self.search_input.raise_()
        self.search_input.textChanged.connect(self._filterSettings)
        self.updateTheme()

        event_bus.subscribe(Events.WEBSOCKET_CONNECTED, self._onWsConnected)
        event_bus.subscribe(Events.WEBSOCKET_DISCONNECTED, self._onWsDisconnected)
        event_bus.subscribe(Events.POST_THEME_CHANGED, self.updateTheme)
        event_bus.subscribe(Events.LANGUAGE_CHANGED, self.updateLanguage)
        event_bus.subscribe(Events.DB_CHANGED, self._onVolumeChanged)
        event_bus.subscribe(
            Events.DESKTOP_LYRICS_ANCHOR_CHANGED, self._refreshAnchorBox
        )

    @property
    def _dp(self):
        return self.ctx.playing_page

    @property
    def _mwindow(self):
        return self.ctx.main_window

    @property
    def _player(self):
        return self.ctx.player

    @property
    def _dsp(self):
        return self.ctx.desktop_lyrics_page

    def updateTheme(self) -> None:
        self.setStyleSheet(
            f'QLabel {{ color: {"white" if theme.isDark() else "black"}; }}'
        )
        setTransparentBackground(self)
        for panel in self.findChildren(ModelInstallPanel):
            panel.updateTheme()
        for separator in self._separators:
            separator.update()
        for label in self._subtitle_labels:
            label.setStyleSheet(f'color: {"#a8a8a8" if theme.isDark() else "#666666"};')
        self.search_input.setStyleSheet(
            'SearchLineEdit#SettingSearchInput {'
            f'background: {"rgba(36, 36, 36, 245)" if theme.isDark() else "rgba(255, 255, 255, 245)"};'
            f'color: {"white" if theme.isDark() else "black"};'
            f'border: 1px solid {"rgba(255, 255, 255, 28)" if theme.isDark() else "rgba(0, 0, 0, 28)"};'
            'border-radius: 22px; padding-left: 16px; padding-right: 48px;}'
        )
        self.font_grid.viewport().update()

    @override
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        width = min(680, max(0, self.width() - 64))
        self.search_input.setGeometry((self.width() - width) // 2, 16, width, 44)
        rect = self.search_input.geometry().translated(0, 4)
        self._search_shadow.setGeometry(rect.adjusted(-20, -20, 20, 20))
        if self._search_shadow.pixmap().size() != self._search_shadow.size():
            shadow = QPixmap(self._search_shadow.size())
            shadow.fill(Qt.GlobalColor.transparent)
            with QPainter(shadow) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                for i in range(20):
                    painter.setBrush(QColor(0, 0, 0, 1 + i // 6))
                    painter.drawRoundedRect(
                        shadow.rect().adjusted(i, i, -i, -i), 42 - i, 42 - i
                    )
            self._search_shadow.setPixmap(shadow)

    def updateLanguage(self) -> None:
        refreshBoundTexts()
        self.model_proxy_mode.setItemText(0, tr('setting_page.proxy_auto'))
        self._refreshLanguageBox()
        self._refreshPlayMethodBox()
        self._refreshConnectionStatus()
        self._refreshAnchorBox()
        self._refreshWhisperModels()
        self._refreshWhisperState()
        self._refreshOnnxRuntimeState()
        self._refreshBeatThisModels()
        self._refreshBeatThisState()
        if hasattr(self, 'target_lufs_label'):
            self.target_lufs_label.setText(tr('setting_page.target_lufs_value'))
        self.search_input.setPlaceholderText(tr('setting_page.search_placeholder'))
        self.search_input.setAccessibleName(tr('setting_page.search_placeholder'))
        self.font_search.setPlaceholderText(tr('setting_page.font_search'))
        self.font_search.setAccessibleName(tr('setting_page.font_search'))
        self.import_input.setPlaceholderText(tr('playlist_import.placeholder'))
        self.import_input.setAccessibleName(tr('playlist_import.title'))
        self.font_grid.setAccessibleName(tr('setting_page.font'))
        self.font_grid.viewport().update()
        self._filterSettings()

    def _initOptions(self) -> None:
        lw = self._launchwindow
        if lw:
            lw.subtitle('Setting up sidebar options...')

        self.advanced_settings_box = CheckBox()
        bindText(self.advanced_settings_box, 'setting_page.enable_advanced_settings')
        self.advanced_settings_box.setChecked(cfg.show_advanced_settings)
        self.advanced_settings_box.checkStateChanged.connect(
            self._onAdvancedSettingsChanged
        )
        self.addSetting(
            'setting_page.enable_advanced_settings',
            'setting_page.enable_advanced_settings_description',
            self.advanced_settings_box,
        )

        self._addGroup('setting_page.group_general', 'setting_page.group_general_desc')
        self._addAppSection()
        if lw:
            lw.subtitle('Setting up storage options...')
        self._addStorageSection()

        self._addGroup('setting_page.group_audio', 'setting_page.group_audio_desc')
        self._addPlaybackSection()
        self._addCrossfadeSection()
        self._addEffectsSection()
        if lw:
            lw.subtitle('Setting up loudness balance...')
        self._addLoudnessSection()

        self._addGroup('setting_page.group_visuals', 'setting_page.group_visuals_desc')
        self._addAppearanceSection()
        self._addLyricsSection()
        if lw:
            lw.subtitle('Setting up animations options...')
        self._addAnimationsSection()
        if lw:
            lw.subtitle('Setting up Desktop lyrics options...')
        self._addDesktopLyricsSection()
        if lw:
            lw.subtitle('Setting up FFT options...')
        self._addFftSection()

        self._addGroup(
            'setting_page.group_services', 'setting_page.group_services_desc'
        )
        if lw:
            lw.subtitle('Setting up LLM options...')
        self._addLlmSection()
        if lw:
            lw.subtitle('Setting up connection options...')
        self._addConnectionSection()

        self._addGroup(
            'setting_page.group_experimental', 'setting_page.group_experimental_desc'
        )
        if lw:
            lw.subtitle('Setting up ONNX runtime options...')
        self._addModelProxySection()
        self._addOnnxRuntimeSection()
        self._addWhisperSection()
        if lw:
            lw.subtitle('Setting up beat detection options...')
        self._addBeatSection()
        self._addBeatEffectsSection()

        self._addGroup('playlist_import.title', 'playlist_import.description')
        self.import_input = LineEdit()
        self.import_input.setMaxLength(1_000_000)
        self.import_input.setPlaceholderText(tr('playlist_import.placeholder'))
        self.import_input.setAccessibleName(tr('playlist_import.title'))
        self.addSeparateWidget(
            self.import_input,
            search_keys=(
                'playlist_import.title',
                'playlist_import.description',
                'playlist_import.platforms',
            ),
        )
        self._import_timer = QTimer(self)
        self._import_timer.setSingleShot(True)
        self._import_timer.setInterval(250)
        self._import_timer.timeout.connect(self._importPlaylist)
        self._import_length = 0
        self.import_input.textEdited.connect(self._onImportEdited)
        self.import_input.returnPressed.connect(self._importPlaylist)

        for slider in self.findChildren(QSlider):
            slider.wheelEvent = lambda e: e.ignore()  # type: ignore[method-assign]

    def _onImportEdited(self, text: str) -> None:
        self._import_timer.stop()
        if len(text) - self._import_length > 5:
            self._import_timer.start()
        self._import_length = len(text)

    def _importPlaylist(self) -> None:
        self._import_timer.stop()
        text = self.import_input.text().strip()
        if not text:
            return
        dialog = PlaylistImportDialog(self.ctx, text)
        if dialog.exec():
            self.import_input.clear()
        else:
            self.import_input.selectAll()
        self._import_length = 0
        dialog.deleteLater()

    def _addAppSection(self) -> None:
        self.app_section = self.addSection(
            'setting_page.app', 'setting_page.language_and_application_behavior'
        )

        self.language_box = ComboBox()
        self._refreshLanguageBox()
        self.language_box.currentIndexChanged.connect(self._onLanguageChanged)
        self.addSetting(
            'setting_page.language',
            'setting_page.change_the_display_language_immediately',
            self.language_box,
        )

        self.font_button = TransparentPushButton(self._app.font().family())
        self.font_button.setCheckable(True)
        bindIcon(self.font_button, 'drop_down')
        font_card = self.addSetting(
            'setting_page.font', 'setting_page.font_desc', self.font_button
        )
        font_card.setClickEnabled(True)
        font_card.setCursor(Qt.CursorShape.PointingHandCursor)
        self.font_panel = QWidget()
        panel_layout = QVBoxLayout(self.font_panel)
        panel_layout.setContentsMargins(8, 0, 8, 4)
        panel_layout.setSpacing(8)
        search_row = QHBoxLayout()
        self.font_search = SearchLineEdit()
        self.font_search.setPlaceholderText(tr('setting_page.font_search'))
        self.font_search.setAccessibleName(tr('setting_page.font_search'))
        reset = TransparentPushButton(FluentIcon.SYNC, '')
        bindText(reset, 'setting_page.font_reset')
        search_row.addWidget(self.font_search, 1)
        search_row.addWidget(reset)
        panel_layout.addLayout(search_row)
        self.font_grid = FontGrid(self.ctx.harmony_font_family)
        self.font_grid.setAccessibleName(tr('setting_page.font'))
        panel_layout.addWidget(self.font_grid)
        panel_layout.setVerticalSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        self.font_panel.hide()
        self._addOptionWidget(
            self.font_panel, ('setting_page.font', 'setting_page.font_desc')
        )
        font_card.clicked.connect(self.font_button.toggle)
        self.font_button.toggled.connect(self._toggleFonts)
        self.font_search.textChanged.connect(self.font_grid.filterFonts)
        self.font_grid.fontSelected.connect(self._selectFont)
        reset.clicked.connect(lambda: self._selectFont(self.ctx.harmony_font_family))

        self.addCheckSetting(
            'setting_page.enable_smtc',
            'setting_page.enable_smtc_description',
            'smtc_enabled',
            lambda: self.ctx.smtc.setEnabled(cfg.smtc_enabled),
        )

        self.addCheckSetting(
            'setting_page.debug_mode',
            'setting_page.debug_mode_description',
            'debug_mode',
            self._onDebugModeChanged,
            advanced=True,
        )

        self.addNumberSetting(
            'setting_page.afk_secs',
            'setting_page.afk_secs_desc',
            10,
            6000,
            10,
            'afk_secs',
            advanced=True,
        )

    def _toggleFonts(self, expanded: bool) -> None:
        bindIcon(self.font_button, 'drop_up' if expanded else 'drop_down')
        self.font_panel.setVisible(expanded)
        self.app_section.refreshContentHeight()
        if expanded:
            self.font_grid.filterFonts(self.font_search.text())
            self.font_search.setFocus()
            self.scroller.ensureWidgetVisible(self.font_panel, 0, 12)

    def _selectFont(self, family: str) -> None:
        if family == self._app.font().family():
            return
        cfg.ui_font_family = family
        theme.applyUiFont(self._app, family, self.ctx.harmony_font_family)
        self.font_button.setText(family)
        self.font_grid.viewport().update()
        self.reloadAllLayouts()
        scheduleConfigSave()

    def _onDebugModeChanged(self, enabled: bool) -> None:
        if self.ctx.main_window is not None:
            self.ctx.main_window.setDebugMode(enabled)
        scheduleConfigSave()

    def _addAppearanceSection(self) -> None:
        self.addSection(
            'setting_page.window', 'setting_page.theme_sensitive_background_mixing'
        )

        self.addNumberSetting(
            'setting_page.window_background_mix_ratio',
            'setting_page.larger_value_make_color_of_backgound_nearly_to_image_of_playing_song',
            0,
            1,
            0.05,
            'background_ratio',
            lambda v: self._onBackgroundRatioChanged(v),
        )

    def _addPlaybackSection(self) -> None:
        self.addSection(
            'setting_page.playback',
            'setting_page.playback_order_stereo_output_speed_and_skip_behavior',
        )

        self.play_method_box = ComboBox()
        self._refreshPlayMethodBox()
        self.play_method_box.currentIndexChanged.connect(self._onPlayMethodChanged)
        self.addSetting(
            'setting_page.play_order',
            'setting_page.the_order_of_play',
            self.play_method_box,
        )

        self.device_selector = ComboBox()
        self.device_selector.addItems([
            f'{obj.index + 1}. {obj.display_name}' for obj in getAudioDevices()
        ])
        self.device_selector.setCurrentIndex(cfg.output_device_index)
        self.device_selector.currentIndexChanged.connect(self.deviceChanged)
        self.addSetting(
            'setting_page.output_device',
            'setting_page.the_device_to_output_audio',
            self.device_selector,
        )

        self.addNumberSetting(
            'setting_page.playback_speed',
            'setting_page.speed_of_playing',
            0.1,
            3,
            0.1,
            'play_speed',
            lambda val: self.ctx.playing_manager.setPlaySpeed(val),
        )
        self.addNumberSetting(
            'setting_page.playback_pitch',
            'setting_page.pitch_shift_in_semitones',
            -12,
            12,
            0.1,
            'play_pitch',
            lambda val: self.ctx.playing_manager.setPlayPitch(val),
            advanced=True,
        )

        self.addSpliter()

        self.addCheckSetting(
            'setting_page.smart_skip',
            'setting_page.skip_the_no_sound_section_when_song_ends',
            'skip_nosound',
        )
        self.addNumberSetting(
            'setting_page.skip_threshold',
            'setting_page.the_threshold_of_the_skip',
            -100,
            0,
            1,
            'skip_threshold',
            advanced=True,
        )
        self.addNumberSetting(
            'setting_page.remain_time_to_skip',
            'setting_page.start_detecting_volume_during_the_remaining_specified_seconds',
            1,
            60,
            1,
            'skip_remain_time',
            advanced=True,
        )
        self.addSetting(
            'setting_page.current_volume',
            'setting_page.live_playback_volume_in_db',
            self.now_volume,
            advanced=True,
        )

    def _addCrossfadeSection(self) -> None:
        self.addSection(
            'setting_page.crossfade', 'setting_page.crossfade_settings_description'
        )

        self.addCheckSetting(
            'setting_page.enable_crossfade',
            'setting_page.enable_crossfade_effect',
            'enable_crossfade',
        )
        self.addNumberSetting(
            'setting_page.crossfade_strength',
            'setting_page.crossfade_strength_description',
            0,
            1,
            0.05,
            'crossfade_strength',
        )

        self.addSpliter(advanced=True)

        self.addNumberSetting(
            'setting_page.crossfade_max_duration',
            'setting_page.crossfade_max_duration_description',
            1,
            24,
            0.5,
            'crossfade_max_duration',
            advanced=True,
        )
        self.addChoiceSetting(
            'setting_page.crossfade_curve',
            'setting_page.crossfade_curve_description',
            'crossfade_curve',
            [
                ('smart', 'smart'),
                ('equal_power', 'equal_power'),
                ('sigmoid', 'sigmoid'),
                ('linear', 'linear'),
            ],
            advanced=True,
        )
        self.addNumberSetting(
            'setting_page.crossfade_bpm_window',
            'setting_page.crossfade_bpm_window_description',
            4,
            60,
            1,
            'crossfade_bpm_window',
            advanced=True,
        )
        tempo_match = self.addCheckSetting(
            'setting_page.crossfade_tempo_match',
            'setting_page.crossfade_tempo_match_description',
            'crossfade_tempo_match',
            advanced=True,
        )
        beat_alignment = self.addCheckSetting(
            'setting_page.crossfade_use_beat_this',
            'setting_page.crossfade_use_beat_this_description',
            'crossfade_use_beat_this',
            advanced=True,
        )
        beat_alignment.setEnabled(tempo_match.isChecked())
        tempo_match.toggled.connect(beat_alignment.setEnabled)
        for box in (tempo_match, beat_alignment):
            box.checkStateChanged.connect(scheduleConfigSave)
            box.checkStateChanged.connect(self.ctx.playing_manager.refreshCrossfade)
        self.addCheckSetting(
            'setting_page.crossfade_agc',
            'setting_page.crossfade_agc_description',
            'crossfade_agc',
            advanced=True,
        )
        self.addSpliter()
        self.addCheckSetting(
            'setting_page.lyric_handoff',
            'setting_page.lyric_handoff_description',
            'enable_lyric_handoff',
            self.ctx.playing_manager.updateLyricHandoff,
        )

    def _addEffectsSection(self) -> None:
        self.addSection(
            'setting_page.playback_effects', 'setting_page.playback_effects_description'
        )

        self.addCheckSetting(
            'setting_page.enable_stereo',
            'setting_page.enable_stereo_effect',
            'stereo',
            lambda: self.ctx.playing_manager.restartPlaybackEffects(),
        )
        self.addNumberSetting(
            'setting_page.stereo_haas_index_ms',
            'setting_page.adjust_the_right_channel_delay_of_stereo_haas_effect',
            0,
            30,
            5,
            'stereo_haas_index',
            lambda val: self.ctx.playing_manager.restartPlaybackEffects(),
            advanced=True,
        )

        self.addSpliter()

        self.addCheckSetting(
            'setting_page.enable_reverb',
            'setting_page.enable_reverb_effect',
            'enable_reverb',
            lambda: self.ctx.playing_manager.restartPlaybackEffects(),
        )
        self.addNumberSetting(
            'setting_page.reverb_intensity',
            'setting_page.adjust_the_strength_of_the_reverb_effect',
            0,
            3,
            0.05,
            'reverb_intensity',
            lambda val: self.ctx.playing_manager.restartPlaybackEffects(),
            advanced=True,
        )

        self.addSpliter()

        self.eq_label = SubtitleLabel()
        bindText(self.eq_label, 'setting_page.EQ')
        self._addOptionWidget(self.eq_label, ('setting_page.EQ',))

        self.eq_edit = EQEditor()
        self.eq_edit.setBands(cfg.eq_bands)
        self._player.equalizerFFTDataReady.connect(self.eq_edit.updateFFTData)
        self._player.analysisReset.connect(self.eq_edit._resetFFT)
        self.eq_edit.edited.connect(self._onEQEdited)
        self._addOptionWidget(self.eq_edit, ('setting_page.EQ',))

        self.eq_reset_btn = PushButton(FluentIcon.SYNC, '')
        bindText(self.eq_reset_btn, 'setting_page.reset_eq_curve')
        self.eq_reset_btn.clicked.connect(self._onEQReset)
        self._addOptionWidget(
            self.eq_reset_btn, ('setting_page.EQ', 'setting_page.reset_eq_curve')
        )

    def _onEQEdited(self, _info: CurveInfo) -> None:
        self._saveEQBands()

    def _onEQReset(self) -> None:
        self.eq_edit.setBands([
            (EQEditor.MIN_FREQUENCY, 0.0),
            (EQEditor.MAX_FREQUENCY, 0.0),
        ])
        self._saveEQBands()

    def _saveEQBands(self) -> None:
        cfg.eq_bands = self.eq_edit.getBands()
        scheduleConfigSave()
        self._player.setEqualizer()

    def _addDesktopLyricsSection(self) -> None:
        self.addSection(
            'setting_page.desktop_lyrics',
            'setting_page.floating_lyrics_window_controls',
        )
        dsp = self._dsp
        assert dsp is not None, (
            'Desktop lyrics page must be initialized before settings'
        )

        self.desktop_lyrics_box = CheckBox()
        bindText(self.desktop_lyrics_box, 'setting_page.enable_desktop_lyrics')
        self.desktop_lyrics_box.checkStateChanged.connect(
            lambda: self._onDesktopLyricsEnableChanged()
        )
        self.desktop_lyrics_box.setChecked(cfg.enable_desktop_lyrics)
        self.addSetting(
            'setting_page.enable_desktop_lyrics',
            'setting_page.show_lyrics_in_a_floating_always_on_top_window',
            self.desktop_lyrics_box,
        )

        self.anchor_box = ComboBox()
        self._refreshAnchorBox()
        self.anchor_box.currentIndexChanged.connect(self._onAnchorChanged)
        self.addSetting(
            'setting_page.desktop_lyrics_anchor',
            'setting_page.desktop_lyrics_anchor_description',
            self.anchor_box,
        )

        self.desktop_lyrics_reset_pos = PushButton(FluentIcon.SYNC, '')
        bindText(self.desktop_lyrics_reset_pos, 'setting_page.reset_position')
        self.desktop_lyrics_reset_pos.clicked.connect(dsp.onResetPos)
        self.addSetting(
            'setting_page.reset_position',
            'setting_page.move_the_desktop_lyrics_window_back_to_the_origin',
            self.desktop_lyrics_reset_pos,
        )

    def _addStorageSection(self) -> None:
        self.addSection(
            'setting_page.cache_storage', 'setting_page.cache_storage_description'
        )

        self.addCheckSetting(
            'setting_page.data_cleanup_enabled',
            'setting_page.data_cleanup_enabled_description',
            'data_cleanup_enabled',
        )
        self.addNumberSetting(
            'setting_page.data_cache_max_age_minutes',
            'setting_page.data_cache_max_age_minutes_description',
            1,
            1440,
            1,
            'data_cache_max_age_minutes',
        )
        self.addNumberSetting(
            'setting_page.data_cache_max_mb',
            'setting_page.data_cache_max_mb_description',
            512,
            102400,
            512,
            'data_cache_max_mb',
        )

        self.addSpliter(advanced=True)

        self.addNumberSetting(
            'setting_page.download_concurrent_threads',
            'setting_page.download_concurrent_threads_description',
            1,
            128,
            1,
            'download_concurrent_threads',
            advanced=True,
        )

    def _addLoudnessSection(self) -> None:
        self.addSection(
            'setting_page.loudness',
            'setting_page.target_volume_normalization_for_playback',
            advanced=True,
        )

        self.target_lufs = Slider(Qt.Orientation.Horizontal)
        self.target_lufs.valueChanged.connect(self.onTargetLUFSChanged)
        self.target_lufs.wheelEvent = lambda e: e.ignore()
        self.target_lufs.sliderReleased.connect(self.onLoudnessSet)
        self.target_lufs.setRange(-60, 0)
        self.target_lufs.setSingleStep(1)
        self.target_lufs.setValue(cfg.target_lufs)
        self.target_lufs.setMinimumWidth(240)
        self.target_lufs.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding
        )
        self.target_lufs_label = SubtitleLabel(tr('setting_page.target_lufs_value'))
        self.addSetting(
            'setting_page.target_lufs',
            'setting_page.apply_loudness_desc',
            self.target_lufs,
            advanced=True,
            expand=True,
        )

        middle_widget = QWidget()
        middle_layout = QHBoxLayout()
        middle_layout.addWidget(self.target_lufs_label)
        self.target_lufs_viewer = NumberViewer(self.ctx)
        self.target_lufs_viewer.setText(str(cfg.target_lufs))
        middle_layout.addWidget(self.target_lufs_viewer)
        middle_layout.addSpacerItem(
            QSpacerItem(
                10, 10, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
            )
        )
        middle_layout.setSpacing(8)
        middle_widget.setLayout(middle_layout)
        self.addSeparateWidget(
            middle_widget,
            advanced=True,
            search_keys=(
                'setting_page.target_lufs',
                'setting_page.apply_loudness_desc',
            ),
        )

        self.addInfoBlock(
            'setting_page.reference',
            'setting_page.range_60_quietest_0_loudest_recommend_16_18_youtube_14_lufs_netflix_27',
            advanced=True,
        )

    def _addAnimationsSection(self) -> None:
        self.addSection(
            'setting_page.animations',
            'setting_page.animations_desc',
            advanced=True,
        )

        self.lyrics_physics_boxes = []

        self.lyrics_type_box = self.addChoiceSetting(
            'setting_page.lyrics_animation_type',
            'setting_page.lyrics_animation_type_desc',
            'lyrics_animation_type',
            [('Physics', 'physics'), ('Scrolling', 'scrolling')],
            onChanged=self._onLyricsAnimationTypeChanged,
            advanced=True,
        )
        self.lyrics_physics_boxes.append(
            self.addNumberSetting(
                'setting_page.lyrics_smooth_factor',
                'setting_page.larger_value_means_a_more_sudden_change',
                0,
                1,
                0.002,
                'lyrics_smooth_factor',
                advanced=True,
            )
        )
        self.lyrics_physics_boxes.append(
            self.addNumberSetting(
                'setting_page.acceleration_smooth_factor',
                'setting_page.smaller_value_means_a_more_bounce_effect',
                0,
                1,
                0.002,
                'acceleration_smooth_factor',
                advanced=True,
            )
        )

        self.lyrics_scrolling_boxes = []
        self.lyrics_scrolling_boxes.append(
            self.addNumberSetting(
                'setting_page.lyrics_scroll_duration',
                'setting_page.lyrics_scroll_duration_desc',
                50,
                10000,
                50,
                'lyrics_scrolling_duration',
                lambda v: event_bus.emit(Events.LYRICS_SCROLLING_DURATION_CHANGED, v),
                True,
            )
        )

        self.addSpliter()

        self.addNumberSetting(
            'setting_page.scroll_duration',
            'setting_page.scroll_duration_desc',
            50,
            10000,
            50,
            'scroll_duration',
            lambda v: event_bus.emit(Events.LIST_SCROLLING_DURATION_CHANGED, v),
            True,
        )

        self._onLyricsAnimationTypeChanged(
            self.lyrics_type_box.currentText().lower(), False
        )

    def _addLyricsSection(self):
        self.addSection(
            'setting_page.lyrics_title', 'setting_page.lyrics_title_desc', False
        )

        self.addNumberSetting(
            'setting_page.lyrics_spacing',
            'setting_page.lyrics_spacing_desc',
            0.5,
            10,
            0.05,
            'lyrics_line_spacing',
            advanced=False,
        )

    def _onLyricsAnimationTypeChanged(self, selected: str, reload: bool = True) -> None:
        for b in self.lyrics_physics_boxes:
            b.setVisible(selected == 'physics')
        for b in self.lyrics_scrolling_boxes:
            b.setVisible(selected == 'scrolling')
        if reload:
            self._filterSettings()

    def _addFftSection(self) -> None:
        self.addSection(
            'setting_page.fft',
            'setting_page.frequency_visualization_tuning_for_local_and_client_output',
            advanced=True,
        )

        self.enableFFT_box = self.addCheckSetting(
            'setting_page.frequency_graphics',
            'setting_page.enable_fft_driven_visual_effects',
            'enable_fft',
            self._sendFFTState,
            advanced=True,
        )
        self._ws_handler.onHandlerReceived.connect(
            lambda _handler: self._sendFFTState()
        )
        self._sendFFTState()

        self.addSpliter()

        self.addNumberSetting(
            'setting_page.fft_size',
            'setting_page.fft_size_desc',
            1024,
            32768,
            1024,
            'fft_size',
            lambda size: self.fftSizeChanged(size),
            advanced=True,
        )
        self.addNumberSetting(
            'setting_page.fft_buffer_seconds',
            'setting_page.fft_buffer_seconds_desc',
            0.1,
            60,
            0.1,
            'fft_buffer_seconds',
            lambda seconds: self.ctx.main_window.controller.setFFTBufferSeconds(
                seconds
            ),
            advanced=True,
        )
        self.addNumberSetting(
            'setting_page.fft_filtering_window_size',
            'setting_page.larger_value_means_more_smoothing',
            1,
            200,
            1,
            'fft_filtering_windowsize',
            advanced=True,
        )
        self.addNumberSetting(
            'setting_page.fft_smoothing_factor',
            'setting_page.larger_value_means_a_more_sudden_change',
            0.01,
            1.0,
            0.05,
            'fft_factor',
            advanced=True,
        )
        self.addNumberSetting(
            'setting_page.fft_min_frequency_hz',
            'setting_page.fft_min_frequency_hz_description',
            20,
            2000,
            10,
            'fft_min_frequency_hz',
            advanced=True,
        )
        self.addNumberSetting(
            'setting_page.fft_max_frequency_hz',
            'setting_page.fft_max_frequency_hz_description',
            1000,
            20000,
            100,
            'fft_max_frequency_hz',
            advanced=True,
        )
        self.addNumberSetting(
            'setting_page.southside_music_side_fft_multiple_factor',
            'setting_page.larger_value_means_more_intense_changing_only_on_southside_music_side',
            0,
            15.0,
            0.1,
            'cfft_multiple',
            advanced=True,
        )
        self.addNumberSetting(
            'setting_page.southside_client_side_fft_multiple_factor',
            'setting_page.larger_value_means_more_intense_changing_only_on_southside_client_side',
            0,
            15.0,
            0.5,
            'sfft_multiple',
            advanced=True,
        )

    def _addModelProxySection(self) -> None:
        self.model_proxy_section = self.addSection(
            'setting_page.model_proxy', 'setting_page.model_proxy_description'
        )
        card = self._createTransparentCard()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        controls = QHBoxLayout()
        self.model_proxy_mode = ComboBox()
        self.model_proxy_mode.addItems([
            tr('setting_page.proxy_auto'),
            'Shadowsocks · SOCKS5',
            'HTTP',
        ])
        saved = cfg.model_download_proxy
        self.model_proxy_mode.setCurrentIndex(
            0 if not saved else 2 if saved.startswith('http://') else 1
        )
        self.model_proxy_input = LineEdit()
        self.model_proxy_input.setPlaceholderText('127.0.0.1:1080')
        self.model_proxy_input.setText(
            saved.partition('://')[2] if saved else '127.0.0.1:1080'
        )
        self.model_proxy_test = PushButton()
        bindText(self.model_proxy_test, 'setting_page.proxy_test')
        controls.addWidget(self.model_proxy_mode)
        controls.addWidget(self.model_proxy_input, 1)
        controls.addWidget(self.model_proxy_test)
        layout.addLayout(controls)
        self.model_proxy_status = QLabel()
        self.model_proxy_status.setWordWrap(True)
        self.model_proxy_status.setTextFormat(Qt.TextFormat.PlainText)
        self.model_proxy_status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.model_proxy_status)
        self.addSeparateWidget(
            card,
            search_keys=(
                'setting_page.model_proxy',
                'setting_page.model_proxy_description',
                'setting_page.proxy_test',
            ),
        )
        self._testing_proxy = False
        self.model_proxy_input.setEnabled(bool(saved))
        bindText(
            self.model_proxy_status,
            'setting_page.proxy_manual_hint'
            if saved
            else 'setting_page.proxy_auto_hint',
        )
        self.model_proxy_mode.currentIndexChanged.connect(self._saveModelProxy)
        self.model_proxy_input.editingFinished.connect(self._saveModelProxy)
        self.model_proxy_test.clicked.connect(self._testModelProxy)

    def _saveModelProxy(self) -> bool:
        mode = self.model_proxy_mode.currentIndex()
        self.model_proxy_input.setEnabled(bool(mode))
        value = ''
        if mode:
            scheme = 'socks5h' if mode == 1 else 'http'
            try:
                value = proxyAddress(
                    f'{scheme}://{self.model_proxy_input.text().strip()}'
                )
            except ValueError:
                setBoundText(self.model_proxy_status, 'setting_page.proxy_invalid')
                self.model_proxy_section.refreshContentHeight()
                return False
        if value != cfg.model_download_proxy:
            cfg.model_download_proxy = value
            scheduleConfigSave()
        setBoundText(
            self.model_proxy_status,
            'setting_page.proxy_manual_hint'
            if mode
            else 'setting_page.proxy_auto_hint',
        )
        self.model_proxy_section.refreshContentHeight()
        return True

    def _refreshModelProxyControls(self) -> None:
        enabled = not (
            self._testing_proxy
            or self._onnx_runtime_installing
            or self._beat_installing
            or self._whisper_installing
        )
        self.model_proxy_mode.setEnabled(enabled)
        self.model_proxy_input.setEnabled(
            enabled and bool(self.model_proxy_mode.currentIndex())
        )
        self.model_proxy_test.setEnabled(enabled)

    def _testModelProxy(self) -> None:
        if not self._saveModelProxy():
            return
        self._testing_proxy = True
        self._refreshModelProxyControls()
        setBoundText(self.model_proxy_status, 'setting_page.proxy_testing')
        result = ''

        def check() -> None:
            nonlocal result
            result = checkModelNetwork()

        def display() -> None:
            self._testing_proxy = False
            self._refreshModelProxyControls()
            setBoundText(
                self.model_proxy_status, 'setting_page.proxy_result', result=result
            )
            self.model_proxy_section.refreshContentHeight()

        asyncTask(check, (), self, display)

    def _addOnnxRuntimeSection(self) -> None:
        self._onnx_runtime_installing = False
        self._onnx_runtime_install_error = ''
        self._onnx_runtime_hardware: OnnxRuntimeHardware | None = None
        self._onnx_runtime_ready = False
        self.onnx_runtime_section = self.addSection(
            'setting_page.onnx_runtime', 'setting_page.onnx_runtime_description'
        )
        self.onnx_runtime_card = self._createTransparentCard()
        layout = QVBoxLayout(self.onnx_runtime_card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)
        title = QLabel()
        bindText(title, 'setting_page.onnx_runtime_installation')
        title.setStyleSheet('font-weight: bold;')
        layout.addWidget(title)
        self.onnx_runtime_hardware_label = QLabel()
        self.onnx_runtime_hardware_label.setWordWrap(True)
        self.onnx_runtime_runtime_label = QLabel()
        self.onnx_runtime_runtime_label.setWordWrap(True)
        self.onnx_runtime_status_label = QLabel()
        self.onnx_runtime_status_label.setWordWrap(True)
        layout.addWidget(self.onnx_runtime_hardware_label)
        layout.addWidget(self.onnx_runtime_runtime_label)
        layout.addWidget(self.onnx_runtime_status_label)
        self._subtitle_labels.extend([
            self.onnx_runtime_hardware_label,
            self.onnx_runtime_runtime_label,
        ])
        self.onnx_runtime_panel = ModelInstallPanel(self.onnx_runtime_status_label)
        self.onnx_runtime_progress_bar = self.onnx_runtime_panel.bar
        layout.addWidget(self.onnx_runtime_panel)
        self.onnx_runtime_install_button = PushButton()
        layout.addWidget(
            self.onnx_runtime_install_button, 0, Qt.AlignmentFlag.AlignRight
        )
        self.addSeparateWidget(
            self.onnx_runtime_card,
            search_keys=(
                'setting_page.onnx_runtime_installation',
                'setting_page.onnx_runtime_description',
                'setting_page.onnx_runtime_hardware',
                'setting_page.onnx_runtime_runtime',
                'setting_page.onnx_runtime_install',
            ),
        )
        self._refreshOnnxRuntimeState()
        self.onnx_runtime_install_button.clicked.connect(self._installOnnxRuntime)
        self.onnxRuntimeInstallProgress.connect(
            self._onOnnxRuntimeInstallProgress, Qt.ConnectionType.QueuedConnection
        )
        self.onnxRuntimeInstallFinished.connect(
            self._onOnnxRuntimeInstallFinished, Qt.ConnectionType.QueuedConnection
        )
        self._loadOnnxRuntimeSetup()

    def _loadOnnxRuntimeSetup(self) -> None:
        result: dict[str, object] = {}

        def _detect() -> None:
            result['hardware'] = getOnnxRuntimeHardware()
            result['ready'] = isOnnxRuntimeReady()

        def _apply() -> None:
            hardware = result.get('hardware')
            if hardware is None:
                return
            self._onnx_runtime_hardware = hardware  # type: ignore[assignment]
            self._onnx_runtime_ready = bool(result.get('ready', False))
            self._refreshOnnxRuntimeState()

        asyncTask(_detect, (), self, _apply)

    def _refreshOnnxRuntimeState(self) -> None:
        if self._onnx_runtime_hardware is None:
            self.onnx_runtime_hardware_label.setText('Detecting audio hardware...')
            self.onnx_runtime_runtime_label.setText('')
            self.onnx_runtime_status_label.setText('')
            self.onnx_runtime_install_button.setEnabled(False)
            self.onnx_runtime_section.refreshContentHeight()
            return
        hardware = self._onnx_runtime_hardware
        ready = self._onnx_runtime_ready or isOnnxRuntimeReady()
        self._onnx_runtime_ready = ready
        setBoundText(
            self.onnx_runtime_hardware_label,
            'setting_page.onnx_runtime_hardware_value',
            description=hardware.description,
        )
        setBoundText(
            self.onnx_runtime_runtime_label,
            'setting_page.onnx_runtime_runtime_value',
            runtime=hardware.runtime_label,
        )
        self.onnx_runtime_install_button.setEnabled(
            not ready and not self._onnx_runtime_installing
        )
        if self._onnx_runtime_installing:
            button_key = 'setting_page.onnx_runtime_installing'
        elif self._onnx_runtime_install_error:
            button_key = 'setting_page.onnx_runtime_retry'
            setBoundText(
                self.onnx_runtime_status_label,
                'setting_page.onnx_runtime_install_failed',
                error=tr(self._onnx_runtime_install_error)
                .strip()
                .rpartition('\n')[2][:240],
            )
        elif ready:
            button_key = 'setting_page.onnx_runtime_installed'
            setBoundText(
                self.onnx_runtime_status_label,
                'setting_page.onnx_runtime_status_ready',
            )
        else:
            button_key = 'setting_page.onnx_runtime_install'
            setBoundText(
                self.onnx_runtime_status_label,
                'setting_page.onnx_runtime_status_required',
            )
        setBoundText(self.onnx_runtime_install_button, button_key)
        self.onnx_runtime_section.refreshContentHeight()

    def _installOnnxRuntime(self) -> None:
        if self._onnx_runtime_installing or isOnnxRuntimeReady():
            return
        if self.model_proxy_mode.isEnabled() and not self._saveModelProxy():
            InfoBar.warning(
                title=tr('setting_page.model_proxy'),
                content=tr('setting_page.proxy_invalid'),
                parent=self,
            )
            return
        self._onnx_runtime_installing = True
        self._refreshModelProxyControls()
        self._onnx_runtime_install_error = ''
        setBoundText(
            self.onnx_runtime_status_label,
            'setting_page.onnx_runtime_installing',
        )
        self.onnx_runtime_panel.start()
        self._refreshOnnxRuntimeState()

        def _progress(message: str, fraction: float) -> None:
            if shiboken6.isValid(self):
                self.onnxRuntimeInstallProgress.emit(message, fraction)

        def _install() -> None:
            error = ''
            try:
                installOnnxRuntime(_progress, self.onnx_runtime_panel.report)
            except Exception as e:
                self._logger.exception(e)
                error = str(e) or type(e).__name__
            if shiboken6.isValid(self):
                self.onnxRuntimeInstallFinished.emit(error)

        asyncTask(_install, (), self._mwindow)

    def _onOnnxRuntimeInstallProgress(self, message: str, fraction: float) -> None:
        if not self._onnx_runtime_installing:
            return
        fraction = max(0.0, min(1.0, fraction))
        key = {
            'Waiting for another installation': 'setting_page.install_waiting',
            'Downloading runtime installer': 'setting_page.onnx_runtime_progress_download',
            'Installing ONNX Runtime and ONNX ASR': 'setting_page.onnx_runtime_progress_install',
            'Checking ONNX Runtime': 'setting_page.onnx_runtime_progress_check',
            'ONNX Runtime is ready': 'setting_page.onnx_runtime_progress_ready',
        }.get(message)
        values: dict[str, str | int] = {'percent': round(fraction * 100)}
        if key is None:
            key = 'setting_page.onnx_runtime_progress'
            values['message'] = message
        setBoundText(self.onnx_runtime_status_label, key, **values)
        self.onnx_runtime_panel.stage(fraction)
        self.onnx_runtime_section.refreshContentHeight()

    def _onOnnxRuntimeInstallFinished(self, error: str) -> None:
        self._onnx_runtime_installing = False
        self._refreshModelProxyControls()
        self._onnx_runtime_install_error = error
        if error:
            self._refreshOnnxRuntimeState()
            self.onnx_runtime_panel.finish(self._onnx_runtime_install_error)
            return
        result: dict[str, bool] = {}

        def _check() -> None:
            result['ready'] = isOnnxRuntimeReady()

        def _apply() -> None:
            if result.get('ready', False):
                self._onnx_runtime_ready = True
            else:
                self._onnx_runtime_install_error = (
                    'setting_page.onnx_runtime_install_incomplete'
                )
            self._refreshOnnxRuntimeState()
            self.onnx_runtime_panel.finish(self._onnx_runtime_install_error)
            self._loadBeatThisSetup()

        asyncTask(_check, (), self, _apply)

    def _addWhisperSection(self) -> None:
        self._whisper_installing = False
        self._whisper_install_error = ''
        self._whisper_hardware: WhisperHardware | None = None
        self._whisper_ready: dict[str, bool] | None = None
        self.whisper_section = self.addSection(
            'setting_page.whisper', 'setting_page.whisper_description'
        )
        self.whisper_enabled_box = CheckBox()
        bindText(self.whisper_enabled_box, 'setting_page.whisper_enabled')
        self.addSetting(
            'setting_page.whisper_enabled',
            'setting_page.whisper_enabled_description',
            self.whisper_enabled_box,
        )

        self.whisper_card = self._createTransparentCard()
        layout = QVBoxLayout(self.whisper_card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)
        title = QLabel()
        bindText(title, 'setting_page.whisper_installation')
        title.setStyleSheet('font-weight: bold;')
        layout.addWidget(title)
        self.whisper_hardware_label = QLabel()
        self.whisper_hardware_label.setWordWrap(True)
        self.whisper_runtime_label = QLabel()
        self.whisper_runtime_label.setWordWrap(True)
        layout.addWidget(self.whisper_hardware_label)
        layout.addWidget(self.whisper_runtime_label)

        model_layout = QHBoxLayout()
        model_label = QLabel()
        bindText(model_label, 'setting_page.whisper_model')
        self.whisper_model_box = ComboBox()
        self._refreshWhisperModels()
        model_layout.addWidget(model_label)
        model_layout.addStretch(1)
        model_layout.addWidget(self.whisper_model_box)
        layout.addLayout(model_layout)
        self.whisper_model_info = QLabel()
        self.whisper_model_info.setWordWrap(True)
        self.whisper_status_label = QLabel()
        self.whisper_status_label.setWordWrap(True)
        layout.addWidget(self.whisper_model_info)
        layout.addWidget(self.whisper_status_label)
        self._subtitle_labels.extend([
            self.whisper_hardware_label,
            self.whisper_runtime_label,
            self.whisper_model_info,
        ])
        self.whisper_panel = ModelInstallPanel(self.whisper_status_label)
        self.whisper_progress_bar = self.whisper_panel.bar
        layout.addWidget(self.whisper_panel)
        self.whisper_install_button = PushButton()
        layout.addWidget(self.whisper_install_button, 0, Qt.AlignmentFlag.AlignRight)
        self.addSeparateWidget(
            self.whisper_card,
            search_keys=(
                'setting_page.whisper_installation',
                'setting_page.whisper_enabled_description',
                'setting_page.whisper_hardware',
                'setting_page.whisper_runtime',
                'setting_page.whisper_model',
                'setting_page.whisper_install',
                *(model.name for model in WHISPER_MODELS),
                *(model.label for model in WHISPER_MODELS),
            ),
        )
        self._refreshWhisperState()
        self.whisper_enabled_box.toggled.connect(self._onWhisperEnabledChanged)
        self.whisper_model_box.currentIndexChanged.connect(self._onWhisperModelChanged)
        self.whisper_install_button.clicked.connect(self._installWhisper)
        self.whisperInstallProgress.connect(
            self._onWhisperInstallProgress, Qt.ConnectionType.QueuedConnection
        )
        self.whisperInstallFinished.connect(
            self._onWhisperInstallFinished, Qt.ConnectionType.QueuedConnection
        )
        self._loadWhisperSetup()

    def _loadWhisperSetup(self) -> None:
        result: dict[str, object] = {}

        def _detect() -> None:
            hardware = getWhisperHardware()
            ready = {model.name: isWhisperReady(model.name) for model in WHISPER_MODELS}
            result['hardware'] = hardware
            result['ready'] = ready

        def _apply() -> None:
            hardware = result.get('hardware')
            ready = result.get('ready')
            if hardware is None or not isinstance(ready, dict):
                return
            self._whisper_hardware = hardware  # type: ignore[assignment]
            self._whisper_ready = {
                str(name): bool(value) for name, value in ready.items()
            }
            model = getWhisperModel(cfg.whisper_model)
            if cfg.whisper_enabled and not self._whisper_ready.get(model.name, False):
                cfg.whisper_enabled = False
                scheduleConfigSave()
                if self.ctx.playing_manager is not None:
                    self.ctx.playing_manager.updateWhisperLyrics()
            self._refreshWhisperModels()
            self._refreshWhisperState()

        asyncTask(_detect, (), self, _apply)

    def _refreshWhisperModels(self) -> None:
        self.whisper_model_box.blockSignals(True)
        self.whisper_model_box.clear()
        if self._whisper_hardware is None:
            recommended_name = cfg.whisper_model
            if recommended_name == 'auto':
                recommended_name = 'base'
            recommended_model = next(
                (model for model in WHISPER_MODELS if model.name == recommended_name),
                WHISPER_MODELS[1],
            )
        else:
            recommended_model = getWhisperModel('auto')
        label = tr('setting_page.whisper_model_auto', model=recommended_model.label)
        ready_map = self._whisper_ready or {}
        if ready_map.get(recommended_model.name, False):
            label = tr('setting_page.whisper_model_installed', model=label)
        self.whisper_model_box.addItem(label, userData='auto')
        for model in WHISPER_MODELS:
            label = (
                tr('setting_page.whisper_model_installed', model=model.label)
                if ready_map.get(model.name, False)
                else model.label
            )
            self.whisper_model_box.addItem(label, userData=model.name)
        self.whisper_model_box.setCurrentIndex(
            max(0, self.whisper_model_box.findData(cfg.whisper_model))
        )
        self.whisper_model_box.blockSignals(False)

    def _refreshWhisperState(self) -> None:
        if self._whisper_hardware is None:
            self.whisper_hardware_label.setText('Detecting audio hardware...')
            self.whisper_runtime_label.setText('')
            self.whisper_model_info.setText('')
            self.whisper_status_label.setText('')
            self.whisper_enabled_box.blockSignals(True)
            self.whisper_enabled_box.setChecked(False)
            self.whisper_enabled_box.blockSignals(False)
            self.whisper_enabled_box.setEnabled(False)
            self.whisper_model_box.setEnabled(False)
            self.whisper_install_button.setEnabled(False)
            self.whisper_section.refreshContentHeight()
            return
        model = getWhisperModel(cfg.whisper_model)
        ready = (self._whisper_ready or {}).get(model.name, False)
        setBoundText(
            self.whisper_hardware_label,
            'setting_page.whisper_hardware_value',
            description=self._whisper_hardware.description,
        )
        setBoundText(
            self.whisper_runtime_label,
            'setting_page.whisper_runtime_value',
            runtime=self._whisper_hardware.runtime_label,
        )
        setBoundText(
            self.whisper_model_info,
            'setting_page.whisper_model_size',
            model=model.label,
            size=model.size_mb,
            ram=model.ram_gb,
        )
        self.whisper_enabled_box.blockSignals(True)
        self.whisper_enabled_box.setChecked(cfg.whisper_enabled and ready)
        self.whisper_enabled_box.blockSignals(False)
        self.whisper_enabled_box.setEnabled(ready and not self._whisper_installing)
        self.whisper_enabled_box.setToolTip(
            tr('setting_page.whisper_enabled_description')
            if not ready or self._whisper_installing
            else ''
        )
        self.whisper_model_box.setEnabled(not self._whisper_installing)
        self.whisper_install_button.setEnabled(
            not ready and not self._whisper_installing
        )
        if self._whisper_installing:
            button_key = 'setting_page.whisper_installing'
        elif self._whisper_install_error:
            button_key = 'setting_page.whisper_retry'
            setBoundText(
                self.whisper_status_label,
                'setting_page.whisper_install_failed',
                error=tr(self._whisper_install_error).strip().rpartition('\n')[2][:240],
            )
        elif ready:
            button_key = 'setting_page.whisper_installed'
            setBoundText(self.whisper_status_label, 'setting_page.whisper_ready')
        else:
            button_key = 'setting_page.whisper_install'
            setBoundText(
                self.whisper_status_label, 'setting_page.whisper_install_required'
            )
        setBoundText(self.whisper_install_button, button_key)
        self.whisper_section.refreshContentHeight()

    def _onWhisperEnabledChanged(self, enabled: bool) -> None:
        model = getWhisperModel(cfg.whisper_model)
        cfg.whisper_enabled = enabled and (self._whisper_ready or {}).get(
            model.name, False
        )
        self._refreshWhisperState()
        scheduleConfigSave()
        self.ctx.playing_manager.updateWhisperLyrics()

    def _onWhisperModelChanged(self, _index: int) -> None:
        cfg.whisper_model = str(self.whisper_model_box.currentData())
        model = getWhisperModel(cfg.whisper_model)
        cfg.whisper_enabled = cfg.whisper_enabled and (self._whisper_ready or {}).get(
            model.name, False
        )
        self._whisper_install_error = ''
        self.whisper_panel.hide()
        self.whisper_progress_bar.hide()
        self._refreshWhisperState()
        scheduleConfigSave()
        self.ctx.playing_manager.updateWhisperLyrics()

    def _installWhisper(self) -> None:
        model = getWhisperModel(cfg.whisper_model)
        if self._whisper_installing or (self._whisper_ready or {}).get(
            model.name, False
        ):
            return
        model_name = model.name
        if self.model_proxy_mode.isEnabled() and not self._saveModelProxy():
            InfoBar.warning(
                title=tr('setting_page.model_proxy'),
                content=tr('setting_page.proxy_invalid'),
                parent=self,
            )
            return
        self._whisper_installing = True
        self._refreshModelProxyControls()
        self._whisper_install_error = ''
        setBoundText(self.whisper_status_label, 'setting_page.whisper_installing')
        self.whisper_panel.start()
        self._refreshWhisperState()

        def _progress(message: str, fraction: float) -> None:
            if shiboken6.isValid(self):
                self.whisperInstallProgress.emit(message, fraction)

        def _install() -> None:
            error = ''
            try:
                installWhisper(model_name, _progress, self.whisper_panel.report)
            except Exception as e:
                self._logger.exception(e)
                error = str(e) or type(e).__name__
            if shiboken6.isValid(self):
                self.whisperInstallFinished.emit(error)

        asyncTask(_install, (), self._mwindow)

    def _onWhisperInstallProgress(self, message: str, fraction: float) -> None:
        if not self._whisper_installing:
            return
        fraction = max(0.0, min(1.0, fraction))
        key = {
            'Waiting for another installation': 'setting_page.install_waiting',
            'Downloading runtime installer': 'setting_page.whisper_progress_runtime_download',
            'Installing ONNX Runtime and Whisper dependencies': 'setting_page.whisper_progress_dependencies',
            'Installing ONNX Runtime and ONNX ASR': 'setting_page.whisper_progress_dependencies',
            'Checking local runtime': 'setting_page.whisper_progress_runtime_check',
            'Checking ONNX Runtime': 'setting_page.whisper_progress_runtime_check',
            'ONNX Runtime is ready': 'setting_page.whisper_progress_runtime_ready',
            'Checking Whisper model': 'setting_page.whisper_progress_model_check',
            'Whisper is ready': 'setting_page.whisper_progress_ready',
        }.get(message)
        values: dict[str, str | int] = {'percent': round(fraction * 100)}
        if message.startswith('Downloading Whisper '):
            model, separator, filename = message.removeprefix(
                'Downloading Whisper '
            ).partition(': ')
            values['model'] = model
            if separator:
                key = 'setting_page.whisper_progress_model_file'
                values['filename'] = filename
            else:
                key = 'setting_page.whisper_progress_model_download'
        elif key is None:
            key = 'setting_page.whisper_progress'
            values['message'] = message
        setBoundText(self.whisper_status_label, key, **values)
        self.whisper_panel.stage(fraction)
        self.whisper_section.refreshContentHeight()

    def _onWhisperInstallFinished(self, error: str) -> None:
        self._whisper_installing = False
        self._refreshModelProxyControls()
        self._whisper_install_error = error
        if error:
            self._refreshWhisperState()
            self.whisper_panel.finish(self._whisper_install_error)
            return
        model = getWhisperModel(cfg.whisper_model)
        result: dict[str, bool] = {}

        def _check() -> None:
            result['ready'] = isWhisperReady(model.name)

        def _apply() -> None:
            if result.get('ready', False):
                if self._whisper_ready is None:
                    self._whisper_ready = {}
                self._whisper_ready[model.name] = True
                self._refreshWhisperModels()
            else:
                self._whisper_install_error = 'setting_page.whisper_install_incomplete'
            self._refreshWhisperState()
            self.whisper_panel.finish(self._whisper_install_error)

        asyncTask(_check, (), self, _apply)

    def _beatThisModelTitle(self, model: BeatThisModelSpec) -> str:
        return tr(f'setting_page.beat_this_model_{model.name}')

    def _addBeatSection(self) -> None:
        self._beat_installing = False
        self._beat_install_error = ''
        self._beat_hardware: OnnxRuntimeHardware | None = None
        self._beat_ready: dict[str, bool] | None = None
        self.beat_section = self.addSection(
            'setting_page.beat', 'setting_page.beat_description', advanced=True
        )
        self.beat_enabled_box = CheckBox()
        bindText(self.beat_enabled_box, 'setting_page.beat_detection')
        self.addSetting(
            'setting_page.beat_detection',
            'setting_page.beat_detection_description',
            self.beat_enabled_box,
            advanced=True,
        )

        self.beat_this_card = self._createTransparentCard()
        layout = QVBoxLayout(self.beat_this_card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)
        title = QLabel()
        bindText(title, 'setting_page.beat_this_installation')
        title.setStyleSheet('font-weight: bold;')
        layout.addWidget(title)
        self.beat_this_hardware_label = QLabel()
        self.beat_this_hardware_label.setWordWrap(True)
        self.beat_this_runtime_label = QLabel()
        self.beat_this_runtime_label.setWordWrap(True)
        layout.addWidget(self.beat_this_hardware_label)
        layout.addWidget(self.beat_this_runtime_label)

        model_layout = QHBoxLayout()
        model_label = QLabel()
        bindText(model_label, 'setting_page.beat_this_model')
        self.beat_this_model_box = ComboBox()
        self._refreshBeatThisModels()
        model_layout.addWidget(model_label)
        model_layout.addStretch(1)
        model_layout.addWidget(self.beat_this_model_box)
        layout.addLayout(model_layout)
        self.beat_this_model_info = QLabel()
        self.beat_this_model_info.setWordWrap(True)
        self.beat_this_status_label = QLabel()
        self.beat_this_status_label.setWordWrap(True)
        layout.addWidget(self.beat_this_model_info)
        layout.addWidget(self.beat_this_status_label)
        self._subtitle_labels.extend([
            self.beat_this_hardware_label,
            self.beat_this_runtime_label,
            self.beat_this_model_info,
        ])
        self.beat_this_panel = ModelInstallPanel(self.beat_this_status_label)
        self.beat_this_progress_bar = self.beat_this_panel.bar
        layout.addWidget(self.beat_this_panel)
        self.beat_this_install_button = PushButton()
        layout.addWidget(self.beat_this_install_button, 0, Qt.AlignmentFlag.AlignRight)
        self.addSeparateWidget(
            self.beat_this_card,
            advanced=True,
            search_keys=(
                'setting_page.beat_this_installation',
                'setting_page.beat_detection_description',
                'setting_page.beat_this_hardware',
                'setting_page.beat_this_runtime',
                'setting_page.beat_this_model',
                'setting_page.beat_this_install',
                *(model.name for model in BEAT_THIS_MODELS),
                *(
                    tr(f'setting_page.beat_this_model_{model.name}')
                    for model in BEAT_THIS_MODELS
                ),
            ),
        )
        self._refreshBeatThisState()
        self.beat_enabled_box.toggled.connect(self._onBeatDetectionToggled)
        self.beat_this_model_box.currentIndexChanged.connect(
            self._onBeatThisModelChanged
        )
        self.beat_this_install_button.clicked.connect(self._installBeatThis)
        self.beatThisInstallProgress.connect(
            self._onBeatThisInstallProgress, Qt.ConnectionType.QueuedConnection
        )
        self.beatThisInstallFinished.connect(
            self._onBeatThisInstallFinished, Qt.ConnectionType.QueuedConnection
        )
        self._loadBeatThisSetup()

    def _loadBeatThisSetup(self) -> None:
        result: dict[str, object] = {}

        def _detect() -> None:
            hardware = getOnnxRuntimeHardware()
            ready = {
                model.name: isBeatThisReady(model.name) for model in BEAT_THIS_MODELS
            }
            result['hardware'] = hardware
            result['ready'] = ready

        def _apply() -> None:
            hardware = result.get('hardware')
            ready = result.get('ready')
            if hardware is None or not isinstance(ready, dict):
                return
            self._beat_hardware = hardware  # type: ignore[assignment]
            self._beat_ready = {str(name): bool(value) for name, value in ready.items()}
            self._refreshBeatThisModels()
            self._refreshBeatThisState()

        asyncTask(_detect, (), self, _apply)

    def _refreshBeatThisModels(self) -> None:
        if not hasattr(self, 'beat_this_model_box'):
            return
        self.beat_this_model_box.blockSignals(True)
        self.beat_this_model_box.clear()
        if self._beat_hardware is None:
            selected = cfg.beat_this_model
            recommended_model = next(
                (model for model in BEAT_THIS_MODELS if model.name == selected),
                None,
            )
            if recommended_model is None:
                recommended_model = BEAT_THIS_MODELS[0]
        else:
            recommended_model = getBeatThisModel('auto')
        label = tr(
            'setting_page.beat_this_model_auto',
            model=self._beatThisModelTitle(recommended_model),
        )
        ready_map = self._beat_ready or {}
        if ready_map.get(recommended_model.name, False):
            label = tr('setting_page.beat_this_model_installed', model=label)
        self.beat_this_model_box.addItem(label, userData='auto')
        for model in BEAT_THIS_MODELS:
            label = self._beatThisModelTitle(model)
            if ready_map.get(model.name, False):
                label = tr('setting_page.beat_this_model_installed', model=label)
            self.beat_this_model_box.addItem(label, userData=model.name)
        self.beat_this_model_box.setCurrentIndex(
            max(0, self.beat_this_model_box.findData(cfg.beat_this_model))
        )
        self.beat_this_model_box.blockSignals(False)

    def _refreshBeatThisState(self) -> None:
        if not hasattr(self, 'beat_this_hardware_label'):
            return
        if self._beat_hardware is None:
            self.beat_this_hardware_label.setText('Detecting audio hardware...')
            self.beat_this_runtime_label.setText('')
            self.beat_this_model_info.setText('')
            self.beat_this_status_label.setText('')
            self.beat_enabled_box.blockSignals(True)
            self.beat_enabled_box.setChecked(False)
            self.beat_enabled_box.blockSignals(False)
            self.beat_enabled_box.setEnabled(False)
            self.beat_this_model_box.setEnabled(False)
            self.beat_this_install_button.setEnabled(False)
            self.beat_section.refreshContentHeight()
            return
        model = getBeatThisModel(cfg.beat_this_model)
        ready = (self._beat_ready or {}).get(model.name, False)
        hardware = self._beat_hardware
        setBoundText(
            self.beat_this_hardware_label,
            'setting_page.beat_this_hardware_value',
            description=hardware.description,
        )
        setBoundText(
            self.beat_this_runtime_label,
            'setting_page.beat_this_runtime_value',
            runtime=hardware.runtime_label,
        )
        setBoundText(
            self.beat_this_model_info,
            'setting_page.beat_this_model_info',
            model=self._beatThisModelTitle(model),
            size=model.size_mb,
            ram=model.ram_gb,
            speed=tr(f'setting_page.beat_this_speed_{model.speed}'),
            quality=tr(f'setting_page.beat_this_quality_{model.quality}'),
        )
        self.beat_enabled_box.blockSignals(True)
        self.beat_enabled_box.setChecked(cfg.beat_detection_enabled and ready)
        self.beat_enabled_box.blockSignals(False)
        self.beat_enabled_box.setEnabled(ready and not self._beat_installing)
        self.beat_enabled_box.setToolTip(
            tr('setting_page.beat_detection_description')
            if not ready or self._beat_installing
            else ''
        )
        self.beat_this_model_box.setEnabled(not self._beat_installing)
        self.beat_this_install_button.setEnabled(
            not ready and not self._beat_installing
        )
        if self._beat_installing:
            button_key = 'setting_page.beat_this_installing'
        elif self._beat_install_error:
            button_key = 'setting_page.beat_this_retry'
            setBoundText(
                self.beat_this_status_label,
                'setting_page.beat_this_install_failed',
                error=tr(self._beat_install_error).strip().rpartition('\n')[2][:240],
            )
        elif ready:
            button_key = 'setting_page.beat_this_installed'
            setBoundText(self.beat_this_status_label, 'setting_page.beat_this_ready')
        else:
            button_key = 'setting_page.beat_this_install'
            setBoundText(
                self.beat_this_status_label,
                'setting_page.beat_this_install_required',
            )
        setBoundText(self.beat_this_install_button, button_key)
        self.beat_section.refreshContentHeight()

    def _onBeatDetectionToggled(self, enabled: bool) -> None:
        cfg.beat_detection_enabled = enabled
        self._refreshBeatThisState()
        scheduleConfigSave()
        if self.ctx.playing_manager is not None:
            self.ctx.playing_manager.updateBeatThis()

    def _addBeatEffectsSection(self) -> None:
        self.beat_effects_section = self.addSection(
            'setting_page.beat_effects',
            'setting_page.beat_effects_description',
            advanced=True,
        )
        self.beat_bg_flash_box = CheckBox()
        bindText(self.beat_bg_flash_box, 'setting_page.beat_effect_bg_flash')
        self.beat_bg_flash_box.setChecked(cfg.beat_effect_bg_flash_enabled)
        self.addSetting(
            'setting_page.beat_effect_bg_flash',
            'setting_page.beat_effect_bg_flash_description',
            self.beat_bg_flash_box,
            advanced=True,
        )
        self.beat_bg_flash_intensity_card = self.addNumberSetting(
            'setting_page.beat_effect_bg_flash_intensity',
            'setting_page.beat_effect_bg_flash_intensity_description',
            0,
            1,
            0.05,
            'beat_effect_bg_flash_intensity',
            self._onBeatEffectChanged,
            advanced=True,
        )
        self.beat_bg_flash_intensity_card.setEnabled(cfg.beat_effect_bg_flash_enabled)
        self.beat_bg_flash_box.toggled.connect(self._onBeatBgFlashToggled)
        self.beat_wave_box = self.addCheckSetting(
            'setting_page.beat_effect_wave',
            'setting_page.beat_effect_wave_description',
            'beat_effect_wave_enabled',
            advanced=True,
        )
        self.beat_wave_intensity_card = self.addNumberSetting(
            'setting_page.beat_effect_wave_intensity',
            'setting_page.beat_effect_wave_intensity_description',
            0,
            1,
            0.05,
            'beat_effect_wave_intensity',
            self._onBeatEffectChanged,
            advanced=True,
        )
        self.beat_wave_bounce_card = self.addNumberSetting(
            'setting_page.beat_effect_wave_bounce',
            'setting_page.beat_effect_wave_bounce_description',
            0,
            1,
            0.05,
            'beat_effect_wave_bounce',
            self._onBeatEffectChanged,
            advanced=True,
        )
        self.beat_wave_stiffness_card = self.addNumberSetting(
            'setting_page.beat_effect_wave_stiffness',
            'setting_page.beat_effect_wave_stiffness_description',
            0.25,
            2,
            0.05,
            'beat_effect_wave_stiffness',
            self._onBeatEffectChanged,
            advanced=True,
        )
        for card in (
            self.beat_wave_intensity_card,
            self.beat_wave_bounce_card,
            self.beat_wave_stiffness_card,
        ):
            card.setEnabled(cfg.beat_effect_wave_enabled)
            self.beat_wave_box.toggled.connect(card.setEnabled)
        self.beat_wave_box.checkStateChanged.connect(self._onBeatEffectChanged)

    def _onBeatBgFlashToggled(self, enabled: bool) -> None:
        cfg.beat_effect_bg_flash_enabled = enabled
        self.beat_bg_flash_intensity_card.setEnabled(enabled)
        self._onBeatEffectChanged()

    def _onBeatEffectChanged(self, *_args: object) -> None:
        scheduleConfigSave()
        if getattr(self.ctx, 'main_window', None) is not None:
            event_bus.emit(Events.BACKGROUND_RATIO_CHANGED)

    def _onBeatThisModelChanged(self, _index: int) -> None:
        cfg.beat_this_model = str(self.beat_this_model_box.currentData())
        self._beat_install_error = ''
        self.beat_this_panel.hide()
        self.beat_this_progress_bar.hide()
        self._refreshBeatThisState()
        scheduleConfigSave()
        if self.ctx.playing_manager is not None:
            self.ctx.playing_manager.updateBeatThis()

    def _installBeatThis(self) -> None:
        model = getBeatThisModel(cfg.beat_this_model)
        if self._beat_installing or (self._beat_ready or {}).get(model.name, False):
            return
        model_name = model.name
        if self.model_proxy_mode.isEnabled() and not self._saveModelProxy():
            InfoBar.warning(
                title=tr('setting_page.model_proxy'),
                content=tr('setting_page.proxy_invalid'),
                parent=self,
            )
            return
        self._beat_installing = True
        self._refreshModelProxyControls()
        self._beat_install_error = ''
        setBoundText(self.beat_this_status_label, 'setting_page.beat_this_installing')
        self.beat_this_panel.start()
        self._refreshBeatThisState()

        def _progress(message: str, fraction: float) -> None:
            if shiboken6.isValid(self):
                self.beatThisInstallProgress.emit(message, fraction)

        def _install() -> None:
            error = ''
            try:
                installBeatThis(model_name, _progress, self.beat_this_panel.report)
            except Exception as e:
                self._logger.exception(e)
                error = str(e) or type(e).__name__
            if shiboken6.isValid(self):
                self.beatThisInstallFinished.emit(error)

        asyncTask(_install, (), self._mwindow)

    def _onBeatThisInstallProgress(self, message: str, fraction: float) -> None:
        if not self._beat_installing:
            return
        fraction = max(0.0, min(1.0, fraction))
        key = {
            'Waiting for another installation': 'setting_page.install_waiting',
            'Downloading runtime installer': 'setting_page.onnx_runtime_progress_download',
            'Installing ONNX Runtime and ONNX ASR': 'setting_page.onnx_runtime_progress_install',
            'Checking ONNX Runtime': 'setting_page.onnx_runtime_progress_check',
            'ONNX Runtime is ready': 'setting_page.onnx_runtime_progress_ready',
            'Downloading Beat This model': 'setting_page.beat_this_progress_model_download',
            'Checking Beat This model': 'setting_page.beat_this_progress_model_check',
            'Beat This is ready': 'setting_page.beat_this_progress_ready',
        }.get(message)
        values: dict[str, str | int] = {'percent': round(fraction * 100)}
        if key is None:
            key = 'setting_page.beat_this_progress'
            values['message'] = message
        setBoundText(self.beat_this_status_label, key, **values)
        self.beat_this_panel.stage(fraction)
        self.beat_section.refreshContentHeight()

    def _onBeatThisInstallFinished(self, error: str) -> None:
        self._beat_installing = False
        self._refreshModelProxyControls()
        self._beat_install_error = error
        if error:
            self._refreshBeatThisState()
            self.beat_this_panel.finish(self._beat_install_error)
            return
        model = getBeatThisModel(cfg.beat_this_model)
        result: dict[str, bool] = {}

        def _check() -> None:
            result['ready'] = isBeatThisReady(model.name)

        def _apply() -> None:
            if result.get('ready', False):
                if self._beat_ready is None:
                    self._beat_ready = {}
                self._beat_ready[model.name] = True
                self._refreshBeatThisModels()
            else:
                self._beat_install_error = 'setting_page.beat_this_install_incomplete'
            self._refreshOnnxRuntimeState()
            self._refreshBeatThisState()
            self.beat_this_panel.finish(self._beat_install_error)
            if self.ctx.playing_manager is not None:
                self.ctx.playing_manager.updateBeatThis()

        asyncTask(_check, (), self, _apply)

    def _addLlmSection(self) -> None:
        self.addSection(
            'setting_page.llm',
            'setting_page.llm_provider_model_and_authentication',
            advanced=True,
        )
        self.llm_section = self._current_section

        self.llm_provider_form: QWidget | None = None
        self.llm_editing_provider_name = ''
        self.llm_fetched_models: list[str] = []
        self.llm_provider_list_widget = QWidget()
        self.llm_provider_list_layout = QVBoxLayout()
        self.llm_provider_list_layout.setContentsMargins(0, 0, 0, 0)
        self.llm_provider_list_layout.setSpacing(6)
        self.llm_provider_list_widget.setLayout(self.llm_provider_list_layout)
        self._refreshLlmProvidersView()
        self.addSeparateWidget(
            self.llm_provider_list_widget,
            advanced=True,
            search_keys=(
                'setting_page.llm_provider_model_and_authentication',
                'setting_page.add_provider',
                'setting_page.provider_name',
                'setting_page.api_format',
                'setting_page.llm_api_key',
                'setting_page.llm_base_url',
                'setting_page.add_model_mapping',
                'setting_page.fetch_models',
                'setting_page.model_id',
                'setting_page.display_name',
                '1m context',
            ),
        )

    def _addConnectionSection(self) -> None:
        self.addSection(
            'setting_page.connection',
            'setting_page.southside_client_websocket_status_and_controls',
            advanced=True,
        )

        self.southsideclient_status_label = SubtitleLabel()
        self.addSeparateWidget(
            self.southsideclient_status_label,
            advanced=True,
            search_keys=('setting_page.connection',),
        )

        self.sent_label = NumberViewer(self.ctx)
        self.received_label = NumberViewer(self.ctx)
        self.latency_label = NumberViewer(self.ctx)

        self.status_widget = QWidget()
        status_layout = QHBoxLayout()
        status_layout.setSpacing(8)
        for key, viewer, unit in (
            ('setting_page.sent_size', self.sent_label, 'MB'),
            ('setting_page.received_size', self.received_label, 'KB'),
            ('setting_page.latency', self.latency_label, 'ms'),
        ):
            prefix_label = QLabel('')
            bindText(prefix_label, key)
            status_layout.addWidget(prefix_label)
            status_layout.addWidget(viewer)
            status_layout.addWidget(QLabel(unit))
            status_layout.addSpacerItem(
                QSpacerItem(
                    0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
                )
            )
        self.status_widget.setLayout(status_layout)
        self.addSeparateWidget(
            self.status_widget,
            advanced=True,
            search_keys=(
                'setting_page.sent_size',
                'setting_page.received_size',
                'setting_page.latency',
            ),
        )

        event_bus.subscribe(Events.TICK_200MS, self._updateWsStatuses)

        self.disconnect_btn = TransparentPushButton('')
        bindText(self.disconnect_btn, 'setting_page.disconnect')
        bindIcon(self.disconnect_btn, 'disc')
        self.disconnect_btn.clicked.connect(self.disconnectFromSouthsideClient)
        self.disconnect_btn.setEnabled(False)
        self.connect_btn = TransparentPushButton('')
        bindText(self.connect_btn, 'setting_page.try_connect')
        bindIcon(self.connect_btn, 'cnnt')
        self.connect_btn.clicked.connect(self.connectToSouthsideClient)
        self.connect_btn.setEnabled(False)
        connection_buttons = QWidget()
        connection_layout = QHBoxLayout()
        connection_layout.setContentsMargins(0, 0, 0, 0)
        connection_layout.addWidget(self.disconnect_btn)
        connection_layout.addWidget(self.connect_btn)
        connection_layout.addStretch(1)
        connection_buttons.setLayout(connection_layout)
        self.addSeparateWidget(
            connection_buttons,
            advanced=True,
            search_keys=('setting_page.disconnect', 'setting_page.try_connect'),
        )
        self._refreshConnectionStatus()

        self.addSpliter()

        self.addNumberSetting(
            'setting_page.ws_lyrics_interval_title',
            'setting_page.ws_lyrics_interval_desc',
            0.005,
            1,
            0.005,
            'ws_lyrics_interval',
        )
        self.addNumberSetting(
            'setting_page.ws_fft_interval_title',
            'setting_page.ws_fft_interval_desc',
            0.005,
            1,
            0.005,
            'ws_fft_interval',
        )
        self.addInfoBlock('setting_page.notice', 'setting_page.ws_interval_tip')

    def _updateWsStatuses(self) -> None:
        self.sent_label.setText(f'{self.ctx.ws_handler.sent:.2f}')
        self.received_label.setText(f'{self.ctx.ws_handler.received:.2f}')
        self.latency_label.setText(f'{self.ctx.ws_handler.ping:.2f}')

    def deviceChanged(self, idx: int):
        try:
            device = getAudioDevices()[idx]
            self._player.setOutputDevice(device)
            if self._mwindow:
                InfoBar.success(
                    tr('setting_page.device_changed'),
                    tr(
                        'setting_page.changed_output_device_to_device',
                        device=device.display_name,
                    ),
                    duration=3000,
                    parent=self._mwindow,
                )
            cfg.output_device_index = idx
        except Exception:
            pass

    def onLoudnessSet(self) -> None:
        self.ctx.playing_manager.refreshLoudnessGain()

    def _onAdvancedSettingsChanged(self, *args: object) -> None:
        cfg.show_advanced_settings = self.advanced_settings_box.isChecked()
        scheduleConfigSave()
        self._applyAdvancedSettingsVisibility()

    def _sendFFTState(self) -> None:
        self._ws_handler.sendJson(
            {'option': 'enable_fft' if cfg.enable_fft else 'disable_fft'},
            coalesce_key='fft_state',
        )

    def fftSizeChanged(self, size: float | int) -> None:
        fft_size = int(size)
        player = self.ctx.playing_manager._player
        if player is not None:
            player.fft_size = fft_size

    def _easyTextKey(self, key: str) -> str:
        easy_key = f'{key}_easy'
        if not cfg.show_advanced_settings and hasTranslation(easy_key):
            return easy_key
        return key

    def _bindSettingText(self, widget: QWidget, key: str, easy: bool) -> None:
        setattr(widget, '_easy_setting_key', key)
        setattr(widget, '_easy_setting_enabled', easy)
        setBoundText(widget, self._easyTextKey(key) if easy else key)

    def _refreshEasySettingTexts(self) -> None:
        for widget in self._easy_text_widgets:
            key = getattr(widget, '_easy_setting_key', '')
            easy = bool(getattr(widget, '_easy_setting_enabled', False))
            if not key:
                continue
            setBoundText(widget, self._easyTextKey(key) if easy else key)

    def _trackAdvancedWidget(self, widget: QWidget, advanced: bool) -> None:
        if advanced:
            self._advanced_widgets.append(widget)

    def _applyAdvancedSettingsVisibility(self) -> None:
        self._refreshEasySettingTexts()
        self._filterSettings()

    def _filterSettings(self, text: str | None = None) -> None:
        terms = self.search_input.text().casefold().split()
        has_results = False
        for widget, section, keys in self._search_widgets:
            visible = cfg.show_advanced_settings or (
                widget not in self._advanced_widgets
                and section not in self._advanced_widgets
            )
            if widget in self.lyrics_physics_boxes:
                visible = visible and cfg.lyrics_animation_type == 'physics'
            if widget in self.lyrics_scrolling_boxes:
                visible = visible and cfg.lyrics_animation_type == 'scrolling'
            if widget is self.status_widget:
                visible = visible and self._ws_connected
            if widget is self.font_panel:
                visible = visible and self.font_button.isChecked()
            if terms:
                context_keys = keys
                if section is not None:
                    context_keys += (section.title,)
                    group = section.parentWidget()
                    if group is not None:
                        context_keys += (group.objectName(),)
                search_text = ' '.join(
                    f'{tr(key)} {tr(self._easyTextKey(key))}' for key in context_keys
                ).casefold()
                visible = (
                    visible
                    and bool(keys)
                    and all(term in search_text for term in terms)
                )
            widget.setVisible(visible)
            has_results = has_results or (visible and bool(keys))
        for section in self._sections:
            section.setVisible(
                any(
                    not widget.isHidden() and not isinstance(widget, SectionSeparator)
                    for widget, owner, _keys in self._search_widgets
                    if owner is section
                )
            )
            section.setSearching(bool(terms))
        for group in self._groups:
            layout = cast(QVBoxLayout, group.layout())
            group.setVisible(
                any(
                    not widget.isHidden()
                    for i in range(1, layout.count())
                    if (item := layout.itemAt(i)) and (widget := item.widget())
                )
            )
        self.no_results_label.setVisible(bool(terms) and not has_results)
        self.reloadAllLayouts()
        if text is not None:
            self.scroller.delegate.vScrollBar.animating_objs.clear()
            self.scroller.verticalScrollBar().setValue(0)

    def reloadAllLayouts(self) -> None:
        for section in self._sections:
            section.refreshContentHeight()
        self.options_layout.invalidate()
        self.options_layout.activate()
        self.options_widget.adjustSize()
        self.options_widget.updateGeometry()
        self.scroller.widget().updateGeometry()

    def addNumberSetting(
        self,
        title: str,
        description: str,
        min: float | int,
        max_v: float | int,
        step: float | int,
        configurationName: str,
        onChanged: Callable[[float], None] | None = None,
        advanced: bool = False,
    ) -> CardWidget:
        box = SettableNumberViewer(self.ctx)
        box.setRange(min, max_v)
        box.setSingleStep(step)
        box.setValue(getattr(cfg, configurationName))
        if getattr(cfg, configurationName) != box.value:
            setattr(cfg, configurationName, box.value)

        def _valueChanged(value: float | int):
            setattr(cfg, configurationName, value)
            if onChanged:
                onChanged(value)

        box.valueChanged.connect(_valueChanged)
        return self.addSetting(title, description, box, advanced=advanced)

    def addCheckSetting(
        self,
        title: str,
        description: str,
        configurationName: str,
        onChanged: Callable[[bool], None] | None = None,
        advanced: bool = False,
    ) -> CheckBox:
        box = CheckBox()
        self._bindSettingText(box, title, not advanced)
        self._easy_text_widgets.append(box)

        def __valueChanged(state: Qt.CheckState) -> None:
            setattr(cfg, configurationName, box.checkState() == Qt.CheckState.Checked)
            if onChanged:
                try:
                    onChanged(state == Qt.CheckState.Checked)
                except TypeError:
                    onChanged()

        box.checkStateChanged.connect(__valueChanged)
        box.setChecked(getattr(cfg, configurationName))
        self.addSetting(title, description, box, advanced=advanced)
        return box

    def addChoiceSetting(
        self,
        title: str,
        description: str,
        configurationName: str,
        options: list[tuple[str, str]],
        onChanged: Callable[[str], None] | None = None,
        advanced: bool = False,
    ) -> ComboBox:
        box = ComboBox()
        for label, value in options:
            box.addItem(label, userData=value)
        box.setCurrentIndex(max(box.findData(getattr(cfg, configurationName)), 0))

        def __valueChanged() -> None:
            value = str(box.currentData())
            setattr(cfg, configurationName, value)
            if onChanged:
                onChanged(value)

        box.currentIndexChanged.connect(__valueChanged)
        self.addSetting(title, description, box, advanced=advanced)
        return box

    def _addGroup(self, title: str, description: str) -> None:
        group = QWidget()
        group.setObjectName(title)
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        header = QWidget()
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(4)
        title_label = TitleLabel()
        bindText(title_label, title)
        description_label = QLabel()
        bindText(description_label, description)
        description_label.setWordWrap(True)
        self._subtitle_labels.append(description_label)
        header_layout.addWidget(title_label)
        header_layout.addWidget(description_label)
        layout.addWidget(header)
        self.options_layout.addWidget(group)
        self._groups.append(group)
        self._current_group_layout = layout
        self._current_section = None

    def addSection(
        self,
        title: str,
        description: str,
        advanced: bool = False,
    ) -> SectionContainer:
        section = SectionContainer(title, description)
        self._bindSettingText(section.title_l, title, not advanced)
        self._bindSettingText(section.desc_l, description, not advanced)
        self._easy_text_widgets.extend([section.title_l, section.desc_l])
        self._subtitle_labels.append(section.desc_l)
        self._trackAdvancedWidget(section, advanced)
        section.expandedChanged.connect(self._onSectionExpandedChanged)
        if self._current_group_layout is None:
            self.options_layout.addWidget(section)
        else:
            cast(QVBoxLayout, section.layout()).setContentsMargins(12, 0, 0, 0)
            self._current_group_layout.addWidget(section)
        self._current_section = section
        self._sections.append(section)
        return section

    def _onSectionExpandedChanged(self, title: str, expanded: bool) -> None:
        cfg.setting_section_expanded[title] = expanded

    def _syncSectionExpandedConfig(self) -> None:
        cfg.setting_section_expanded = {
            section.title: section.isExpanded() for section in self._sections
        }

    def _addOptionWidget(
        self, widget: QWidget, search_keys: tuple[str, ...] = ()
    ) -> None:
        self._search_widgets.append((widget, self._current_section, search_keys))
        if self._current_section is None:
            (self._current_group_layout or self.options_layout).addWidget(widget)
            return
        self._current_section.addWidget(widget)

    def _createTransparentCard(self) -> CardWidget:
        card = CardWidget()
        card.paintEvent = lambda e: self._patched_paint_event(card, e)
        return card

    def addSetting(
        self,
        name: str,
        description: str,
        widget: QWidget,
        advanced: bool = False,
        expand: bool = False,
    ) -> CardWidget:
        card = self._createTransparentCard()
        card._llm_setting_name = name  # type: ignore
        card._llm_setting_description = description  # type: ignore
        card._llm_setting_widget = widget  # type: ignore
        self._trackAdvancedWidget(card, advanced)
        global_layout = QHBoxLayout()
        global_layout.setContentsMargins(16, 12, 16, 12)
        global_layout.setSpacing(18)
        text_layout = QVBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(4)
        name_l = QLabel()
        self._bindSettingText(name_l, name, not advanced)
        name_l.setStyleSheet('font-weight: bold;')
        name_l.setWordWrap(True)
        desc_l = QLabel()
        self._bindSettingText(desc_l, description, not advanced)
        desc_l.setWordWrap(True)
        desc_l.setStyleSheet(f'color: {"#A8A8A8" if theme.isDark() else "#666666"};')
        self._easy_text_widgets.extend([name_l, desc_l])
        self._subtitle_labels.append(desc_l)
        text_layout.addWidget(name_l)
        text_layout.addWidget(desc_l)
        global_layout.addLayout(text_layout, 1)
        if expand:
            global_layout.addWidget(widget, 1)
        else:
            global_layout.addWidget(widget, 0, Qt.AlignmentFlag.AlignRight)
        card.setLayout(global_layout)
        self._addOptionWidget(card, (name, description))
        return card

    def addInfoBlock(
        self,
        title: str,
        text: str,
        advanced: bool = False,
    ) -> None:
        card = self._createTransparentCard()
        self._trackAdvancedWidget(card, advanced)
        layout = QVBoxLayout()
        layout.setContentsMargins(16, 12, 16, 12)
        title_l = QLabel()
        self._bindSettingText(title_l, title, not advanced)
        title_l.setStyleSheet('font-weight: bold;')
        body_l = QLabel()
        self._bindSettingText(body_l, text, not advanced)
        body_l.setWordWrap(True)
        body_l.setStyleSheet(f'color: {"#A8A8A8" if theme.isDark() else "#666666"};')
        self._easy_text_widgets.extend([title_l, body_l])
        self._subtitle_labels.append(body_l)
        layout.addWidget(title_l)
        layout.addWidget(body_l)
        card.setLayout(layout)
        self._addOptionWidget(card, (title, text))

    def _onBackgroundRatioChanged(self, v):
        event_bus.emit(Events.BACKGROUND_RATIO_CHANGED)

    def _onWsConnected(self) -> None:
        self._refreshConnectionStatus(True)
        self._filterSettings()

    def _onWsDisconnected(self) -> None:
        self._refreshConnectionStatus(False)
        self._filterSettings()

    def _onVolumeChanged(self, player: AudioPlayer, volume: float) -> None:
        if player is not self.ctx.player:
            return
        self.now_volume.setText(
            tr(
                'setting_page.current_volume_db_value',
                value=(round(volume * 10) / 10) if volume != float('-inf') else '-inf',
            )
        )

    def _onDesktopLyricsEnableChanged(self) -> None:
        self._dsp.setLyricsVisible(self.desktop_lyrics_box.isChecked())

    def _patched_paint_event(self, card: CardWidget, e):
        from PySide6.QtGui import QPainter, QPainterPath

        painter = QPainter(card)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing)

        w, h = card.width(), card.height()
        r = card.getBorderRadius()
        d = 2 * r

        isDark = theme.isDark()

        path = QPainterPath()
        path.arcMoveTo(1, h - d - 1, d, d, 240)
        path.arcTo(1, h - d - 1, d, d, 225, -60)
        path.lineTo(1, r)
        path.arcTo(1, 1, d, d, -180, -90)
        path.lineTo(w - r, 1)
        path.arcTo(w - d - 1, 1, d, d, 90, -90)
        path.lineTo(w - 1, h - r)
        path.arcTo(w - d - 1, h - d - 1, d, d, 0, -60)

        topBorderColor = QColor(0, 0, 0, 0)
        if isDark:
            topBorderColor = QColor(255, 255, 255, 11)
            if card.isPressed:
                topBorderColor = QColor(255, 255, 255, 34)
            elif card.isHover:
                topBorderColor = QColor(255, 255, 255, 30)
        else:
            topBorderColor = QColor(0, 0, 0, 28)

        painter.strokePath(path, topBorderColor)

        path = QPainterPath()
        path.arcMoveTo(1, h - d - 1, d, d, 240)
        path.arcTo(1, h - d - 1, d, d, 240, 30)
        path.lineTo(w - r - 1, h - 1)
        path.arcTo(w - d - 1, h - d - 1, d, d, 270, 30)

        bottomBorderColor = topBorderColor
        if not isDark and card.isHover and not card.isPressed:
            bottomBorderColor = QColor(0, 0, 0, 27)

        painter.strokePath(path, bottomBorderColor)

        painter.setPen(Qt.PenStyle.NoPen)
        rect = card.rect().adjusted(1, 1, -1, -1)
        painter.setBrush(card.backgroundColor)
        painter.drawRoundedRect(rect, r, r)
        painter.end()

    def addSeparateWidget(
        self,
        widget: QWidget,
        advanced: bool = False,
        search_keys: tuple[str, ...] = (),
    ) -> None:
        self._trackAdvancedWidget(widget, advanced)
        self._addOptionWidget(widget, search_keys)

    def addSpliter(self, advanced: bool = False) -> None:
        separator = SectionSeparator()
        self._separators.append(separator)
        self.addSeparateWidget(separator, advanced=advanced)

    def disconnectFromSouthsideClient(self):
        self._ws_server.tryGetHandler()
        self._ws_server.stop()
        self._ws_handler.onDisconnected.emit()

        self.disconnect_btn.setEnabled(False)
        self.connect_btn.setEnabled(True)

    def connectToSouthsideClient(self) -> None:
        self._ws_server = WebSocketServer(port=15489)
        self.ctx.ws_server = self._ws_server
        main_window = getattr(self.ctx, 'main_window', None)
        if main_window is not None:
            main_window._ws_server = self._ws_server
        self._ws_server.start()

        self.connect_btn.setEnabled(False)

    def onTargetLUFSChanged(self, value: int):
        cfg.target_lufs = value
        if hasattr(self, 'target_lufs_viewer'):
            self.target_lufs_viewer.setText(f'{value}')
        event_bus.emit(Events.LUFS_TARGET_CHANGED, value)

    def _refreshLanguageBox(self) -> None:
        if not hasattr(self, 'language_box'):
            return
        self.language_box.blockSignals(True)
        self.language_box.clear()
        for code in ('en_US', 'zh_CN'):
            self.language_box.addItem(tr(f'language.{code}'), userData=code)
        index = self.language_box.findData(cfg.language)
        self.language_box.setCurrentIndex(max(index, 0))
        self.language_box.blockSignals(False)

    def _onLanguageChanged(self, *_args: object) -> None:
        code = self.language_box.currentData()
        if code not in ('en_US', 'zh_CN'):
            return
        if cfg.language == code:
            return
        setLanguage(cast(Language, code))
        scheduleConfigSave()
        event_bus.emit(Events.LANGUAGE_CHANGED)

    def _refreshPlayMethodBox(self) -> None:
        current = cfg.play_method
        if hasattr(self, 'play_method_box'):
            data = self.play_method_box.currentData()
            if data in ('Repeat one', 'Repeat list', 'Shuffle', 'Play in order'):
                current = data
            self.play_method_box.blockSignals(True)
            self.play_method_box.clear()
            label_keys = {
                'Repeat one': 'setting_page.play_method.repeat_one',
                'Repeat list': 'setting_page.play_method.repeat_list',
                'Shuffle': 'setting_page.play_method.shuffle',
                'Play in order': 'setting_page.play_method.play_in_order',
            }
            for mode in ('Repeat one', 'Repeat list', 'Shuffle', 'Play in order'):
                self.play_method_box.addItem(tr(label_keys[mode]), userData=mode)
            index = self.play_method_box.findData(current)
            self.play_method_box.setCurrentIndex(max(index, 0))
            self.play_method_box.blockSignals(False)

    def _onPlayMethodChanged(self) -> None:
        mode = self.play_method_box.currentData()
        if mode in ('Repeat one', 'Repeat list', 'Shuffle', 'Play in order'):
            cfg.play_method = mode
            self.ctx.playing_manager.playlistChanged()

    def _refreshAnchorBox(self) -> None:
        if not hasattr(self, 'anchor_box'):
            return
        self.anchor_box.blockSignals(True)
        self.anchor_box.clear()
        self.anchor_box.addItem(
            tr('setting_page.desktop_lyrics_anchor_top_center'),
            userData='top-center',
        )
        self.anchor_box.addItem(
            tr('setting_page.desktop_lyrics_anchor_normal'), userData='normal'
        )
        index = self.anchor_box.findData(cfg.desktop_lyrics_anchor)
        self.anchor_box.setCurrentIndex(max(index, 0))
        self.anchor_box.blockSignals(False)

    def _onAnchorChanged(self) -> None:
        anchor = self.anchor_box.currentData()
        if anchor in ('normal', 'top-center'):
            cfg.desktop_lyrics_anchor = anchor

    def _refreshLlmProvidersView(self) -> None:
        while self.llm_provider_list_layout.count():
            item = self.llm_provider_list_layout.takeAt(0)
            widget = item.widget()  # type: ignore
            if widget is not None:
                widget.deleteLater()

        header = QWidget()
        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(16, 8, 16, 8)
        title = QLabel('Providers')
        title.setStyleSheet('font-weight: bold;')
        add_btn = TransparentPushButton(FluentIcon.ADD_TO, '')
        bindText(add_btn, 'setting_page.add_provider')
        add_btn.clicked.connect(lambda: self._showLlmProviderForm())
        header_layout.addWidget(title)
        header_layout.addStretch(1)
        header_layout.addWidget(add_btn)
        header.setLayout(header_layout)
        self.llm_provider_list_layout.addWidget(header)

        for provider in cfg.llm_providers:
            self.llm_provider_list_layout.addWidget(
                self._createLlmProviderRow(provider)
            )
        if self.llm_provider_form is not None:
            self.llm_provider_list_layout.addWidget(self.llm_provider_form)
        self._refreshCurrentSectionHeight()

    def _createLlmProviderRow(self, provider: dict[str, object]) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout()
        layout.setContentsMargins(16, 6, 16, 6)
        layout.setSpacing(8)
        name = str(provider.get('name', ''))
        models = provider.get('models', [])
        count = len(models) if isinstance(models, list) else 0
        name_l = QLabel(name)
        name_l.setStyleSheet(
            f'color: {"#FFFFFF" if theme.isDark() else "#000000"}; font-weight: bold;'
        )
        count_l = QLabel(tr('setting_page.provider_model_count', count=count))
        count_l.setStyleSheet(f'color: {"#A8A8A8" if theme.isDark() else "#666666"};')
        edit_btn = TransparentPushButton('')
        bindText(edit_btn, 'setting_page.edit')
        bindIcon(edit_btn, 'edit')
        edit_btn.clicked.connect(lambda: self._showLlmProviderForm(provider))
        delete_btn = TransparentPushButton('')
        bindText(delete_btn, 'setting_page.delete')
        bindIcon(delete_btn, 'trash')
        delete_btn.clicked.connect(lambda: self._deleteLlmProvider(name))
        layout.addWidget(name_l)
        layout.addWidget(count_l)
        layout.addStretch(1)
        layout.addWidget(edit_btn)
        layout.addWidget(delete_btn)
        row.setLayout(layout)
        return row

    def _showLlmProviderForm(
        self,
        provider: dict[str, object] | None = None,
    ) -> None:
        if self.llm_provider_form is not None:
            self.llm_provider_form.deleteLater()
            self.llm_provider_form = None
        self.llm_editing_provider_name = (
            str(provider.get('name', '')) if provider else ''
        )
        self.llm_fetched_models = []
        self.llm_provider_form = self._createLlmProviderForm(provider)
        self._refreshLlmProvidersView()

    def _createLlmProviderForm(
        self,
        provider: dict[str, object] | None = None,
    ) -> QWidget:
        form_widget = CardWidget()
        form_widget.setBackgroundColor(QColor(255, 255, 255, 0))
        layout = QVBoxLayout()
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)

        self.llm_provider_name_edit = LineEdit()
        self.llm_provider_name_edit.setText(
            str(provider.get('name', '')) if provider else ''
        )
        self.llm_provider_name_edit.setFixedWidth(320)
        form.addRow(
            QLabel(tr('setting_page.provider_name')), self.llm_provider_name_edit
        )

        self.llm_api_format_box = ComboBox()
        self.llm_api_format_box.setFixedWidth(320)
        formats = (
            ('OpenAI Chat Completions', 'openai_chat'),
            ('OpenAI Responses', 'openai_responses'),
            ('Anthropic', 'anthropic'),
        )
        for label, value in formats:
            self.llm_api_format_box.addItem(label, userData=value)
        current_format = (
            str(provider.get('api_format', 'openai_chat'))
            if provider
            else 'openai_chat'
        )
        index = self.llm_api_format_box.findData(current_format)
        self.llm_api_format_box.setCurrentIndex(max(index, 0))
        form.addRow(QLabel(tr('setting_page.api_format')), self.llm_api_format_box)

        self.llm_provider_api_key_edit = PasswordLineEdit()
        self.llm_provider_api_key_edit.setFixedWidth(320)
        encrypted = str(provider.get('api_key_encrypted', '')) if provider else ''
        self.llm_provider_api_key_edit.setText(decryptSecret(encrypted))
        form.addRow(
            QLabel(tr('setting_page.llm_api_key')), self.llm_provider_api_key_edit
        )

        self.llm_provider_base_url_edit = LineEdit()
        self.llm_provider_base_url_edit.setFixedWidth(320)
        self.llm_provider_base_url_edit.setText(
            str(provider.get('base_url', '')) if provider else ''
        )
        form.addRow(
            QLabel(tr('setting_page.llm_base_url')), self.llm_provider_base_url_edit
        )
        layout.addLayout(form)

        fetch_btn = PushButton(FluentIcon.SYNC, '')
        bindText(fetch_btn, 'setting_page.fetch_models')
        fetch_btn.clicked.connect(lambda: self._fetchLlmProviderModels(fetch_btn))
        layout.addWidget(fetch_btn, 0, Qt.AlignmentFlag.AlignLeft)

        self.llm_model_rows_layout = QVBoxLayout()
        self.llm_model_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.llm_model_rows_layout.setSpacing(6)
        model_items = provider.get('models', []) if provider else []
        if isinstance(model_items, list):
            for item in model_items:
                if isinstance(item, dict):
                    self._addLlmModelRow(
                        str(item.get('id', '')),
                        str(item.get('display_name', '')),
                        bool(item.get('enable_1m_context', False)),
                    )
        if not self.llm_model_rows_layout.count():
            self._addLlmModelRow('', '', False)
        layout.addLayout(self.llm_model_rows_layout)

        model_add_btn = TransparentPushButton(FluentIcon.ADD_TO, '')
        bindText(model_add_btn, 'setting_page.add_model_mapping')
        model_add_btn.clicked.connect(lambda: self._addLlmModelRow('', '', False))
        layout.addWidget(model_add_btn, 0, Qt.AlignmentFlag.AlignLeft)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_btn = TransparentPushButton('')
        bindText(cancel_btn, 'setting_page.cancel')
        cancel_btn.clicked.connect(self._hideLlmProviderForm)
        add_btn = PushButton(FluentIcon.ADD_TO, '')
        bindText(
            add_btn,
            'setting_page.save'
            if self.llm_editing_provider_name
            else 'setting_page.add',
        )
        add_btn.clicked.connect(self._saveLlmProviderForm)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(add_btn)
        layout.addLayout(buttons)
        form_widget.setLayout(layout)
        return form_widget

    def _addLlmModelRow(
        self,
        model_id: str,
        display_name: str,
        enable_1m_context: bool = False,
    ) -> None:
        row = QWidget()
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        if self.llm_fetched_models:
            model_widget = ComboBox()
            model_widget.setFixedWidth(220)
            for item in self.llm_fetched_models:
                model_widget.addItem(item, userData=item)
            index = model_widget.findData(model_id)
            model_widget.setCurrentIndex(max(index, 0))
        else:
            model_widget = LineEdit()
            model_widget.setFixedWidth(220)
            model_widget.setText(model_id)
        display_edit = LineEdit()
        display_edit.setFixedWidth(220)
        display_edit.setText(display_name)
        context_box = CheckBox('1m context')
        context_box.setChecked(enable_1m_context)
        remove_btn = TransparentPushButton('')
        bindIcon(remove_btn, 'trash')
        remove_btn.clicked.connect(lambda: self._removeLlmModelRow(row))
        row._llm_model_id_widget = model_widget  # type: ignore
        row._llm_display_name_edit = display_edit  # type: ignore
        row._llm_enable_1m_context_box = context_box  # type: ignore
        layout.addWidget(QLabel(tr('setting_page.model_id')))
        layout.addWidget(model_widget)
        layout.addWidget(QLabel(tr('setting_page.display_name')))
        layout.addWidget(display_edit)
        layout.addWidget(context_box)
        layout.addWidget(remove_btn)
        row.setLayout(layout)
        self.llm_model_rows_layout.addWidget(row)
        self._refreshCurrentSectionHeight()

    def _removeLlmModelRow(self, row: QWidget) -> None:
        if self.llm_model_rows_layout.count() <= 1:
            return
        self.llm_model_rows_layout.removeWidget(row)
        row.deleteLater()
        self._refreshCurrentSectionHeight()

    def _readLlmModelRows(self) -> list[dict[str, object]]:
        models: list[dict[str, object]] = []
        for i in range(self.llm_model_rows_layout.count()):
            row = self.llm_model_rows_layout.itemAt(i).widget()  # type: ignore
            if row is None:
                continue
            model_widget = getattr(row, '_llm_model_id_widget')
            display_edit = getattr(row, '_llm_display_name_edit')
            context_box = getattr(row, '_llm_enable_1m_context_box')
            if isinstance(model_widget, ComboBox):
                model_id = str(model_widget.currentData() or '').strip()
            else:
                model_id = model_widget.text().strip()
            display_name = display_edit.text().strip()
            if model_id or display_name:
                models.append({
                    'id': model_id,
                    'display_name': display_name,
                    'enable_1m_context': context_box.isChecked(),
                })
        return models

    def _saveLlmProviderForm(self) -> None:
        name = self.llm_provider_name_edit.text().strip()
        if not name:
            self._showLlmError(tr('setting_page.provider_name_required'))
            return
        for provider in cfg.llm_providers:
            provider_name = str(provider.get('name', '')).strip()
            if provider_name == self.llm_editing_provider_name:
                continue
            if provider_name == name:
                self._showLlmError(tr('setting_page.provider_name_duplicated'))
                return
        models = self._readLlmModelRows()
        model_ids = [str(item['id']) for item in models]
        display_names = [str(item['display_name']) for item in models]
        if any(not item['id'] or not item['display_name'] for item in models):
            self._showLlmError(tr('setting_page.model_mapping_required'))
            return
        if len(set(model_ids)) != len(model_ids) or len(set(display_names)) != len(
            display_names
        ):
            self._showLlmError(tr('setting_page.model_mapping_duplicated'))
            return

        new_provider = {
            'name': name,
            'api_format': str(self.llm_api_format_box.currentData() or 'openai_chat'),
            'api_key_encrypted': encryptSecret(
                self.llm_provider_api_key_edit.text().strip()
            ),
            'base_url': self.llm_provider_base_url_edit.text().strip().rstrip('/'),
            'models': models,
        }
        replaced = False
        for index, provider in enumerate(cfg.llm_providers):
            if str(provider.get('name', '')) == self.llm_editing_provider_name:
                cfg.llm_providers[index] = new_provider
                replaced = True
                break
        if not replaced:
            cfg.llm_providers.append(new_provider)
        cfg.llm_current_provider = name
        cfg.llm_current_model = str(models[0]['id']) if models else ''
        self._syncLegacyLlmConfig()
        scheduleConfigSave()
        self._hideLlmProviderForm()
        self._refreshMainWindowLlmModels()

    def _fetchLlmProviderModels(self, button: PushButton) -> None:
        base_url = self.llm_provider_base_url_edit.text().strip().rstrip('/')
        api_key = self.llm_provider_api_key_edit.text().strip()
        api_format = str(self.llm_api_format_box.currentData() or 'openai_chat')
        if api_format != 'anthropic' and not base_url:
            self._showLlmError(tr('setting_page.llm_base_url_required'))
            return
        button.setEnabled(False)
        models: list[str] = []
        error: Exception | None = None

        def _fetch() -> None:
            nonlocal error, models
            try:
                models = LLM(
                    base_url=base_url,
                    api_key=api_key,
                    api_format=api_format,
                    timeout=20,
                ).listModels()
            except Exception as e:
                error = e
                self._logger.exception(e)

        def _finish() -> None:
            button.setEnabled(True)
            if error is not None:
                self._showLlmError(str(error))
                return
            self.llm_fetched_models = models
            self._replaceModelIdEditorsWithCombos()
            InfoBar.success(
                tr('setting_page.llm_models_refreshed'),
                tr('setting_page.loaded_model_count', count=len(models)),
                duration=3000,
                parent=self._mwindow,
            )

        asyncTask(_fetch, (), self._mwindow, _finish)

    def _replaceModelIdEditorsWithCombos(self) -> None:
        rows = self._readLlmModelRows()
        while self.llm_model_rows_layout.count():
            item = self.llm_model_rows_layout.takeAt(0)
            widget = item.widget()  # type: ignore
            if widget is not None:
                widget.deleteLater()
        for row in rows or [{'id': '', 'display_name': ''}]:
            self._addLlmModelRow(
                str(row['id']),
                str(row['display_name']),
                bool(row.get('enable_1m_context', False)),
            )
        self._refreshCurrentSectionHeight()

    def _deleteLlmProvider(self, name: str) -> None:
        cfg.llm_providers = [
            provider
            for provider in cfg.llm_providers
            if str(provider.get('name', '')) != name
        ]
        if cfg.llm_current_provider == name:
            provider = cfg.llm_providers[0] if cfg.llm_providers else None
            cfg.llm_current_provider = str(provider.get('name', '')) if provider else ''
            models = provider.get('models', []) if provider else []
            first = models[0] if isinstance(models, list) and models else {}
            cfg.llm_current_model = (
                str(first.get('id', '')) if isinstance(first, dict) else ''
            )
        self._syncLegacyLlmConfig()
        scheduleConfigSave()
        self._refreshLlmProvidersView()
        self._refreshMainWindowLlmModels()

    def _hideLlmProviderForm(self) -> None:
        self.llm_provider_form = None
        self.llm_editing_provider_name = ''
        self.llm_fetched_models = []
        self._refreshLlmProvidersView()

    def _syncLegacyLlmConfig(self) -> None:
        provider = self._currentLlmProvider()
        if provider is None:
            cfg.llm_base_url = 'https://api.openai.com/v1'
            cfg.llm_api_key_encrypted = ''
            cfg.llm_model = ''
            return
        cfg.llm_base_url = str(provider.get('base_url', ''))
        cfg.llm_api_key_encrypted = str(provider.get('api_key_encrypted', ''))
        cfg.llm_model = cfg.llm_current_model

    def _currentLlmProvider(self) -> dict[str, object] | None:
        for provider in cfg.llm_providers:
            if str(provider.get('name', '')) == cfg.llm_current_provider:
                return provider
        return cfg.llm_providers[0] if cfg.llm_providers else None

    def _refreshMainWindowLlmModels(self) -> None:
        main_window = self._mwindow
        if main_window is not None and hasattr(main_window, 'refreshLLMModelBox'):
            main_window.refreshLLMModelBox()

    def _showLlmError(self, message: str) -> None:
        ErrorPopupWindow(
            message,
            parent=self._mwindow,
            title=tr('setting_page.llm_models_refresh_failed'),
        ).exec()

    def _refreshCurrentSectionHeight(self) -> None:
        section = self.llm_section
        if section is None:
            return
        self.llm_provider_list_widget.adjustSize()
        self.llm_provider_list_widget.updateGeometry()
        section.refreshContentHeight()
        QTimer.singleShot(0, section.refreshContentHeight)

    def refreshLlmModels(self, silent: bool = False) -> None:
        provider = self._currentLlmProvider()
        if provider is None:
            return
        if (
            str(provider.get('api_format', 'openai_chat')) != 'anthropic'
            and not str(provider.get('base_url', '')).strip()
        ):
            if not silent:
                self._showLlmError(tr('setting_page.llm_base_url_required'))
            return
        models: list[str] = []
        error: Exception | None = None

        def _fetch() -> None:
            nonlocal error, models
            try:
                models = LLM(timeout=20).listModels()
            except Exception as e:
                error = e
                self._logger.exception(e)

        def _finish() -> None:
            if error is not None:
                if not silent:
                    self._showLlmError(str(error))
                return
            if not models:
                if not silent:
                    InfoBar.warning(
                        tr('setting_page.llm_models_refresh_failed'),
                        tr('setting_page.loaded_model_count', count=0),
                        duration=5000,
                        parent=self._mwindow,
                    )
                return
            if silent:
                return
            known = provider.get('models', [])
            known_ids = (
                {str(item.get('id', '')) for item in known if isinstance(item, dict)}
                if isinstance(known, list)
                else set()
            )
            if isinstance(known, list):
                for model in models:
                    if model not in known_ids:
                        known.append({'id': model, 'display_name': model})
                provider['models'] = known
            if not cfg.llm_current_model and models:
                cfg.llm_current_model = models[0]
            self._syncLegacyLlmConfig()
            self._refreshLlmProvidersView()
            self._refreshMainWindowLlmModels()
            if not silent:
                InfoBar.success(
                    tr('setting_page.llm_models_refreshed'),
                    tr('setting_page.loaded_model_count', count=len(models)),
                    duration=3000,
                    parent=self._mwindow,
                )

        asyncTask(_fetch, (), self._mwindow, _finish)

    def _refreshConnectionStatus(self, connected: bool | None = None) -> None:
        if connected is None:
            connected = self._ws_handler.is_open
        self._ws_connected = connected
        status = (
            tr('setting_page.connected')
            if connected
            else tr('setting_page.disconnected')
        )
        color = 'green' if connected else 'red'
        self.disconnect_btn.setEnabled(connected)
        self.connect_btn.setEnabled(not connected)
        self.southsideclient_status_label.setText(
            tr(
                'setting_page.connection_status_span_style_color_color_status_span',
                color=color,
                status=status,
            )
        )
