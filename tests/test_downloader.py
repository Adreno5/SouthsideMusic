from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core import downloader


class FakeResponse:
    def __init__(
        self,
        data: bytes,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._data = data
        self.status_code = status_code
        self.headers = headers or {}

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def close(self) -> None:
        pass

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def iter_content(self, chunk_size: int = 1) -> Any:
        if not self._data:
            return
        size = max(1, chunk_size)
        for index in range(0, len(self._data), size):
            yield self._data[index : index + size]


def rangedGet(
    payload: bytes,
    calls: list[str | None],
    rejectRanges: bool = False,
):
    def get(
        url: str,
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
        stream: bool = False,
        timeout: Any = None,
    ) -> FakeResponse:
        rangeHeader = headers.get('Range') if headers else None
        calls.append(rangeHeader)
        if rangeHeader:
            if rejectRanges:
                return FakeResponse(
                    payload,
                    status_code=200,
                    headers={'content-length': str(len(payload))},
                )
            startText, endText = rangeHeader.removeprefix('bytes=').split('-')
            start = int(startText)
            end = int(endText)
            chunk = payload[start : end + 1]
            return FakeResponse(
                chunk,
                status_code=206,
                headers={
                    'content-length': str(len(chunk)),
                    'accept-ranges': 'bytes',
                    'content-range': f'bytes {start}-{end}/{len(payload)}',
                },
            )
        return FakeResponse(
            payload,
            status_code=200,
            headers={
                'content-length': str(len(payload)),
                'accept-ranges': 'bytes',
            },
        )

    return get


class DownloaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def test_download_file_uses_multiple_ranges(self) -> None:
        payload = bytes(range(256)) * (4 * 1024 * 1024 // 256)
        calls: list[str | None] = []
        destination = Path(self.temp.name) / 'model.bin'
        progress: list[float] = []
        get = rangedGet(payload, calls)
        details: list[downloader.DownloadDetail] = []
        with (
            patch.object(downloader.requests, 'get', side_effect=get),
            patch.object(downloader.cfg, 'download_concurrent_threads', 4),
        ):
            downloader.downloadFile(
                'https://example.com/model.bin',
                destination,
                progress.append,
                sha256=hashlib.sha256(payload).hexdigest(),
                size=len(payload),
                detail=details.append,
            )
        self.assertEqual(details[0].received, 0)
        self.assertEqual(details[-2].received, len(payload))
        self.assertIn('SHA256', details[-1].text)
        self.assertEqual(destination.read_bytes(), payload)
        self.assertEqual(progress[-1], 1.0)
        rangeCalls = [call for call in calls if call is not None]
        self.assertEqual(len(rangeCalls), 4)
        self.assertIsNone(calls[0])
        self.assertEqual(list(destination.parent.glob('*.part')), [])
        spans = sorted(
            (
                int(call.removeprefix('bytes=').split('-')[0]),
                int(call.removeprefix('bytes=').split('-')[1]),
            )
            for call in rangeCalls
        )
        self.assertEqual(spans[0][0], 0)
        self.assertEqual(spans[-1][1], len(payload) - 1)
        for previous, current in zip(spans, spans[1:]):
            self.assertEqual(previous[1] + 1, current[0])

    def test_download_file_falls_back_when_ranges_rejected(self) -> None:
        payload = bytes(range(256)) * (4 * 1024 * 1024 // 256)
        calls: list[str | None] = []
        destination = Path(self.temp.name) / 'model.bin'
        get = rangedGet(payload, calls, rejectRanges=True)
        routes = {'https': 'socks5h://127.0.0.1:1080'}

        def proxied(url: str, **kwargs: Any) -> FakeResponse:
            self.assertEqual(kwargs.pop('proxies'), routes)
            return get(url, **kwargs)

        with (
            patch.object(downloader.requests, 'get', side_effect=proxied),
            patch.object(downloader.cfg, 'download_concurrent_threads', 4),
        ):
            downloader.downloadFile(
                'https://example.com/model.bin',
                destination,
                sha256=hashlib.sha256(payload).hexdigest(),
                proxies=routes,
                size=len(payload),
            )
        self.assertEqual(destination.read_bytes(), payload)
        self.assertTrue(any(call is not None for call in calls))
        self.assertEqual(calls[-1], None)

    def test_download_bytes_uses_multiple_ranges(self) -> None:
        payload = bytes(range(256)) * (2 * 1024 * 1024 // 256)
        calls: list[str | None] = []
        progress: list[float] = []
        get = rangedGet(payload, calls)
        with (
            patch.object(downloader.requests, 'get', side_effect=get),
            patch.object(downloader.cfg, 'download_concurrent_threads', 4),
            patch.object(downloader.requests, 'head') as head,
        ):
            result = downloader.downloadBytes(
                'https://example.com/audio.bin',
                progress=progress.append,
            )
        self.assertEqual(result, payload)
        self.assertEqual(progress[-1], 1.0)
        self.assertEqual(len([call for call in calls if call]), 2)
        head.assert_not_called()

    def test_download_file_rejects_partial_and_bad_checksum(self) -> None:
        destination = Path(self.temp.name) / 'model.bin'
        partial = FakeResponse(
            b'partial',
            headers={'content-length': '10'},
        )
        with patch.object(downloader.requests, 'get', return_value=partial):
            with self.assertRaises(ValueError):
                downloader.downloadFile('https://example.com/model.bin', destination)
        self.assertFalse(destination.exists())
        self.assertEqual(list(destination.parent.glob('*.part')), [])
        wrong = FakeResponse(
            b'partial',
            headers={'content-length': '7'},
        )
        with patch.object(downloader.requests, 'get', return_value=wrong):
            with self.assertRaises(ValueError):
                downloader.downloadFile(
                    'https://example.com/model.bin',
                    destination,
                    sha256='0' * 64,
                )
        self.assertFalse(destination.exists())
        self.assertEqual(list(destination.parent.glob('*.part')), [])

    def test_download_stream_writes_destination(self) -> None:
        payload = b'stream payload'
        destination = Path(self.temp.name) / 'stream.bin'
        progress: list[tuple[int, int]] = []
        calls: list[str | None] = []
        get = rangedGet(payload, calls)
        with (
            patch.object(downloader.requests, 'get', side_effect=get),
            patch.object(downloader.requests, 'head') as head,
        ):
            success, total = downloader.downloadStream(
                'https://example.com/stream.bin',
                str(destination),
                lambda downloaded, size: progress.append((downloaded, size)),
            )
            head.assert_not_called()
        self.assertTrue(success)
        self.assertEqual(total, len(payload))
        self.assertEqual(destination.read_bytes(), payload)
        self.assertEqual(progress[-1], (len(payload), len(payload)))
        self.assertEqual(list(destination.parent.glob('*.part')), [])

    def test_resume_does_not_append_full_response_to_existing_prefix(self) -> None:
        destination = Path(self.temp.name) / 'stream.bin'
        payload = b'0123456789'
        for reject in (False, True):
            with self.subTest(reject=reject):
                destination.write_bytes(payload[:3])
                calls: list[str | None] = []
                with (
                    patch.object(downloader.requests, 'head'),
                    patch.object(
                        downloader.requests,
                        'get',
                        side_effect=rangedGet(payload, calls, reject),
                    ),
                ):
                    result = downloader.downloadStream(
                        'https://example.com/stream.bin', str(destination), start_byte=3
                    )
                self.assertEqual(result, (True, len(payload)))
                self.assertEqual(destination.read_bytes(), payload)
                self.assertIn('bytes=3-9', calls)

    def test_failed_download_preserves_previous_file(self) -> None:
        destination = Path(self.temp.name) / 'model.bin'
        destination.write_bytes(b'original')
        with patch.object(
            downloader.requests, 'get', return_value=FakeResponse(b'new')
        ):
            with self.assertRaises(ValueError):
                downloader.downloadFile(
                    'https://example.com/model.bin', destination, size=4
                )
        self.assertEqual(destination.read_bytes(), b'original')
        self.assertEqual(list(destination.parent.glob('*.part')), [])

    def test_download_streaming_stops_on_cancel(self) -> None:
        payload = bytes(range(30))
        response = FakeResponse(
            payload,
            headers={'content-length': str(len(payload))},
        )
        delivered: list[bytes] = []
        cancelled = {'value': False}

        def receive(chunk: bytes) -> None:
            delivered.append(chunk)
            cancelled['value'] = True

        def chunks() -> Iterator[bytes]:
            yield payload[:10]
            self.fail('Read another chunk after cancellation')

        with (
            patch.object(downloader.requests, 'get', return_value=response),
            patch.object(response, 'iter_content', return_value=chunks()),
        ):
            downloaded, total = downloader.downloadStreaming(
                'https://example.com/audio.bin',
                receive,
                cancel=lambda: cancelled['value'],
            )
        self.assertEqual(downloaded, len(delivered[0]))
        self.assertEqual(delivered, [payload[:10]])
        self.assertEqual(total, len(payload))
        self.assertEqual(len(delivered), 1)

    def test_download_streaming_rejects_incomplete_response(self) -> None:
        response = FakeResponse(b'123', headers={'content-length': '5'})
        with patch.object(downloader.requests, 'get', return_value=response):
            with self.assertRaises(ValueError):
                downloader.downloadStreaming(
                    'https://example.com/audio.bin',
                    lambda chunk: None,
                )


if __name__ == '__main__':
    unittest.main()
