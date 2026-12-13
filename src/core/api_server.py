from __future__ import annotations

import json
import logging
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from core.api_codec import fromWire, toWire
from core.models import MusicServiceBackend

_logger = logging.getLogger(__name__)

_BACKEND_METHODS = frozenset(
    name
    for name in dir(MusicServiceBackend)
    if not name.startswith('_') and callable(getattr(MusicServiceBackend, name))
)


class _ApiRequestHandler(BaseHTTPRequestHandler):
    server: _ApiHttpServer

    def do_GET(self) -> None:
        if self.path == '/health':
            self._sendJson({'status': 'ok', 'service': 'SouthsideMusic'})
            return
        self._sendJson({'ok': False, 'error': 'not found'}, status=404)

    def do_POST(self) -> None:
        if self.path != '/rpc':
            self._sendJson({'ok': False, 'error': 'not found'}, status=404)
            return
        token = str(self.headers.get('X-Southside-Token', ''))
        if not secrets.compare_digest(token, self.server.token):
            self._sendJson({'ok': False, 'error': 'unauthorized'}, status=403)
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            length = 0
        if length <= 0 or length > 32 * 1024 * 1024:
            self._sendJson({'ok': False, 'error': 'invalid content length'}, status=400)
            return
        try:
            payload = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            self._sendJson({'ok': False, 'error': 'invalid json'}, status=400)
            return
        if not isinstance(payload, dict):
            self._sendJson({'ok': False, 'error': 'invalid payload'}, status=400)
            return
        method = payload.get('method')
        if not isinstance(method, str) or method not in _BACKEND_METHODS:
            self._sendJson({'ok': False, 'error': 'unknown method'}, status=400)
            return
        args = payload.get('args', [])
        kwargs = payload.get('kwargs', {})
        if not isinstance(args, list) or not isinstance(kwargs, dict):
            self._sendJson({'ok': False, 'error': 'invalid arguments'}, status=400)
            return
        try:
            result = getattr(self.server.backend, method)(
                *fromWire(args), **fromWire(kwargs)
            )
            response: dict[str, Any] = {'ok': True, 'result': toWire(result)}
        except Exception as error:
            _logger.exception('api method %s failed', method)
            response = {
                'ok': False,
                'error': str(error),
                'type': type(error).__name__,
            }
        self._sendJson(response)

    def _sendJson(self, payload: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        try:
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def log_message(self, format: str, *args: Any) -> None:
        _logger.debug(format, *args)


class _ApiHttpServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        backend: MusicServiceBackend,
        address: tuple[str, int],
    ) -> None:
        self.backend = backend
        self.token = secrets.token_urlsafe(32)
        super().__init__(address, _ApiRequestHandler)


class ApiServer:
    def __init__(
        self,
        backend: MusicServiceBackend,
        port: int = 0,
    ) -> None:
        self._httpd = _ApiHttpServer(backend, ('127.0.0.1', port))
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.port}'

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def token(self) -> str:
        return self._httpd.token

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={'poll_interval': 0.05},
            name='southside-api-server',
            daemon=True,
        )
        self._thread.start()
        _logger.info('api server listening on %s', self.url)

    def stop(self) -> None:
        thread = self._thread
        if thread is not None:
            self._httpd.shutdown()
            thread.join(timeout=2.0)
            self._thread = None
        self._httpd.server_close()
