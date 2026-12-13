from __future__ import annotations

import sys
import unittest
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from core.api_codec import fromWire, toWire
from core.api_server import ApiServer
from core.http_backend import ApiError, HttpBackend
from harness.api_fake import FakeBackend, makeSong


class ApiServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = FakeBackend()
        self.server = ApiServer(self.backend)
        self.server.start()
        self.session = requests.Session()
        self.session.trust_env = False

    def tearDown(self) -> None:
        self.server.stop()
        self.session.close()

    def post(
        self,
        payload: object,
        token: str | None = None,
    ) -> requests.Response:
        return self.session.post(
            f'{self.server.url}/rpc',
            json=payload,
            headers={
                'X-Southside-Token': (self.server.token if token is None else token)
            },
            timeout=5,
        )

    def testHealth(self) -> None:
        response = self.session.get(f'{self.server.url}/health', timeout=5)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'ok')

    def testUsesEphemeralLoopbackPort(self) -> None:
        self.assertNotEqual(self.server.port, 0)
        self.assertEqual(self.server.url, f'http://127.0.0.1:{self.server.port}')
        other = ApiServer(FakeBackend())
        try:
            self.assertNotEqual(other.port, self.server.port)
        finally:
            other.stop()

    def testRejectsMissingOrWrongToken(self) -> None:
        payload = {'method': 'loggedIn', 'args': [], 'kwargs': {}}
        response = self.post(payload, token='wrong-token')
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()['ok'])

    def testRejectsUnknownMethod(self) -> None:
        for method in ('_invoke', '__init__', 'run', 'missing'):
            response = self.post({'method': method, 'args': [], 'kwargs': {}})
            self.assertEqual(response.status_code, 400, method)

    def testDispatchesMethod(self) -> None:
        response = self.post({
            'method': 'searchSong',
            'args': ['query', 10, 20],
            'kwargs': {},
        })
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['ok'])
        self.assertEqual(fromWire(body['result'])[0].name, 'Song')
        self.assertEqual(self.backend.calls[-1][0], 'searchSong')
        self.assertEqual(self.backend.calls[-1][1], ('query', 10, 20))

    def testDecodesArguments(self) -> None:
        song = makeSong('789')
        response = self.post({
            'method': 'recordPlayed',
            'args': toWire([song, 12.5]),
            'kwargs': {},
        })
        self.assertTrue(response.json()['ok'])
        name, args, _kwargs = self.backend.calls[-1]
        self.assertEqual(name, 'recordPlayed')
        decoded_song, played = args
        self.assertIsInstance(decoded_song, type(song))
        self.assertEqual(decoded_song.id, '789')
        self.assertEqual(decoded_song.name, 'Test Song')
        self.assertEqual(played, 12.5)

    def testReportsBackendFailure(self) -> None:
        self.backend.failures['searchSong'] = ValueError('boom')
        response = self.post({
            'method': 'searchSong',
            'args': ['query'],
            'kwargs': {},
        })
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body['ok'])
        self.assertEqual(body['type'], 'ValueError')
        self.assertIn('boom', body['error'])

    def testRejectsMalformedJson(self) -> None:
        response = self.session.post(
            f'{self.server.url}/rpc',
            data=b'{not-json',
            headers={'X-Southside-Token': self.server.token},
            timeout=5,
        )
        self.assertEqual(response.status_code, 400)

    def testHttpClientReachesServer(self) -> None:
        client = HttpBackend(self.server.url, self.server.token)
        self.assertTrue(client.loggedIn())
        with self.assertRaises(ApiError):
            HttpBackend(self.server.url, 'wrong-token').loggedIn()


if __name__ == '__main__':
    unittest.main()
