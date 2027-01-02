import logging
import threading
from collections.abc import Callable
from functools import lru_cache
from queue import SimpleQueue

from PySide6.QtCore import QBuffer, QIODevice, QSize
from PySide6.QtGui import QImage, QImageReader, QPixmap, Qt
import numpy as np

_logger = logging.getLogger(__name__)
_image_tasks: SimpleQueue[Callable[[], None]] = SimpleQueue()
_image_workers = 0
_image_workers_lock = threading.Lock()


def submitImageTask(task: Callable[[], None]) -> None:
    global _image_workers

    def run() -> None:
        while True:
            work = _image_tasks.get()
            try:
                work()
            except Exception:
                _logger.exception('image task failed')
            finally:
                del work

    with _image_workers_lock:
        if _image_workers < 4:
            threading.Thread(target=run, daemon=True, name='southside-image').start()
            _image_workers += 1
    _image_tasks.put(task)


def getAverageColor(pixmap: QPixmap) -> list[float]:
    return _getAverageColor(tuple([pixmap.cacheKey()]), pixmap)


@lru_cache
def _getAverageColor(key: tuple, pixmap: QPixmap) -> list[float]:
    if pixmap and not pixmap.isNull():
        image = pixmap.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        return _avg_color_from_qimage(image)
    return [128, 128, 128]


def getAverageColorFromBytes(image_bytes: bytes) -> list[float]:
    qimg = QImage()
    qimg.loadFromData(image_bytes)
    if qimg.isNull():
        return [128, 128, 128]
    return _avg_color_from_qimage(qimg)


def loadImageFromBytes(image_bytes: bytes, target: QSize | None = None) -> QImage:
    if target is None or not target.isValid():
        return QImage.fromData(image_bytes)
    if target.isEmpty():
        return QImage()
    buffer = QBuffer()
    buffer.setData(image_bytes)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    size = reader.size().scaled(target, Qt.AspectRatioMode.KeepAspectRatio)
    reader.setScaledSize(size.expandedTo(QSize(1, 1)))
    return reader.read()


def loadImageFromPath(path: str, target: QSize | None = None) -> QImage:
    with open(path, 'rb') as stream:
        return loadImageFromBytes(stream.read(), target)


def encodePng(image: QImage) -> bytes:
    if image.isNull():
        return b''
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    try:
        if not image.save(buffer, 'PNG'):
            return b''
        return bytes(buffer.data())
    finally:
        buffer.close()


def _avg_color_from_qimage(image: QImage) -> list[float]:
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    buf = memoryview(image.bits())[: image.sizeInBytes()]
    bpl = image.bytesPerLine()
    h, w = image.height(), image.width()
    arr = (
        np.frombuffer(buf, dtype=np.uint8).reshape(h, bpl)[:, : w * 4].reshape(h, w, 4)
    )
    avg_color = np.mean(arr[:, :, :3], axis=(0, 1)).tolist()
    return avg_color
