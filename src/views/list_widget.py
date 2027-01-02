import logging
from typing import cast, override

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QPropertyAnimation,
    QSize,
)
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
    QResizeEvent,
    QShowEvent,
    Qt,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QListView,
    QListWidgetItem,
    QStyleOptionViewItem,
    QWidget,
)
from qfluentwidgets import ListWidget, ScrollBar, SmoothScrollArea, TextEdit
from qfluentwidgets.components.widgets.list_view import ListItemDelegate

from core import config, theme
from core.icons import CachedFluentIcon
from core.models import AnimatingObject
from core.qt_utils import releaseWidget
from core.smooth import EaseOutTimer, SScrollTimer
from services.events import Events, event_bus


def setTransparentBackground(widget: QWidget | None) -> None:
    if widget is None:
        return
    widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
    widget.setAutoFillBackground(False)

    palette = widget.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor(0, 0, 0, 0))
    palette.setColor(QPalette.ColorRole.Base, QColor(0, 0, 0, 0))
    widget.setPalette(palette)


def _debugging_enabled(widget: QWidget) -> bool:
    obj = widget
    while obj is not None:
        ctx = getattr(obj, 'ctx', None)
        if ctx is not None:
            return bool(getattr(ctx, 'debugging', False))
        parent = obj.parent()
        obj = parent if isinstance(parent, QWidget) else None
    return False


class SSmoothScrollBar(ScrollBar):
    def __init__(self, orientation: Qt.Orientation, parent: QAbstractScrollArea):
        super().__init__(orientation, parent)
        for button in (self.groove.upButton, self.groove.downButton):
            button._icon = CachedFluentIcon(button._icon)
        self._logger = logging.getLogger(__name__)
        self._area = parent
        self.duration = config.cfg.scroll_duration

        self._timer = SScrollTimer(self.duration, use_api=Events.REPAINT)
        self._timer.setParent(self)
        self.refresh_rate = max(60, parent.window().screen().refreshRate() / 2)
        self._logger.info(f'{self.refresh_rate=}')
        self.delta = 1 / self.refresh_rate

        self.origin_setValue = self.setValue
        self.setValue = self._patched_setValue

        event_bus.subscribe(Events.REFRESH_RATE_CHANGED, self._onRefreshRateChanged)
        event_bus.subscribe(
            Events.LIST_SCROLLING_DURATION_CHANGED,
            lambda v: setattr(self, 'duration', int(v)),
        )
        event_bus.subscribe(Events.REPAINT, self._tick)

    @property
    def animating_objs(self) -> list[AnimatingObject]:
        return self._timer.animating_objs

    @property
    def refresh_rate(self) -> float:
        return self._timer.refresh_rate

    @refresh_rate.setter
    def refresh_rate(self, value: float) -> None:
        self._timer.refresh_rate = value

    @property
    def delta(self) -> float:
        return self._timer.delta

    @delta.setter
    def delta(self, value: float) -> None:
        self._timer.delta = value

    @property
    def last_draw(self) -> int:
        return self._timer.last_draw

    @property
    def debug_forces(self) -> list[float]:
        return self._timer.debug_forces

    @property
    def debug_total_force(self) -> float:
        return self._timer.debug_total_force

    @property
    def debug_offset(self) -> float:
        return self._timer.debug_offset

    @property
    def debug_offset_target(self) -> float:
        return self._timer.debug_offset_target

    def _patched_setValue(self, value: int):
        self.scrollValue(value - self.value())

    def mousePressEvent(self, e: QMouseEvent):
        super().mousePressEvent(e)
        self._isPressed = True
        self._pressedPos = e.pos()

        if self.childAt(e.pos()) is self.handle or not self._isSlideResion(e.pos()):
            return

        if self.orientation() == Qt.Orientation.Vertical:
            if e.pos().y() > self.handle.geometry().bottom():
                value = e.pos().y() - self.handle.height() - self._padding
            else:
                value = e.pos().y() - self._padding
        else:
            if e.pos().x() > self.handle.geometry().right():
                value = e.pos().x() - self.handle.width() - self._padding
            else:
                value = e.pos().x() - self._padding

        self.setValue(int(value / max(self._slideLength(), 1) * self.maximum()))
        self.sliderPressed.emit()

    def mouseMoveEvent(self, e: QMouseEvent):
        if self.orientation() == Qt.Orientation.Vertical:
            dv = e.pos().y() - self._pressedPos.y()
        else:
            dv = e.pos().x() - self._pressedPos.x()

        dv = int(dv / max(self._slideLength(), 1) * (self.maximum() - self.minimum()))
        self.setValue(self.value() + dv)

        self._pressedPos = e.pos()
        self.sliderMoved.emit()

    def _onRefreshRateChanged(self) -> None:
        screen = self.window().screen()
        if screen is None:
            return
        self.refresh_rate = max(60, screen.refreshRate() / 2)
        self._logger.info(f'{self.refresh_rate=}')
        self.delta = 1 / self.refresh_rate

    def _tick(self, _: float) -> None:
        if not self.animating_objs and not self.debug_forces:
            self._timer.setValue(self.value())
            return
        value = self._timer.getValue()
        if value != self.value():
            self.origin_setValue(value)
            clamped = self.value()
            if clamped != value:
                self._timer.reset()
                self._timer.setValue(clamped)
        if _debugging_enabled(self._area):
            overlay = getattr(self._area, '_overlay', None)
            if overlay is not None:
                overlay.update()

    def scrollValue(self, delta: int) -> None:
        if delta == 0:
            return
        if not self._timer.animating_objs:
            self._timer.setValue(self.value())
        self._timer.scrollValue(delta, self.duration)


class SSmoothDelegate(QObject):
    def __init__(self, parent: 'SListWidget | SScrollArea | TextEdit'):
        super().__init__(parent)
        self.par = parent
        self.vScrollBar = SSmoothScrollBar(Qt.Orientation.Vertical, parent)
        self.hScrollBar = SSmoothScrollBar(Qt.Orientation.Horizontal, parent)

        if isinstance(parent, QAbstractItemView):
            parent.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            parent.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        if isinstance(parent, QListView):
            parent.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
            parent.horizontalScrollBar().setStyleSheet(
                'QScrollBar:horizontal{height: 0px}'
            )

        parent.viewport().installEventFilter(self)
        parent.setVerticalScrollBarPolicy = self.setVerticalScrollBarPolicy
        parent.setHorizontalScrollBarPolicy = self.setHorizontalScrollBarPolicy

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:
        if isinstance(e, QWheelEvent):
            delta = e.angleDelta()
            if e.modifiers() & Qt.KeyboardModifier.AltModifier and not delta.x():
                delta = QPoint(delta.y(), 0)
            vdlimited = (
                delta.y() < 0 and self.vScrollBar.value() == self.vScrollBar.maximum()
            )
            vulimited = (
                delta.y() > 0 and self.vScrollBar.value() == self.vScrollBar.minimum()
            )

            hdlimited = (
                delta.x() < 0 and self.hScrollBar.value() == self.hScrollBar.maximum()
            )
            hulimited = (
                delta.x() > 0 and self.hScrollBar.value() == self.hScrollBar.minimum()
            )

            if (vdlimited or vulimited or hdlimited or hulimited) and not isinstance(
                self.par, TextEdit
            ):
                if vulimited:
                    self.par._trigger_limit_anim(self.par._top_anim)
                if vdlimited:
                    self.par._trigger_limit_anim(self.par._bot_anim)
                if hulimited:
                    self.par._trigger_limit_anim(self.par._left_anim)
                if hdlimited:
                    self.par._trigger_limit_anim(self.par._right_anim)
                e.setAccepted(True)
                return True

            if delta.y() != 0:
                self.vScrollBar.scrollValue(-delta.y())
            else:
                self.hScrollBar.scrollValue(-delta.x())

            e.setAccepted(True)
            return True

        return super().eventFilter(obj, e)

    def setVerticalScrollBarPolicy(self, policy):
        QAbstractScrollArea.setVerticalScrollBarPolicy(
            self.parent(),  # type: ignore
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        self.vScrollBar.setForceHidden(policy == Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def setHorizontalScrollBarPolicy(self, policy):
        QAbstractScrollArea.setHorizontalScrollBarPolicy(
            self.parent(),  # type: ignore
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        self.hScrollBar.setForceHidden(policy == Qt.ScrollBarPolicy.ScrollBarAlwaysOff)


class LimitOverlay(QWidget):
    def __init__(self, parent: 'SListWidget | SScrollArea'):
        super().__init__(parent)
        self.par = parent
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.show()

    def paintEvent(self, event: QPaintEvent) -> None:
        tl = self.par.tlmtimer.current_value
        bl = self.par.blmtimer.current_value
        ll = self.par.llmtimer.current_value
        rl = self.par.rlmtimer.current_value
        debugging = _debugging_enabled(self.par)

        if tl <= 0 and bl <= 0 and ll <= 0 and rl <= 0 and not debugging:
            return

        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.setPen(Qt.PenStyle.NoPen)

        h = self.height()
        w = self.width()
        if h == 0 or w == 0:
            painter.end()
            return

        top_h = max(1, int(h * 0.1))
        bot_h = max(1, int(h * 0.1))
        left_w = max(1, int(w * 0.1))
        right_w = max(1, int(w * 0.1))

        if tl > 0:
            gra = QLinearGradient(0, 0, 0, top_h)
            gra.setColorAt(0.0, QColor(128, 128, 128, int(tl * 110)))
            gra.setColorAt(1.0, QColor(128, 128, 128, 0))
            painter.setBrush(gra)
            painter.drawRect(0, 0, w, top_h)

        if bl > 0:
            gra = QLinearGradient(0, h, 0, h - bot_h)
            gra.setColorAt(0.0, QColor(128, 128, 128, int(bl * 110)))
            gra.setColorAt(1.0, QColor(128, 128, 128, 0))
            painter.setBrush(gra)
            painter.drawRect(0, h - bot_h, w, bot_h)

        if ll > 0:
            gra = QLinearGradient(0, 0, left_w, 0)
            gra.setColorAt(0.0, QColor(128, 128, 128, int(ll * 110)))
            gra.setColorAt(1.0, QColor(128, 128, 128, 0))
            painter.setBrush(gra)
            painter.drawRect(0, 0, left_w, h)

        if rl > 0:
            gra = QLinearGradient(w, 0, w - right_w, 0)
            gra.setColorAt(0.0, QColor(128, 128, 128, int(rl * 110)))
            gra.setColorAt(1.0, QColor(128, 128, 128, 0))
            painter.setBrush(gra)
            painter.drawRect(w - right_w, 0, right_w, h)

        if debugging:
            self._paint_debug_overlay(painter)

        painter.end()

    def _paint_debug_overlay(self, painter: QPainter) -> None:
        delegate = getattr(self.par, 'scrollDelegate', None) or getattr(
            self.par, 'delegate', None
        )
        if delegate is None:
            return
        bar = getattr(delegate, 'vScrollBar', None)
        if bar is None:
            return

        center = self.height() // 2
        force_left = self.width() - 400
        force_right = self.width() - 200
        offset_left = force_right
        offset_right = self.width()

        painter.setFont(theme.uiFont(10))
        painter.setPen(QPen(QColor(160, 160, 160), 1))
        painter.drawLine(force_left, center, force_right, center)
        force_colors = (
            QColor(255, 120, 120),
            QColor(255, 180, 80),
            QColor(255, 255, 80),
            QColor(120, 255, 120),
            QColor(120, 255, 255),
            QColor(120, 120, 255),
        )
        bar_gap = 0
        bar_width = 8
        x = force_left
        for i, force in enumerate(bar.debug_forces):
            delta_ = int(force) + center
            painter.setPen(QPen(force_colors[i % len(force_colors)], bar_width))
            painter.drawLine(x, center, x, delta_)
            x += bar_width + bar_gap

        x += bar_gap
        painter.setPen(QPen(QColor(255, 75, 255), bar_width + 2))
        delta_ = int(bar.debug_total_force) + center
        painter.drawLine(x, center, x, delta_)
        painter.setPen(QPen(QColor(255, 75, 255), 1))
        painter.drawText(x + 5, delta_ + 15, f'Force Sum: {bar.debug_total_force:.2f}')

        painter.setPen(QPen(QColor(255, 120, 120), 1))
        offset_delta = bar.debug_offset_target - bar.debug_offset
        delta_ = int(offset_delta) + center
        painter.drawLine(offset_left, delta_, offset_right, delta_)
        painter.drawText(offset_left, delta_ + 15, 'Offset Target')

        painter.setPen(QPen(QColor(120, 255, 255), 1))
        painter.drawLine(offset_left, center, offset_right, center)
        painter.drawText(offset_left, center + 15, 'Offset')


class SListItemDelegate(ListItemDelegate):
    @override
    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        lst = cast('SListWidget', self.parent())
        item = lst.itemFromIndex(index)
        if item is None or item.sizeHint().isValid():
            return super().sizeHint(option, index)
        widget = lst.itemWidget(item)
        if widget is None or not widget.hasHeightForWidth():
            return super().sizeHint(option, index)
        margins = lst.contentsMargins()
        width = max(
            1,
            lst.viewport().width()
            - margins.left()
            - margins.right()
            - 2 * lst.spacing(),
        )
        return QSize(0, max(widget.minimumHeight(), widget.heightForWidth(width)))


class SListWidget(ListWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setItemDelegate(SListItemDelegate(self))
        self.setResizeMode(QListView.ResizeMode.Adjust)
        setTransparentBackground(self)
        setTransparentBackground(self.viewport())

        self._top_limit = 0.0
        self._bot_limit = 0.0
        self._left_limit = 0.0
        self._right_limit = 0.0

        self.tlmtimer = EaseOutTimer(0.5, 3)
        self.blmtimer = EaseOutTimer(0.5, 3)
        self.llmtimer = EaseOutTimer(0.5, 3)
        self.rlmtimer = EaseOutTimer(0.5, 3)
        self.tlmtimer.target_value = 0.0
        self.blmtimer.target_value = 0.0
        self.llmtimer.target_value = 0.0
        self.rlmtimer.target_value = 0.0

        self._top_anim = self._create_guide_anim(b'topGuide')
        self._bot_anim = self._create_guide_anim(b'botGuide')
        self._left_anim = self._create_guide_anim(b'leftGuide')
        self._right_anim = self._create_guide_anim(b'rightGuide')

        self._overlay = LimitOverlay(self)
        self._sync_overlay()

        original = self.scrollDelegate
        self.scrollDelegate = SSmoothDelegate(self)
        self.viewport().removeEventFilter(original)
        original.vScrollBar.setForceHidden(True)
        original.hScrollBar.setForceHidden(True)
        self.viewport().installEventFilter(self)

        event_bus.subscribe(Events.TICK_16MS, self._tick)

    @override
    def clear(self) -> None:
        self.scrollDelegate.vScrollBar.animating_objs.clear()
        self.scrollDelegate.hScrollBar.animating_objs.clear()
        super().clear()

    @override
    def setItemWidget(self, item: QListWidgetItem, widget: QWidget) -> None:
        super().setItemWidget(item, widget)
        widget.installEventFilter(self)
        self.scheduleDelayedItemsLayout()

    @override
    def doItemsLayout(self) -> None:
        super().doItemsLayout()
        self.updateEditorGeometries()

    def _create_guide_anim(self, prop: bytes) -> QPropertyAnimation:
        anim = QPropertyAnimation(self, prop)
        anim.setDuration(800)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        return anim

    def _trigger_limit_anim(self, anim: QPropertyAnimation) -> None:
        anim.stop()
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.start()

    @Property(float)
    def topGuide(self) -> float:  # type: ignore
        return self._top_limit

    @topGuide.setter
    def topGuide(self, value: float) -> None:
        self._top_limit = value
        self.tlmtimer.target_value = value

    @Property(float)
    def botGuide(self) -> float:  # type: ignore
        return self._bot_limit

    @botGuide.setter
    def botGuide(self, value: float) -> None:
        self._bot_limit = value
        self.blmtimer.target_value = value

    @Property(float)
    def leftGuide(self) -> float:  # type: ignore
        return self._left_limit

    @leftGuide.setter
    def leftGuide(self, value: float) -> None:
        self._left_limit = value
        self.llmtimer.target_value = value

    @Property(float)
    def rightGuide(self) -> float:  # type: ignore
        return self._right_limit

    @rightGuide.setter
    def rightGuide(self, value: float) -> None:
        self._right_limit = value
        self.rlmtimer.target_value = value

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:
        if obj is self.viewport() and isinstance(e, QResizeEvent):
            self._sync_overlay()
            self.scheduleDelayedItemsLayout()
        elif e.type() == QEvent.Type.LayoutRequest:
            self.scheduleDelayedItemsLayout()
        return super().eventFilter(obj, e)

    def _sync_overlay(self) -> None:
        vp = self.viewport()
        if vp:
            self._overlay.setGeometry(vp.geometry())
            self._overlay.raise_()

    def resizeEvent(self, e: QResizeEvent) -> None:
        super().resizeEvent(e)
        self._sync_overlay()

    def _tick(self):
        if (
            self.tlmtimer.is_animating
            or self.blmtimer.is_animating
            or self.llmtimer.is_animating
            or self.rlmtimer.is_animating
        ):
            self._overlay.update()


class PagedCardList[Card: QWidget](SListWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.cards: list[Card] = []
        self.visible_rows = range(0)
        self.setUniformItemSizes(True)

    def addCard(self, item: QListWidgetItem, card: Card) -> None:
        card.setParent(self.viewport())
        card.hide()
        self.cards.append(card)
        self.addItem(item)

    @override
    def clear(self) -> None:
        self.visible_rows = range(0)
        for card in self.cards:
            releaseWidget(card)
        self.cards.clear()
        super().clear()

    @override
    def itemWidget(self, item: QListWidgetItem) -> Card | None:
        row = self.row(item)
        return self.cards[row] if 0 <= row < len(self.cards) else None

    @override
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._syncCards()

    @override
    def scrollContentsBy(self, dx: int, dy: int) -> None:
        self._syncCards()
        self.viewport().update()

    @override
    def doItemsLayout(self) -> None:
        super().doItemsLayout()
        self._syncCards()

    def _syncCards(self) -> None:
        if not self.isVisible() or not self.cards:
            return
        viewport = self.viewport()
        first = self.indexAt(QPoint(0, 0)).row()
        if first < 0:
            return
        last = self.indexAt(QPoint(0, viewport.height() - 1)).row()
        rows = range(first, last + 1 if last >= 0 else len(self.cards))
        for row in self.visible_rows:
            if row not in rows:
                self.cards[row].hide()
        for row in rows:
            card = self.cards[row]
            card.setGeometry(self.visualItemRect(self.item(row)).adjusted(8, 0, 0, 0))
            if card.isHidden():
                card.show()
        self.visible_rows = rows


class SScrollArea(SmoothScrollArea):
    def __init__(self):
        super().__init__()
        setTransparentBackground(self)
        setTransparentBackground(self.viewport())
        self.delegate = SSmoothDelegate(self)

        self._top_limit = 0.0
        self._bot_limit = 0.0
        self._left_limit = 0.0
        self._right_limit = 0.0

        self.tlmtimer = EaseOutTimer(0.5, 3)
        self.blmtimer = EaseOutTimer(0.5, 3)
        self.llmtimer = EaseOutTimer(0.5, 3)
        self.rlmtimer = EaseOutTimer(0.5, 3)
        self.tlmtimer.target_value = 0.0
        self.blmtimer.target_value = 0.0
        self.llmtimer.target_value = 0.0
        self.rlmtimer.target_value = 0.0

        self._top_anim = self._create_guide_anim(b'topGuide')
        self._bot_anim = self._create_guide_anim(b'botGuide')
        self._left_anim = self._create_guide_anim(b'leftGuide')
        self._right_anim = self._create_guide_anim(b'rightGuide')

        self._overlay = LimitOverlay(self)
        self._sync_overlay()

        self.viewport().installEventFilter(self)

        event_bus.subscribe(Events.TICK_16MS, self._tick)

    def _create_guide_anim(self, prop: bytes) -> QPropertyAnimation:
        anim = QPropertyAnimation(self, prop)
        anim.setDuration(800)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        return anim

    def setWidget(self, widget: QWidget | None) -> None:
        setTransparentBackground(widget)
        super().setWidget(widget)  # type: ignore
        setTransparentBackground(widget)

    def _trigger_limit_anim(self, anim: QPropertyAnimation) -> None:
        anim.stop()
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.start()

    @Property(float)
    def topGuide(self) -> float:  # type: ignore
        return self._top_limit

    @topGuide.setter
    def topGuide(self, value: float) -> None:
        self._top_limit = value
        self.tlmtimer.target_value = value

    @Property(float)
    def botGuide(self) -> float:  # type: ignore
        return self._bot_limit

    @botGuide.setter
    def botGuide(self, value: float) -> None:
        self._bot_limit = value
        self.blmtimer.target_value = value

    @Property(float)
    def leftGuide(self) -> float:  # type: ignore
        return self._left_limit

    @leftGuide.setter
    def leftGuide(self, value: float) -> None:
        self._left_limit = value
        self.llmtimer.target_value = value

    @Property(float)
    def rightGuide(self) -> float:  # type: ignore
        return self._right_limit

    @rightGuide.setter
    def rightGuide(self, value: float) -> None:
        self._right_limit = value
        self.rlmtimer.target_value = value

    def eventFilter(self, obj, e: QEvent) -> bool:
        if obj is self.viewport() and isinstance(e, QResizeEvent):
            self._sync_overlay()
        return super().eventFilter(obj, e)

    def _sync_overlay(self) -> None:
        vp = self.viewport()
        if vp:
            self._overlay.setGeometry(vp.geometry())
            self._overlay.raise_()

    def resizeEvent(self, e: QResizeEvent) -> None:
        super().resizeEvent(e)
        self._sync_overlay()

    def _tick(self):
        if (
            self.tlmtimer.is_animating
            or self.blmtimer.is_animating
            or self.llmtimer.is_animating
            or self.rlmtimer.is_animating
        ):
            self._overlay.update()
