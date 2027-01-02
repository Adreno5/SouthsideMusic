from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import io
import logging
import math
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import IO, Callable, Dict, Optional

from PySide6.QtCore import QObject, Signal
import requests
import shiboken6

from core.config import cfg
from services.events import Events, event_bus

_logger = logging.getLogger(__name__)


def throttledProgress(emit: Callable[[float], None]) -> Callable[[float], None]:
    next_update = 0.0
    last_progress = 0.0

    def report(progress: float) -> None:
        nonlocal next_update, last_progress
        progress = min(1.0, progress)
        now = time.monotonic()
        if progress <= last_progress or (progress < 1.0 and now < next_update):
            return
        next_update = now + 0.05
        last_progress = progress
        emit(progress)

    return report


class DownloadingManager(QObject):
    downloadStarted = Signal()
    receiveProgress = Signal(float)
    workerFinished = Signal(bytes)
    downloadFinished = Signal(bytes)

    def __init__(
        self,
        parent=None,
        url: str = '',
        headers: Optional[Dict] = None,
        data: Optional[Dict] = None,
    ):
        super().__init__(parent)
        self.url = url
        self.headers = headers.copy() if headers else {}
        self.data = data
        self._thread: threading.Thread | None = None
        self.receiveProgress.connect(self.progress)
        self.workerFinished.connect(self._finish_download)

    def start(self):
        self.downloadStarted.emit()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        data = downloadBytes(
            self.url, self.headers, self.data, self.receiveProgress.emit
        )
        self.workerFinished.emit(data)

    def progress(self, progress: float):
        event_bus.emit(Events.UPDATE_LOADING_PROGRESS, max(0.0, min(1.0, progress)))

    def _finish_download(self, data: bytes):
        if data:
            event_bus.emit(Events.UPDATE_LOADING_PROGRESS, 1.0)
        event_bus.emit(Events.STOP_PROGRESS_LOADING)
        self.downloadFinished.emit(data)


def _readResponse(
    response: requests.Response,
    receive: Callable[[bytes], object],
    progress: Callable[[int, int], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> tuple[int, int]:
    response.raise_for_status()
    total = int(response.headers.get('content-length', 0))
    if response.headers.get('content-encoding', 'identity') != 'identity':
        total = 0
    downloaded = 0
    if cancel and cancel():
        return downloaded, total
    for chunk in response.iter_content(chunk_size=65536):
        if cancel and cancel():
            return downloaded, total
        if chunk:
            receive(chunk)
            downloaded += len(chunk)
            if progress:
                progress(downloaded, total)
            if cancel and cancel():
                return downloaded, total
    if total and downloaded != total:
        raise ValueError(f'Expected {total} bytes, received {downloaded}')
    return downloaded, total


def downloadStreaming(
    url: str,
    receive: Callable[[bytes], object],
    cancel: Callable[[], bool] | None = None,
) -> tuple[int, int]:
    with requests.get(url, stream=True, timeout=30) as response:
        return _readResponse(response, receive, cancel=cancel)


def _download(
    url: str,
    output: IO[bytes],
    progress: Callable[[int, int], None] | None,
    headers: dict | None = None,
    data: dict | None = None,
    timeout: float | tuple[float, float] = 30,
    start_byte: int = 0,
    proxies: dict[str, str] | None = None,
) -> int:
    options = {'proxies': proxies} if proxies else {}
    headers = {'Accept-Encoding': 'identity', **(headers or {})}
    with requests.get(
        url, headers=headers, data=data, stream=True, timeout=timeout, **options
    ) as response:
        response.raise_for_status()
        total = int(response.headers.get('content-length', 0))
        if start_byte and output.seek(0, os.SEEK_END) < start_byte:
            start_byte = 0
        threads = min(
            max(1, int(cfg.download_concurrent_threads)),
            math.ceil((total - start_byte) / (1024 * 1024)),
        )
        if (
            not total
            or start_byte > total
            or (threads <= 1 and not start_byte)
            or response.headers.get('accept-ranges', '').lower() != 'bytes'
            or response.headers.get('content-encoding', 'identity') != 'identity'
            or 'Range' in headers
        ):
            output.seek(0)
            output.truncate()
            return _readResponse(response, output.write, progress)[0]

    output.truncate(total)
    if start_byte == total:
        return total
    chunk_size = math.ceil((total - start_byte) / threads)
    downloaded = start_byte
    lock = threading.Lock()

    def downloadRange(start: int) -> None:
        nonlocal downloaded
        end = min(start + chunk_size, total) - 1
        request_headers = {**headers, 'Range': f'bytes={start}-{end}'}
        with requests.get(
            url,
            headers=request_headers,
            data=data,
            stream=True,
            timeout=timeout,
            **options,
        ) as part:
            part.raise_for_status()
            if (
                part.status_code != 206
                or part.headers.get('content-range') != f'bytes {start}-{end}/{total}'
            ):
                raise ValueError('Server did not return the requested range')
            offset = start
            for chunk in part.iter_content(chunk_size=65536):
                if offset + len(chunk) > end + 1:
                    raise ValueError('Oversized download range')
                with lock:
                    output.seek(offset)
                    output.write(chunk)
                    offset += len(chunk)
                    downloaded += len(chunk)
                    if progress:
                        progress(downloaded, total)
            if offset != end + 1:
                raise ValueError('Incomplete download range')

    try:
        with ThreadPoolExecutor(max_workers=threads) as executor:
            list(executor.map(downloadRange, range(start_byte, total, chunk_size)))
        return downloaded
    except (ValueError, requests.RequestException):
        output.seek(0)
        output.truncate()
        with requests.get(
            url, headers=headers, data=data, stream=True, timeout=timeout, **options
        ) as response:
            received, _ = _readResponse(response, output.write, progress)
            if received != total:
                raise ValueError('Incomplete download')
            return received


def _fractionProgress(
    progress: Callable[[float], None] | None,
) -> Callable[[int, int], None] | None:
    if progress is None:
        return None
    emit = throttledProgress(progress)

    def report(downloaded: int, total: int) -> None:
        if total:
            emit(downloaded / total)

    return report


def downloadBytes(
    url: str,
    headers: dict | None = None,
    data: dict | None = None,
    progress: Callable[[float], None] | None = None,
    timeout: float | tuple[float, float] = 30,
) -> bytes:
    with io.BytesIO() as output:
        try:
            _download(url, output, _fractionProgress(progress), headers, data, timeout)
        except (requests.RequestException, ValueError):
            return b''
        return output.getvalue()


@dataclass(frozen=True)
class DownloadDetail:
    text: str
    received: int | None = None
    total: int = 0


DetailCallback = Callable[[DownloadDetail], None]


def fileProgress(
    destination: Path,
    progress: Callable[[float], None] | None,
    size: int | None,
    detail: DetailCallback | None,
) -> Callable[[int, int], None] | None:
    notify = _fractionProgress(progress)
    if detail is None:
        return notify
    detail(DownloadDetail(destination.name, 0, size or 0))
    next_update = 0.0

    def report(received: int, total: int) -> None:
        nonlocal next_update
        total = size or total
        if notify:
            notify(received, total)
        now = time.monotonic()
        if now >= next_update or received == total:
            detail(DownloadDetail(destination.name, received, total))
            next_update = now + 0.25

    return report


def downloadFile(
    url: str,
    destination: Path,
    progress: Callable[[float], None] | None = None,
    sha256: str | None = None,
    size: int | None = None,
    *,
    detail: DetailCallback | None = None,
    proxies: dict[str, str] | None = None,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    output = tempfile.NamedTemporaryFile(
        dir=destination.parent, suffix='.part', delete=False
    )
    temporary = Path(output.name)
    try:
        with output:
            received = _download(
                url,
                output,
                fileProgress(destination, progress, size, detail),
                timeout=(15, 60),
                proxies=proxies,
            )
            if not received or (size is not None and received != size):
                raise ValueError(f'Incomplete download: {destination.name}')
            if sha256:
                output.seek(0)
                if hashlib.file_digest(output, 'sha256').hexdigest() != sha256:
                    raise ValueError(f'SHA256 mismatch: {destination.name}')
        temporary.replace(destination)
        if detail:
            detail(
                DownloadDetail(
                    f'{destination.name}  ·  {received:,} B'
                    + ('  ·  SHA256 ✓' if sha256 else '  ✓')
                )
            )
    finally:
        temporary.unlink(missing_ok=True)


def downloadStream(
    url: str,
    dest_path: str,
    on_progress: Callable[[int, int], None] | None = None,
    start_byte: int = 0,
    headers: dict | None = None,
    data: dict | None = None,
) -> tuple[bool, int]:
    try:
        with open(dest_path, 'r+b' if os.path.exists(dest_path) else 'wb') as output:
            total = _download(
                url, output, on_progress, headers, data, start_byte=start_byte
            )
            return True, total
    except Exception:
        _logger.exception('stream download failed')
        return False, 0


class TaskManager(QObject):
    taskFinished = Signal()

    def __init__(
        self,
        task: Callable,
        args: tuple,
        parent=None,
    ):
        super().__init__(parent)
        self._logger = logging.getLogger(__name__)
        self.task = task
        self.args = args
        self._thread: threading.Thread | None = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            self.task(*self.args)
        except Exception as e:
            self._logger.exception('Background task failed')
            self._logger.exception(e)
            raise e
        finally:
            try:
                if shiboken6.isValid(self):
                    self.taskFinished.emit()
            except RuntimeError:
                if shiboken6.isValid(self):
                    raise
            self.task = lambda: None
            self.args = ()


def asyncDownload(
    url: str,
    headers: Optional[Dict] = None,
    data: Optional[Dict] = None,
    parent=None,
    finished: Optional[Callable[[bytes], None]] = None,
) -> DownloadingManager:
    event_bus.emit(Events.UPDATE_LOADING_PROGRESS, 0)
    event_bus.emit(Events.START_PROGRESS_LOADING)
    box = DownloadingManager(parent, url, headers, data)

    def __finish(data: bytes):
        if finished:
            finished(data)

    box.downloadFinished.connect(__finish)
    box.start()
    return box


def asyncTask(
    task: Callable,
    args: tuple,
    parent,
    finished: Optional[Callable[[], None]] = None,
) -> TaskManager:
    event_bus.emit(Events.START_INTER_LOADING)

    manager = TaskManager(task, args, parent)

    def __finish() -> None:
        def _apply_finish() -> None:
            try:
                if finished and (parent is None or shiboken6.isValid(parent)):
                    finished()
            finally:
                event_bus.emit(Events.STOP_INTER_LOADING)

        ctx = getattr(parent, 'ctx', None)
        if ctx is not None:
            ctx.addScheduledTask(_apply_finish)
            manager.deleteLater()
            return
        add_scheduled = getattr(parent, 'addScheduledTask', None)
        if add_scheduled is not None:
            add_scheduled(_apply_finish)
            manager.deleteLater()
            return
        _apply_finish()
        manager.deleteLater()

    manager.taskFinished.connect(__finish)
    manager.start()
    return manager
