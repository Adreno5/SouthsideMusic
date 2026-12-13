# Local Music API

SouthsideMusic runs its music service as a loopback HTTP server. The PySide6 UI
is a client of that server. The server owns the `MusicServiceBackend`
implementation (currently `NeteaseCloudMusicBackend`); the UI never imports
`ncm` or the concrete backend.

## Lifecycle

- `src/main.py` creates `ApiServer(NeteaseCloudMusicBackend())`.
- `ApiServer` binds `127.0.0.1` on port `0`, so the OS assigns a free port.
- The selected URL is written to the application log at startup.
- A random per-process token is required in the `X-Southside-Token` header.
- `HttpBackend` implements the same `MusicServiceBackend` interface over HTTP.
- The server stops from the exit handler in `src/main.py`.

## Endpoints

| Method | Path      | Auth  | Purpose                                 |
| ------ | --------- | ----- | --------------------------------------- |
| GET    | `/health` | no    | Liveness probe                          |
| POST   | `/rpc`    | token | Invoke one `MusicServiceBackend` method |

`POST /rpc` request body:

```json
{ "method": "searchSong", "args": ["query", 0, 30], "kwargs": {} }
```

- Success: `{"ok": true, "result": ...}`
- Backend failure: HTTP 200 with
  `{"ok": false, "type": "ValueError", "error": "..."}`
- Invalid request or unknown method: HTTP 400
- Missing or wrong token: HTTP 403

Only public methods declared on `MusicServiceBackend` are callable. The
allowlist is derived from the abstract class, so adding an interface method
extends the API automatically.

## Wire encoding

Arguments and results use the tagged JSON encoding in
`src/core/api_codec.py`:

- dataclasses -> `{"__type__": "TrackDetailInfo", "value": {...}}`
- `SongStorable` -> `{"__type__": "SongStorable", "value": {...}}`
- `datetime` -> ISO-8601 marker
- `bytes` -> base64 marker
- lists and tuples -> JSON arrays; string-keyed dicts -> JSON objects

Media bytes are not proxied. The API returns cover and audio URLs; the client
downloads those URLs directly.

## Boundary rules

- `src/ncm/**` contains the NetEase protocol implementation.
- `src/core/netease_backend.py` is the only production adapter that imports it.
- `src/core/api_server.py` hosts the adapter over loopback HTTP.
- `src/core/http_backend.py` is the client-side proxy.
- `src/main.py` is the composition root: it starts the server and installs the
  HTTP backend.
- `tests/test_frontend_backend_separation.py` enforces that `src/core`,
  `src/views`, and `src/services` never import `ncm` or
  `core.netease_backend`, never call `initBackend`, and never call NetEase data
  endpoints directly.

## Tests

- `tests/test_api_codec.py` - wire encoding round trips.
- `tests/test_api_server.py` - authentication, dispatch, errors, ephemeral
  ports.
- `tests/test_http_backend.py` - every `MusicServiceBackend` method over HTTP,
  argument defaults, and error propagation.
- `tests/test_frontend_backend_separation.py` - architectural boundary.
