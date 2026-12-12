"""Desktop-only receiver tests using loopback, an ephemeral port and no browser profile."""
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import threading
import time
import unittest

from app.extension_host import canonical_url, start

EXTENSION_ID = 'abcdefghijklmnop' * 2
URL = 'https://www.bilibili.com/video/BV1GJ411x7h7'
DATA = {'url': URL + '/?p=2&src=ignored#fragment'}


class LinkRules(unittest.TestCase):
    def test_direct_works_retain_only_identity(self):
        for raw, expected in [
            (DATA['url'], URL + '?p=2'),
            ('https://www.douyin.com/recommend?modal_id=7616399587141737704',
             'https://www.douyin.com/video/7616399587141737704'),
            ('https://www.douyin.com/note/7616399587141737704?from=test',
             'https://www.douyin.com/note/7616399587141737704'),
            ('https://www.xiaohongshu.com/discovery/item/0123456789abcdef01234567?from=test',
             'https://www.xiaohongshu.com/explore/0123456789abcdef01234567'),
            ('https://www.doubao.com/thread/xLe1rLj2Coi0cCwob?foo=1',
             'https://www.doubao.com/thread/xLe1rLj2Coi0cCwob'),
            ('https://www.doubao.com/video-sharing?share_id=1234&video_id=v456&unknown=test',
             'https://www.doubao.com/video-sharing?video_id=v456&share_id=1234'),
            ('https://www.youtube.com/shorts/01234567890?list=test',
             'https://www.youtube.com/watch?v=01234567890'),
            ('https://x.com/sample/status/123456789/photo/1', 'https://x.com/sample/status/123456789'),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(canonical_url(raw), expected)
                self.assertEqual(canonical_url(expected), expected)

    def test_unknown_links_and_ambiguous_targets_are_not_forwarded(self):
        for raw in (None, 'http://www.douyin.com/note/7616399587141737704',
                    'https://www.bilibili.com/', 'https://www.bilibili.com.e.invalid/video/BV1GJ411x7h7',
                    URL + '?p=1&p=3', 'https://www.youtube.com/watch?v=123',
                    'https://x.com/notifications', 'https://www.doubao.com/video-sharing?share_id=1234',
                    'https://www.youtube.com:9000/watch?v=01234567890',
                    'https://name@www.bilibili.com/video/BV1GJ411x7h7',
                    URL + '\n', URL + '?' + 'z' * 4000, URL + '?q=' + '&q=1'*64):
            self.assertIsNone(canonical_url(raw))

    def test_minimal_manifest(self):
        root = Path(__file__).resolve().parents[1] / 'extension'
        metadata = json.loads((root / 'manifest.json').read_text('utf8'))
        self.assertEqual(metadata['manifest_version'], 3)
        self.assertEqual(set(metadata['permissions']), {'contextMenus', 'alarms'})
        import base64
        import hashlib
        from app.extension_host import EXTENSION_ID as expected
        digest = hashlib.sha256(base64.b64decode(metadata['key'], validate=True)).hexdigest()
        self.assertEqual(''.join(chr(97+int(c,16)) for c in digest[:32]), expected)
        self.assertEqual(metadata['host_permissions'], ['http://127.0.0.1/*'])
        self.assertEqual(len(metadata['content_scripts'][0]['matches']), 6)
        self.assertNotIn('externally_connectable', metadata)
        for name in (metadata['background']['service_worker'], metadata['action']['default_popup'],
                     *metadata['content_scripts'][0]['js']):
            self.assertTrue((root / name).is_file())


class ReceiverTest(unittest.TestCase):
    def setUp(self):
        self.accepted = []
        self.host = start(EXTENSION_ID, lambda url: self.accepted.append((url, threading.get_ident())), port=0)
        self.addCleanup(self.host.close)

    def request(self, body=DATA, *, path='/v1/link', method='POST', **headers):
        fields = {'Authorization': 'Bearer ' + self.host.token,
                  'Content-Type': 'application/json', 'Origin': self.host.origin}
        fields.update(headers)
        client = HTTPConnection('127.0.0.1', self.host.port, timeout=2)
        try:
            client.request(method, path, body if isinstance(body, bytes) else json.dumps(body),
                           {k: v for k, v in fields.items() if v is not None})
            resp = client.getresponse()
            self.assertNotIn(self.host.token.encode(), resp.read())
            return resp.status, dict(resp.getheaders())
        finally:
            client.close()

    def test_handshake_and_link(self):
        self.assertEqual(self.host.server.server_address[0], '127.0.0.1')
        code, headers = self.request(method='OPTIONS', Authorization=None,
                                     **{'Access-Control-Request-Method': 'POST'})
        self.assertEqual(code, 204)
        self.assertEqual(headers['Access-Control-Allow-Origin'], 'chrome-extension://' + EXTENSION_ID)
        self.assertEqual(self.request({}, path='/v1/pair')[0], 204)
        self.assertFalse(self.accepted)
        self.assertEqual(self.request()[0], 202)
        self.assertEqual(len(self.accepted), 1)
        self.assertEqual(self.accepted[0][0], URL + '?p=2')
        self.assertNotEqual(self.accepted[0][1], threading.get_ident())

    def test_invalid_pairing_and_origin(self):
        for bad_id in ('', EXTENSION_ID[:31], 'q' * 32, EXTENSION_ID.upper()):
            with self.assertRaises(ValueError):
                start(bad_id, self.accepted.append, port=0)
        for args in ({'Authorization': None}, {'Authorization': 'Bearer expired'},
                     {'Host': 'localhost'}, {'Origin': None}, {'Origin': 'https://example.invalid'},
                     {'Origin': 'chrome-extension://' + 'a' * 32}):
            code, fields = self.request(**args)
            self.assertEqual(code, 403)
            if 'Origin' in args:
                self.assertNotIn('Access-Control-Allow-Origin', fields)
        self.assertFalse(self.accepted)

    def test_no_commands_headers_or_arbitrary_metadata(self):
        for data, code in [({'url': URL, 'title': 'not used'}, 400), ([URL], 400),
                           ({'url': 'https://example.invalid/'}, 422), (b'{"url":"a","url":"b"}', 400),
                           (b'null', 400), (b'{', 400), (b'a' * 4097, 413)]:
            self.assertEqual(self.request(data)[0], code)
        self.assertEqual(self.request(**{'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.request(Cookie='sample=discard')[0], 415)
        self.assertEqual(self.request(path='/v1/link?debug=1')[0], 404)
        self.assertFalse(self.accepted)

    def test_bounded_and_stale_session(self):
        for _ in range(8):
            self.assertEqual(self.request()[0], 202)
        self.assertEqual(self.request()[0], 429)
        old = self.host.token
        port = self.host.port
        self.host.close()
        self.assertFalse(self.host.thread.is_alive())
        self.host = start(EXTENSION_ID, self.accepted.append, port=port)
        self.addCleanup(self.host.close)
        self.assertNotEqual(old, self.host.token)
        self.assertEqual(self.request(Authorization='Bearer ' + old)[0], 403)
        self.assertEqual(len(self.accepted), 8)

    def test_shutdown_during_incomplete_request(self):
        with socket.create_connection(('127.0.0.1', self.host.port), timeout=2) as conn:
            conn.sendall(b'POST /v1/link HTTP/1.1\r\n')
            time.sleep(.04)
            self.host.close()
        self.assertFalse(self.host.thread.is_alive())
        self.assertFalse(self.accepted)
