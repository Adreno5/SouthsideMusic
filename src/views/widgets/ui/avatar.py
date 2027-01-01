from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPaintEvent, QPixmap
from PySide6.QtWidgets import QWidget

from core import theme


class AvatarWidget(QWidget):
    def __init__(self, *args: object) -> None:
        image: str | QImage | QPixmap | None = None
        parent: QWidget | None = None
        items = list(args)
        if items:
            first = items.pop(0)
            if isinstance(first, (str, QImage, QPixmap)):
                image = first
                if items:
                    parent = items.pop(0)  # type: ignore[assignment]
            else:
                parent = first  # type: ignore[assignment]
        super().__init__(parent)
        self._image = QImage()
        self._radius = 48
        self._text = ''
        self.lightBackgroundColor = QColor(0, 0, 0, 50)
        self.darkBackgroundColor = QColor(255, 255, 255, 50)
        self.setRadius(self._radius)
        if image is not None:
            self.setImage(image)

    def getRadius(self) -> int:
        return self._radius

    def setRadius(self, radius: int) -> None:
        self._radius = radius
        self.setFixedSize(2 * radius, 2 * radius)
        self.update()

    def setImage(self, image: str | QImage | QPixmap | None) -> None:
        if isinstance(image, str):
            self._image = QImage(image)
        elif isinstance(image, QPixmap):
            self._image = image.toImage()
        elif isinstance(image, QImage):
            self._image = image
        else:
            self._image = QImage()
        self.update()

    def setPixmap(self, pixmap: QPixmap) -> None:
        self.setImage(pixmap)

    def isNull(self) -> bool:
        return self._image.isNull()

    def setText(self, text: str) -> None:
        self._text = text
        self.update()

    def text(self) -> str:
        return self._text

    def setBackgroundColor(self, light: QColor, dark: QColor) -> None:
        self.lightBackgroundColor = QColor(light)
        self.darkBackgroundColor = QColor(dark)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing)
        if not self._image.isNull():
            self._drawImageAvatar(painter)
        else:
            self._drawTextAvatar(painter)
        painter.end()

    def _drawImageAvatar(self, painter: QPainter) -> None:
        ratio = self.devicePixelRatioF()
        image = self._image.scaled(
            self.size() * ratio,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        iw, ih = image.width(), image.height()
        d = self.getRadius() * 2 * ratio
        x, y = (iw - d) / 2, (ih - d) / 2
        image = image.copy(int(x), int(y), int(d), int(d))
        path = QPainterPath()
        path.addEllipse(QRectF(self.rect()))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setClipPath(path)
        painter.drawImage(self.rect(), image)

    def _drawTextAvatar(self, painter: QPainter) -> None:
        if not self._text:
            return
        painter.setBrush(
            self.darkBackgroundColor if theme.isDark() else self.lightBackgroundColor
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(self.rect()))
        font = self.font()
        font.setPixelSize(max(8, self._radius))
        painter.setFont(font)
        painter.setPen(Qt.GlobalColor.white if theme.isDark() else Qt.GlobalColor.black)
        painter.drawText(
            self.rect(), Qt.AlignmentFlag.AlignCenter, self._text[0].upper()
        )
