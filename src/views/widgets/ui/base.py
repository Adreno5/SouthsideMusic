from __future__ import annotations

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QRegion
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QWidget

from core import theme
from core.icons import SouthsideIconBase
from core.theme import Theme


class _BackdropNotifier(QObject):
    changed = Signal()


_notifier: _BackdropNotifier | None = None


def _notifyBackdrop(*_args: object) -> None:
    if _notifier is not None:
        _notifier.changed.emit()


def backdropNotifier() -> _BackdropNotifier:
    global _notifier
    if _notifier is None:
        _notifier = _BackdropNotifier()
        theme.themeChanged.connect(_notifyBackdrop)
        theme.colorChanged.connect(_notifyBackdrop)
        from services.events import Events, event_bus

        for event in (
            Events.SONG_CHANGED,
            Events.BACKGROUND_RATIO_CHANGED,
            Events.POST_THEME_CHANGED,
        ):
            event_bus.subscribe(event, _notifyBackdrop)
    return _notifier


def renderBackdrop(painter: QPainter, widget: QWidget) -> None:
    if not isinstance(widget, QOpenGLWidget):
        return
    if getattr(widget, '_rendering_backdrop', False):
        return
    ancestors: list[QWidget] = []
    ancestor = widget.parentWidget()
    while ancestor is not None:
        ancestors.append(ancestor)
        ancestor = ancestor.parentWidget()
    if not ancestors:
        return
    widget._rendering_backdrop = True  # type: ignore[attr-defined]
    try:
        for ancestor in reversed(ancestors):
            origin = widget.mapTo(ancestor, QPoint())
            ancestor.render(
                painter,
                QPoint(),
                QRegion(QRect(origin, widget.size())),
                QWidget.RenderFlag.DrawWindowBackground
                if ancestor.isWindow()
                else QWidget.RenderFlag(0),
            )
    finally:
        widget._rendering_backdrop = False  # type: ignore[attr-defined]


def paintIcon(
    painter: QPainter,
    icon: object,
    rect: QRectF,
    iconTheme: Theme | None = None,
) -> None:
    if icon is None:
        return
    if isinstance(icon, SouthsideIconBase):
        if iconTheme is None:
            iconTheme = Theme.DARK if theme.isDark() else Theme.LIGHT
        icon.render(painter, rect, iconTheme)
    elif isinstance(icon, QIcon):
        if icon.isNull():
            return
        icon.paint(painter, rect.toRect())
    elif isinstance(icon, str):
        QIcon(icon).paint(painter, rect.toRect())


def mixColor(first: QColor, second: QColor, ratio: float) -> QColor:
    ratio = max(0.0, min(1.0, ratio))
    return QColor(
        round(first.red() + (second.red() - first.red()) * ratio),
        round(first.green() + (second.green() - first.green()) * ratio),
        round(first.blue() + (second.blue() - first.blue()) * ratio),
        round(first.alpha() + (second.alpha() - first.alpha()) * ratio),
    )


def parseLabelArgs(args: tuple[object, ...]) -> tuple[str, QWidget | None]:
    text = ''
    parent: QWidget | None = None
    items = list(args)
    if items:
        first = items.pop(0)
        if isinstance(first, str):
            text = first
            if items:
                parent = items.pop(0)  # type: ignore[assignment]
        else:
            parent = first  # type: ignore[assignment]
    return text, parent


class SWidget(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rendering_backdrop = False
        theme.themeChanged.connect(self._onBackdropChanged)
        theme.colorChanged.connect(self._onBackdropChanged)

    def _onBackdropChanged(self, _value: object = None) -> None:
        self.update()

    @property
    def renderingBackdrop(self) -> bool:
        return False

    def beginPaint(self) -> QPainter:
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        return painter

    def paintGL(self) -> None:
        pass

    def paintEvent(self, event: object) -> None:
        self.paintGL()


class SGLWidget(QOpenGLWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rendering_backdrop = False
        self.setUpdateBehavior(QOpenGLWidget.UpdateBehavior.PartialUpdate)
        surface = self.format()
        surface.setSwapInterval(0)
        surface.setAlphaBufferSize(8)
        self.setFormat(surface)
        backdropNotifier().changed.connect(self._onBackdropChanged)

    def _onBackdropChanged(self) -> None:
        self.update()

    @property
    def renderingBackdrop(self) -> bool:
        return self._rendering_backdrop

    def beginPaint(self) -> QPainter:
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        return painter
