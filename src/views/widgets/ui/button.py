from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from core import theme
from core.icons import SouthsideIconBase
from core.theme import Theme
from views.widgets.ui.base import SWidget, mixColor, paintIcon, renderBackdrop


def _parseButtonArgs(
    args: tuple[object, ...],
) -> tuple[str, object, QWidget | None]:
    text = ''
    icon: object = None
    parent: QWidget | None = None
    for item in args:
        if isinstance(item, str):
            if not text:
                text = item
        elif isinstance(item, (SouthsideIconBase, QIcon)):
            icon = item
        elif item is None:
            parent = None
        elif isinstance(item, QWidget):
            parent = item
    return text, icon, parent


class _ButtonBase(SWidget):
    clicked = Signal()
    toggled = Signal(bool)

    _kind = 'normal'
    _iconOnly = False
    _checkableByDefault = False
    _radius = 5.0
    _padding = 12.0

    def __init__(self, *args: object) -> None:
        text, icon, parent = _parseButtonArgs(args)
        super().__init__(parent)
        self._text = text
        self._icon = icon
        self._iconSize = QSize(16, 16)
        self._checkable = self._checkableByDefault
        self._checked = False
        self._hover = False
        self._pressed = False
        self._customBackground: QColor | None = None
        self._customText: QColor | None = None
        font = QFont()
        font.setPixelSize(14)
        self.setFont(font)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(
            QSizePolicy.Policy.Fixed if self._iconOnly else QSizePolicy.Policy.Minimum,
            QSizePolicy.Policy.Fixed,
        )

    def sizeHint(self) -> QSize:
        if self._iconOnly:
            return QSize(self._iconSize.width() + 12, self._iconSize.height() + 12)
        width = self._padding * 2
        if self._text:
            width += self.fontMetrics().horizontalAdvance(self._text)
        if self._icon is not None:
            width += self._iconSize.width()
            if self._text:
                width += 6
        height = max(32, self._iconSize.height() + 12)
        return QSize(int(width), height)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def setText(self, text: str) -> None:
        self._text = text
        self.updateGeometry()
        self.update()

    def text(self) -> str:
        return self._text

    def setIcon(self, icon: object) -> None:
        self._icon = icon
        self.updateGeometry()
        self.update()

    def icon(self) -> object:
        return self._icon

    def setIconSize(self, size: QSize) -> None:
        self._iconSize = QSize(size)
        self.updateGeometry()
        self.update()

    def iconSize(self) -> QSize:
        return QSize(self._iconSize)

    def setCheckable(self, checkable: bool) -> None:
        self._checkable = checkable
        self.update()

    def isCheckable(self) -> bool:
        return self._checkable

    def setChecked(self, checked: bool) -> None:
        checked = bool(checked)
        if checked == self._checked:
            return
        self._checked = checked
        self.update()
        self.toggled.emit(checked)

    def isChecked(self) -> bool:
        return self._checked

    def setEnabled(self, enable: bool) -> None:
        super().setEnabled(enable)
        self.update()

    def click(self) -> None:
        if not self.isEnabled():
            return
        if self._checkable:
            self._checked = not self._checked
            self.update()
            self.toggled.emit(self._checked)
        self.clicked.emit()

    def setCustomColors(
        self, background: QColor | str, text: QColor | str | None = None
    ) -> None:
        self._customBackground = QColor(background)
        self._customText = QColor(text) if text is not None else None
        self.update()

    def _stateBackgroundColor(self) -> QColor | None:
        if self._customBackground is not None:
            if self._pressed:
                return mixColor(self._customBackground, QColor(0, 0, 0), 0.15)
            if self._hover:
                return mixColor(self._customBackground, QColor(255, 255, 255), 0.12)
            return QColor(self._customBackground)

        is_dark = theme.isDark()

        if self._kind == 'primary':
            base = theme.themeColor()
            if self._pressed:
                return mixColor(base, QColor(0, 0, 0), 0.15)
            if self._hover:
                return mixColor(base, QColor(255, 255, 255), 0.12)
            return base

        if self._kind == 'transparent':
            if self._pressed:
                return QColor(0, 0, 0, 18) if not is_dark else QColor(255, 255, 255, 10)
            if self._hover:
                return QColor(0, 0, 0, 10) if not is_dark else QColor(255, 255, 255, 15)
            return None

        if self._kind == 'pill':
            if self._checked:
                base = theme.themeColor()
                if self._pressed:
                    return mixColor(base, QColor(0, 0, 0), 0.15)
                if self._hover:
                    return mixColor(base, QColor(255, 255, 255), 0.12)
                return base
            if self._pressed:
                return QColor(0, 0, 0, 18) if not is_dark else QColor(255, 255, 255, 10)
            if self._hover:
                return QColor(0, 0, 0, 10) if not is_dark else QColor(255, 255, 255, 15)
            return None

        if is_dark:
            if self._pressed:
                return QColor(255, 255, 255, 10)
            if self._hover:
                return QColor(255, 255, 255, 30)
            return QColor(255, 255, 255, 15)
        if self._pressed:
            return QColor(236, 236, 236, 255)
        if self._hover:
            return QColor(247, 247, 247, 255)
        return QColor(251, 251, 251, 240)

    def _stateBorderColor(self) -> QColor | None:
        if self._customBackground is not None:
            return None
        if self._kind in ('primary', 'transparent'):
            return None
        if self._kind == 'pill' and self._checked:
            return None
        if theme.isDark():
            return QColor(255, 255, 255, 18)
        return QColor(0, 0, 0, 18)

    def _stateTextColor(self) -> QColor:
        if self._customText is not None:
            return QColor(self._customText)
        if self._kind == 'primary' or (self._kind == 'pill' and self._checked):
            return QColor(255, 255, 255)
        return QColor(255, 255, 255) if theme.isDark() else QColor(0, 0, 0)

    def _iconTheme(self) -> Theme | None:
        if self._kind == 'primary' or (self._kind == 'pill' and self._checked):
            return Theme.DARK
        return None

    def _paintBackground(self, painter: QPainter) -> None:
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        background = self._stateBackgroundColor()
        if background is not None and background.alpha() > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(background)
            painter.drawRoundedRect(rect, self._radius, self._radius)
        border = self._stateBorderColor()
        if border is not None:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(border, 1))
            painter.drawRoundedRect(rect, self._radius, self._radius)

    def _paintContent(self, painter: QPainter) -> None:
        rect = QRectF(self.rect())
        if self._iconOnly:
            icon_rect = QRectF(
                rect.center().x() - self._iconSize.width() / 2,
                rect.center().y() - self._iconSize.height() / 2,
                self._iconSize.width(),
                self._iconSize.height(),
            )
            paintIcon(painter, self._icon, icon_rect, self._iconTheme())
            return

        painter.setPen(self._stateTextColor())
        painter.setFont(self.font())
        text = self._text
        fm = painter.fontMetrics()
        text_width = fm.horizontalAdvance(text) if text else 0
        has_icon = self._icon is not None
        icon_width = self._iconSize.width() if has_icon else 0
        gap = 6 if has_icon and text else 0
        total = icon_width + gap + text_width
        x = rect.left() + (rect.width() - total) / 2
        if has_icon:
            icon_rect = QRectF(
                x,
                rect.center().y() - self._iconSize.height() / 2,
                self._iconSize.width(),
                self._iconSize.height(),
            )
            paintIcon(painter, self._icon, icon_rect, self._iconTheme())
            x += icon_width + gap
        if text:
            text_rect = QRectF(x, rect.top(), text_width + 4, rect.height())
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                text,
            )

    def paintGL(self) -> None:
        if self.renderingBackdrop:
            return
        painter = self.beginPaint()
        renderBackdrop(painter, self)
        if not self.isEnabled():
            painter.setOpacity(0.4)
        self._paintBackground(painter)
        self._paintContent(painter)
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._pressed = True
            self.update()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        was_pressed = self._pressed
        self._pressed = False
        if (
            was_pressed
            and self.isEnabled()
            and self.rect().contains(event.position().toPoint())
        ):
            if self._checkable:
                self._checked = not self._checked
                self.toggled.emit(self._checked)
            self.clicked.emit()
        self.update()
        event.accept()

    def enterEvent(self, event: object) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._hover = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]


class PushButton(_ButtonBase):
    _kind = 'normal'


class PrimaryPushButton(_ButtonBase):
    _kind = 'primary'


class TransparentPushButton(_ButtonBase):
    _kind = 'transparent'


class ToolButton(_ButtonBase):
    _kind = 'normal'
    _iconOnly = True


class PrimaryToolButton(_ButtonBase):
    _kind = 'primary'
    _iconOnly = True


class TransparentToolButton(_ButtonBase):
    _kind = 'transparent'
    _iconOnly = True


class PillToolButton(_ButtonBase):
    _kind = 'pill'
    _iconOnly = True
    _checkableByDefault = True
