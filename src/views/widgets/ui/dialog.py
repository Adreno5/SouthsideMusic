from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from core import theme
from views.widgets.ui.button import PrimaryPushButton, PushButton


class _DialogCard(QWidget):
    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        is_dark = theme.isDark()
        painter.setBrush(QColor(43, 43, 43) if is_dark else QColor(249, 249, 249))
        painter.setPen(
            QColor(255, 255, 255, 26) if is_dark else QColor(0, 0, 0, 26)
        )
        painter.drawRoundedRect(rect, 8, 8)
        painter.end()


class MessageBoxBase(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)

        window = self._targetWindow(parent)
        if window is not None:
            self.setGeometry(
                QRect(window.mapToGlobal(QPoint(0, 0)), window.size())
            )

        self.widget = _DialogCard(self)
        self.widget.resize(460, 360)

        self.viewLayout = QVBoxLayout()
        self.viewLayout.setSpacing(12)
        self.viewLayout.setContentsMargins(24, 24, 24, 24)

        self.buttonGroup = QWidget(self.widget)
        self.buttonLayout = QHBoxLayout(self.buttonGroup)
        self.buttonLayout.setSpacing(12)
        self.buttonLayout.setContentsMargins(24, 0, 24, 24)
        self.yesButton = PrimaryPushButton('OK')
        self.cancelButton = PushButton('Cancel')
        self.buttonLayout.addStretch(1)
        self.buttonLayout.addWidget(self.cancelButton)
        self.buttonLayout.addWidget(self.yesButton)

        self.widgetLayout = QVBoxLayout(self.widget)
        self.widgetLayout.setSpacing(0)
        self.widgetLayout.setContentsMargins(0, 0, 0, 0)
        self.widgetLayout.addLayout(self.viewLayout, 1)
        self.widgetLayout.addWidget(self.buttonGroup, 0)

        self.yesButton.clicked.connect(self._onYesButtonClicked)
        self.cancelButton.clicked.connect(self._onCancelButtonClicked)

    @staticmethod
    def _targetWindow(parent: QWidget | None) -> QWidget | None:
        if parent is not None:
            return parent.window()
        return QApplication.activeWindow()

    def validate(self) -> bool:
        return True

    def _onYesButtonClicked(self) -> None:
        if self.validate():
            self.accept()

    def _onCancelButtonClicked(self) -> None:
        self.reject()

    def hideYesButton(self) -> None:
        self.yesButton.hide()
        self.buttonLayout.insertStretch(0, 1)

    def hideCancelButton(self) -> None:
        self.cancelButton.hide()
        self.buttonLayout.insertStretch(0, 1)

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        self._centerCard()

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._centerCard()

    def _centerCard(self) -> None:
        window = self._targetWindow(self.parentWidget())
        width = 460
        if window is not None and window.width() > 0:
            width = int(max(360, min(window.width() * 0.45, 480)))
        self.widget.setFixedWidth(width)
        self.widget.adjustSize()
        size = self.widget.size()
        self.widget.move(
            max(0, (self.width() - size.width()) // 2),
            max(0, (self.height() - size.height()) // 2),
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 96))
        painter.end()


class MessageBox(MessageBoxBase):
    yesSignal = Signal()
    cancelSignal = Signal()

    def __init__(
        self,
        title: str,
        content: str,
        parent: QWidget | None = None,
        yes_text: str | None = None,
        cancel_text: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.titleLabel = QLabel(title)
        title_font = QFont()
        title_font.setPixelSize(16)
        title_font.setWeight(QFont.Weight.DemiBold)
        self.titleLabel.setFont(title_font)
        self.titleLabel.setWordWrap(True)

        self.contentLabel = QLabel(content)
        content_font = QFont()
        content_font.setPixelSize(14)
        self.contentLabel.setFont(content_font)
        self.contentLabel.setWordWrap(True)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.contentLabel)
        if yes_text is not None:
            self.yesButton.setText(yes_text)
        if cancel_text is not None:
            self.cancelButton.setText(cancel_text)

    def setContentCopyable(self, isCopyable: bool) -> None:
        if isCopyable:
            self.contentLabel.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
        else:
            self.contentLabel.setTextInteractionFlags(
                Qt.TextInteractionFlag.NoTextInteraction
            )

    def _onYesButtonClicked(self) -> None:
        super()._onYesButtonClicked()
        self.yesSignal.emit()

    def _onCancelButtonClicked(self) -> None:
        super()._onCancelButtonClicked()
        self.cancelSignal.emit()
