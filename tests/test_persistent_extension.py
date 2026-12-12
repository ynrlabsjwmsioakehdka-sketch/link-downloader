"""End-to-end loopback authorization checks, no production state or browser profiles."""
from http.client import HTTPConnection
import hmac
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
import unittest
from unittest.mock import patch

from app import extension_host as ext

LINK = 'https://www.bilibili.com/video/BV1GJ411x7h7'


class Enrollment(unittest.TestCase):
    def setUp(self):
        self.links, self.prompts = [], []
        self.token = secrets.token_urlsafe(32)
        self.client = ext.fingerprint(self.token)
        self.store = ext.MemoryStore()
        self.restart()

    def restart(self):
        if hasattr(self, 'host'):
            self.host.close()
        self.host = ext.serve(self.links.append, lambda *args: self.prompts.append(args),
                              store=self.store, port=0)
        self.addCleanup(self.host.close)

    def post(self, endpoint, data, token=None, origin=None):
        conn = HTTPConnection('127.0.0.1', self.host.port, timeout=3)
        headers = {'Origin': origin or self.host.origin, 'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        try:
            conn.request('POST', '/v1/'+endpoint, json.dumps(data), headers)
            response = conn.getresponse()
            raw = response.read()
            self.assertNotIn(self.token.encode('ascii'), raw)
            return response.status, json.loads(raw or b'{}')
        finally:
            conn.close()

    def enroll(self, token=None):
        token = token or self.token
        self.assertEqual(self.post('authorize', dict(token=token))[0], 202)
        self.assertEqual(self.prompts[-1], (ext.EXTENSION_ID, ext.fingerprint(token)))
        self.assertTrue(self.host.approve(ext.fingerprint(token), True))

    def probe(self):
        challenge = secrets.token_urlsafe(32)
        status, data = self.post('discover', dict(challenge=challenge, client=self.client))
        if status == 200:
            self.assertEqual(data, dict(proof=hmac.new(self.token.encode(), challenge.encode(), 'sha256').hexdigest()))
        return status

    def test_reconnect_and_revoke(self):
        self.assertEqual(self.probe(), 401)
        self.enroll()
        self.restart()
        self.assertFalse(self.host.snapshot()[0]['online'])
        self.assertEqual(self.probe(), 200)
        self.assertEqual(self.post('pair', {}, self.token)[0], 204)
        self.assertTrue(self.host.snapshot()[0]['online'])
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(self.post('link', dict(url=LINK), self.token)[0], 202)
        self.assertTrue(self.host.revoke(ext.EXTENSION_ID, self.client))
        self.assertEqual(self.probe(), 403)
        self.restart()
        self.assertEqual(self.post('link', dict(url=LINK), self.token)[0], 403)
        self.assertEqual(self.links, [LINK])

    def test_pending_deny_and_foreign_origin(self):
        for origin in ('https://www.bilibili.com', 'null', 'chrome-extension://' + 'b'*32):
            self.assertEqual(self.post('authorize', dict(token=self.token), origin=origin)[0], 403)
        self.assertFalse(self.prompts)
        for _ in range(3):
            self.assertEqual(self.post('authorize', dict(token=self.token))[0], 202)
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(self.probe(), 202)
        self.assertEqual(self.post('link', dict(url=LINK), self.token)[0], 403)
        self.assertTrue(self.host.approve(self.client, False))
        self.assertEqual(self.probe(), 403)
        self.assertFalse(self.host.approve(self.client, True))
        self.assertFalse(self.store.records)

    def test_profiles_do_not_share_access(self):
        self.enroll()
        other = secrets.token_urlsafe(32)
        self.enroll(other)
        self.assertEqual(len(self.host.snapshot()), 2)
        self.host.close()
        self.assertTrue(self.host.revoke(ext.EXTENSION_ID, self.client))
        self.restart()
        self.assertEqual(self.post('pair', {}, self.token)[0], 403)
        self.assertEqual(self.post('pair', {}, other)[0], 204)
        self.assertEqual(self.post('link', dict(url=LINK), other, 'https://x.com')[0], 403)

    def test_expiry_and_persistence_failure(self):
        self.post('authorize', dict(token=self.token))
        with patch.object(time, 'monotonic', return_value=time.monotonic()+124):
            self.assertFalse(self.host.approve(self.client, True))
        self.restart()
        self.post('authorize', dict(token=self.token))
        with patch.object(self.store, 'save', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.host.approve(self.client, True)
        self.assertEqual(self.post('pair', {}, self.token)[0], 403)
        self.assertFalse(self.host.snapshot())

    @unittest.skipUnless(os.name == 'nt', 'Windows user-bound storage')
    def test_dpapi_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'grants.bin'
            self.store = ext.ProtectedStore(path)
            self.restart()
            self.enroll()
            self.assertNotIn(self.token.encode(), path.read_bytes())
            self.store = ext.ProtectedStore(path)
            self.restart()
            self.assertEqual(self.probe(), 200)
            self.host.close()
            path.write_bytes(b'VDS0{}')
            with self.assertRaises(ValueError):
                self.store.load()
