from __future__ import annotations

import datetime
import logging

import os
import queue
import shutil
import re
import sys
import threading
import time
from core.crash_handler import nativeLogActive
from services.events import Events, event_bus
from typing import TextIO, Optional

if sys.platform == 'win32':
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    STD_INPUT_HANDLE = -10
    h = kernel32.GetStdHandle(STD_INPUT_HANDLE)

from colorama import Fore, Style, init

init(autoreset=True)

_ANSI_ESCAPE = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')
_MEDIA_URL = re.compile(
    r'((?:https?://)?(?:[\w-]+\.)?music\.126\.net)([^\s"\'>]*)',
    re.IGNORECASE,
)
_MEDIA_REQUEST = re.compile(r'(?<=\s)(/[^\s"\']*vuutv=[^\s"\']*)')


def _stars(text: str) -> str:
    return '*' * len(text)


def maskMediaUrls(text: str) -> str:
    text = _MEDIA_URL.sub(lambda m: m.group(1) + _stars(m.group(2)), text)
    return _MEDIA_REQUEST.sub(lambda m: _stars(m.group(1)), text)


def _visible_len(text: str) -> int:
    return len(_ANSI_ESCAPE.sub('', text))


def _wrap_visible_text(text: str, width: int) -> list[str]:
    if width <= 0:
        return [text]
    lines: list[str] = []
    for raw_line in text.splitlines() or ['']:
        line = raw_line
        while _visible_len(line) > width:
            pos = 0
            visible = 0
            while pos < len(line) and visible < width:
                if line[pos] == '\x1b':
                    match = _ANSI_ESCAPE.match(line, pos)
                    if match:
                        pos = match.end()
                        continue
                pos += 1
                visible += 1
            lines.append(line[:pos])
            line = line[pos:]
        lines.append(line)
    return lines


class LogHandler(logging.Handler):
    def __init__(self, level: int | str = 0) -> None:
        super().__init__(level)
        self.buffer: str = ''
        self.terminal_width = shutil.get_terminal_size().columns
        self._queue: queue.Queue[logging.LogRecord | None] = queue.Queue(maxsize=1000)
        self._closed = False
        self._worker = threading.Thread(
            target=self._run,
            daemon=True,
            name='southside-log-writer',
        )
        self._worker.start()

        event_bus.subscribe(Events.TERMINAL_SIZE_CHANGED, self._refreshTerminalWidth)
        event_bus.subscribe(Events.SECOND_TICK, self._refreshTerminalWidth)

    def _refreshTerminalWidth(self):
        self.terminal_width = shutil.get_terminal_size().columns

    def emit(self, record: logging.LogRecord) -> None:
        if self._closed:
            return
        if record.name in (
            'openai._base_client',
            'anthropic._base_client',
            'httpcore.http11',
            'httpcore.connection',
            'httpcore.proxy',
            'views.infra.log_handler',
        ):
            return
        try:
            self._queue.put_nowait(logging.makeLogRecord(record.__dict__))
        except queue.Full:
            return

    def _run(self) -> None:
        while True:
            record = self._queue.get()
            try:
                if record is None:
                    return
                output = self._formatRecord(record)
                if output:
                    self._writeOutput(output)
            finally:
                self._queue.task_done()

    def _formatRecord(self, record: logging.LogRecord) -> str | None:
        message = record.getMessage()
        message = maskMediaUrls(message)

        if (
            'QFluentWidgets' in message
            or '"QColor::setAlpha": invalid value' in message
        ):
            return None

        color = {
            'DEBUG': Fore.LIGHTBLACK_EX,
            'INFO': Fore.LIGHTGREEN_EX,
            'WARNING': Fore.YELLOW,
            'ERROR': Fore.RED,
            'CRITICAL': Fore.RED,
        }.get(record.levelname, Fore.WHITE)

        time_str = datetime.datetime.now().strftime('%H:%M:%S')
        plain_prefix = f'[{time_str}/{record.levelname}] [{record.name}] - '
        plain_suffix = f'[{record.thread}/{record.threadName}]'

        term_width = self.terminal_width

        suffix_width = _visible_len(plain_suffix)

        colored_prefix = (
            f'[{Fore.LIGHTBLACK_EX}{time_str}{Style.RESET_ALL}/'
            f'{color}{Style.BRIGHT}{record.levelname}{Style.RESET_ALL}] '
            f'{Fore.LIGHTBLACK_EX}[{record.name}] -{Style.RESET_ALL} '
        )
        colored_suffix = (
            f'{Fore.GREEN}[{Fore.LIGHTBLACK_EX}'
            f'{record.thread}/{record.threadName}'
            f'{Fore.GREEN}]{Style.RESET_ALL}'
        )

        prefix_width = _visible_len(plain_prefix)
        content_width = max(term_width - prefix_width - suffix_width - 1, 1)
        continuation_prefix = ' ' * prefix_width

        if content_width < 15:
            fallback_width = max(term_width - prefix_width - 1, 20)
            lines = _wrap_visible_text(message, fallback_width)
            rendered_lines = []
            for i, line in enumerate(lines):
                prefix = colored_prefix if i == 0 else continuation_prefix
                rendered_lines.append(f'{prefix}{line}')
        else:
            lines = _wrap_visible_text(message, content_width)
            rendered_lines = []
            for i, line in enumerate(lines):
                prefix = colored_prefix if i == 0 else continuation_prefix
                spaces = max(
                    term_width
                    - _visible_len(prefix)
                    - _visible_len(line)
                    - suffix_width,
                    1,
                )
                final = f'{prefix}{line}{" " * spaces}{colored_suffix}'
                rendered_lines.append(final)
        if sys.__stdout__ is None:
            return None
        output = '\n'.join(rendered_lines) + '\n'
        return output

    def _writeOutput(self, output: str) -> None:
        try:
            try:
                sys.__stdout__.write(output)
            except UnicodeEncodeError as error:
                sys.__stdout__.write(
                    output.encode(error.encoding, errors='backslashreplace').decode(
                        error.encoding
                    )
                )
            sys.__stdout__.flush()
        except (OSError, ValueError):
            return

    def flush(self) -> None:
        self._queue.join()

    def close(self) -> None:
        self._closed = True
        if self._worker.is_alive():
            self._queue.put(None)
            self._queue.join()
            self._worker.join(timeout=1.0)
        super().close()


class LoggingStream:
    def __init__(self, level: int = logging.DEBUG, source: str = 'stderr'):
        self._logger = logging.getLogger(__name__)
        self.level = level
        self.source = source
        self.buffer = ''
        self.original_stream: Optional[TextIO] = None

    def write(self, message: str) -> int:
        if not message:
            return 0

        if getattr(self, '_in_logging', False):
            if self.original_stream:
                self.original_stream.write(message)
            return len(message)

        self.buffer += message
        if self.buffer.endswith('\n'):
            self._flush_buffer()
        return len(message)

    def _flush_buffer(self):
        lines = self.buffer.splitlines()
        self.buffer = ''
        for line in lines:
            if not line:
                continue
            self._in_logging = True
            try:
                if self.source == 'stderr':
                    self._logger.error(line.strip())
                else:
                    self._logger.info(line.strip())
            finally:
                self._in_logging = False

    def flush(self):
        if self.buffer:
            self._flush_buffer()
        if self.original_stream:
            self.original_stream.flush()

    def fileno(self) -> int:
        return self.original_stream.fileno() if self.original_stream else -1

    def isatty(self) -> bool:
        return False


class StderrRedirector:
    def __init__(self, logger: Optional[logging.Logger] = None):
        self.logger = logger or logging.getLogger()
        self.pipe_read, self.pipe_write = os.pipe()
        self.original_stderr_fd = os.dup(2)
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._buffer = b''

    def start(self):
        os.dup2(self.pipe_write, 2)
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()

    def _read_loop(self):
        while not self._stop_event.is_set():
            try:
                data = os.read(self.pipe_read, 4096)
                if not data:
                    break
                self._buffer += data
                while b'\n' in self._buffer:
                    line, self._buffer = self._buffer.split(b'\n', 1)
                    self._log_line(line.decode('utf-8', errors='replace'))
            except (OSError, ValueError):
                break

    def _log_line(self, line: str):
        line = line.strip()
        if 'QPixmap::scaled' in line or 'QFont' in line or 'QBasicTimer::' in line:
            return
        if line:
            self.logger.error(line)

    def stop(self):
        self._stop_event.set()
        os.dup2(self.original_stderr_fd, 2)
        os.close(self.pipe_read)
        os.close(self.pipe_write)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)


def hijackStreams() -> tuple[TextIO | None, TextIO | None, StderrRedirector | None]:
    stderr_redirector = None
    if not nativeLogActive():
        stderr_redirector = StderrRedirector()
        stderr_redirector.start()

    original_stdout = sys.stdout
    original_stderr = sys.stderr

    stdout_stream = LoggingStream(logging.INFO, source='stdout')
    stderr_stream = LoggingStream(logging.ERROR, source='stderr')
    stdout_stream.original_stream = original_stdout
    stderr_stream.original_stream = original_stderr

    sys.stdout = stdout_stream
    sys.stderr = stderr_stream

    return original_stdout, original_stderr, stderr_redirector


if sys.platform == 'win32':

    class INPUT_RECORD(ctypes.Structure):
        _fields_ = [
            ('EventType', wintypes.WORD),
            ('_pad', wintypes.WORD),
            ('Event', ctypes.c_byte * 16),
        ]


def _pollTerminalSize() -> None:
    last_width = shutil.get_terminal_size().columns
    while True:
        time.sleep(0.5)
        width = shutil.get_terminal_size().columns
        if width != last_width:
            last_width = width
            event_bus.emit(Events.TERMINAL_SIZE_CHANGED)


def terminalSizeListen():
    if sys.platform != 'win32':
        _pollTerminalSize()
        return
    record = INPUT_RECORD()
    read = wintypes.DWORD()
    while True:
        kernel32.ReadConsoleInputW(h, ctypes.byref(record), 1, ctypes.byref(read))
        if record.EventType == 0x0004:  # WINDOW_BUFFER_SIZE_EVENT
            event_bus.emit(Events.TERMINAL_SIZE_CHANGED)
