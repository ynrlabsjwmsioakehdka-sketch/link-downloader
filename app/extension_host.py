"""Loopback-only desktop receiver. Every browser profile needs a separate local approval."""
from __future__ import annotations

import hmac
import hashlib
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re
import secrets
import socket
from socketserver import TCPServer
import threading
import time
from urllib.parse import parse_qs, urlsplit

PORT = 18766
EXTENSION_ID = 'jalekcplkfjhinahiinccebednedmhmp'
_TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
_CLIENT = re.compile(r'[0-9a-f]{24}')
_PATHS = ('/v1/discover', '/v1/authorize', '/v1/pair', '/v1/link')
MAX_BYTES = 4096
_ID = re.compile(r'[a-p]{32}')
_BILI = re.compile(r'/video/(BV[0-9A-Za-z]{10}|av[0-9]{1,20})/?')
_NOTE = re.compile(r'/(?:explore|discovery/item|search_result)/([0-9a-fA-F]{24})/?')
_X = re.compile(r'/(?:[A-Za-z0-9_]{1,15}|i/web)/status/[0-9]{1,22}(?:/(?:video|photo)/[0-9])?/?')
_YT = r'[a-zA-Z0-9_-]{11}'


def canonical_url(raw):
    """Only direct work links. Reconstruct from known components to discard incidental query data."""
    if not isinstance(raw, str) or len(raw) > 3072 or not raw.startswith('https://'):
        return None
    if re.search(r'[\x00-\x20\x7f\\]', raw):
        return None
    try:
        parsed = urlsplit(raw)
        host = parsed.netloc.lower()
        path = parsed.path
        query = parse_qs(parsed.query, max_num_fields=64)
    except (ValueError, UnicodeError):
        return None

    def field(key, pattern):
        vals = query.get(key, ())
        if len(vals) == 1 and re.fullmatch(pattern, vals[0]):
            return vals[0]

    if host == 'www.bilibili.com' and (match := _BILI.fullmatch(path)):
        part = field('p', r'[1-9][0-9]{0,4}')
        if 'p' in query and not part:
            return None
        return 'https://www.bilibili.com/video/' + match[1] + (f'?p={part}' if part else '')
    if host == 'www.douyin.com':
        if re.fullmatch(r'/(video|note)/[0-9]{12,22}/?', path):
            return 'https://www.douyin.com' + path.rstrip('/')
        if video := field('modal_id', r'[0-9]{12,22}'):
            return 'https://www.douyin.com/video/' + video
    if host == 'www.xiaohongshu.com' and (match := _NOTE.fullmatch(path)):
        return 'https://www.xiaohongshu.com/explore/' + match[1]
    if host == 'www.doubao.com':
        if re.fullmatch(r'/(thread|s)/[A-Za-z0-9_-]{1,128}/?', path):
            return 'https://www.doubao.com' + path.rstrip('/')
        if path == '/video-sharing' and (video := field('video_id', r'[A-Za-z0-9_-]{1,128}')):
            share = field('share_id', r'[A-Za-z0-9_-]{1,128}')
            return 'https://www.doubao.com/video-sharing?video_id=' + video + (f'&share_id={share}' if share else '')
    if host == 'www.youtube.com':
        if path == '/watch' and (video := field('v', _YT)):
            return 'https://www.youtube.com/watch?v=' + video
        if match := re.fullmatch(fr'/(?:shorts|live)/({_YT})/?', path):
            return 'https://www.youtube.com/watch?v=' + match[1]
    if host == 'x.com' and _X.fullmatch(path):
        return 'https://x.com' + re.sub(r'/(?:video|photo)/[0-9]$', '', path.rstrip('/'))
    return None


class _HTTP(HTTPServer):
    """One bounded, short-lived request at a time. Never listen outside IPv4 loopback."""
    # On POSIX the server can otherwise remain blocked by its own TIME_WAIT
    # connections on restart. Windows must retain exclusive address ownership.
    allow_reuse_address = not hasattr(socket, 'SO_EXCLUSIVEADDRUSE')
    request_queue_size = 6

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer.server_bind resolves a hostname, which can block startup on Windows.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def get_request(self):
        conn, peer = super().get_request()
        conn.settimeout(1.5)
        self.active = conn
        if self.receiver.closed.is_set():
            conn.close()
            raise OSError('closed')
        return conn, peer

    def close_request(self, request):
        self.active = None
        super().close_request(request)

    def handle_error(self, request, client_address):
        # Browser closes and interrupted writes must not log headers, URLs or pairing material.
        pass


class _Request(BaseHTTPRequestHandler):
    server_version = 'Wanxiang'
    sys_version = ''

    def log_message(self, *args):
        pass

    def _origin_ok(self):
        return (self.client_address[0] == '127.0.0.1' and
                self.headers.get_all('Host') == [f'127.0.0.1:{self.server.server_port}'] and
                self.headers.get_all('Origin') == [self.server.receiver.origin])

    def _reply(self, status, data=None):
        body = json.dumps(data, separators=(',', ':')).encode('ascii') if data else b''
        self.close_connection = True
        self.send_response(status)
        if self._origin_ok():
            self.send_header('Access-Control-Allow-Origin', self.server.receiver.origin)
            self.send_header('Vary', 'Origin')
            if self.command == 'OPTIONS':
                self.send_header('Access-Control-Allow-Methods', 'POST')
                self.send_header('Access-Control-Allow-Headers', 'authorization, content-type')
        self.send_header('Cache-Control', 'no-store')
        if body:
            self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        if body:
            self.wfile.write(body)
        # On Windows a close with unread bytes can reset even an already written
        # preflight or error response. Discard one bounded, unparsed body only.
        sizes = self.headers.get_all('Content-Length', [])
        if (not getattr(self, '_read_payload', False) and len(sizes) == 1
                and re.fullmatch('[0-9]{1,4}', sizes[0]) and 0 < int(sizes[0]) <= MAX_BYTES * 2):
            try:
                self.connection.settimeout(0.05)
                self.rfile.read1(int(sizes[0]))
            except OSError:
                pass

    def do_OPTIONS(self):
        ok = (self._origin_ok() and self.path in _PATHS and
              self.headers.get_all('Access-Control-Request-Method') == ['POST'])
        self._reply(204 if ok else 403)

    def do_POST(self):
        api = self.server.receiver
        if not self._origin_ok():
            return self._reply(403)
        auth = self.headers.get_all('Authorization', [])
        if self.path not in _PATHS:
            return self._reply(404)
        handshake = self.path in ('/v1/authorize', '/v1/discover')
        if handshake:
            if auth or api.on_authorize is None:
                return self._reply(403)
        elif len(auth) != 1 or not api.valid(auth[0]):
            return self._reply(403)
        if (self.headers.get_all('Content-Type') != ['application/json'] or
                any(key in self.headers for key in ('Cookie', 'Transfer-Encoding', 'Content-Encoding'))):
            return self._reply(415)
        sizes = self.headers.get_all('Content-Length', [])
        if len(sizes) != 1 or not re.fullmatch('[0-9]{1,4}', sizes[0]) or not 0 < int(sizes[0]) <= MAX_BYTES:
            return self._reply(413)
        try:
            self._read_payload = True
            body = self.rfile.read(int(sizes[0]))
            if len(body) != int(sizes[0]):
                return self._reply(400)
            # Preserve every key so a repeated "url" or an unrecognized field never gets forwarded.
            payload = json.loads(body.decode('utf8'), object_pairs_hook=lambda pairs: tuple(pairs))
        except (ValueError, RecursionError, UnicodeError):
            return self._reply(400)
        if handshake:
            if not isinstance(payload, tuple) or not all(isinstance(v, str) for _, v in payload):
                return self._reply(400)
            fields = dict(payload)
            if len(fields) != len(payload):
                return self._reply(400)
            if self.path == '/v1/authorize':
                if fields.keys() != {'token'} or not _TOKEN.fullmatch(fields['token']):
                    return self._reply(400)
                return self._reply(api.request_permission(fields['token']))
            if (fields.keys() != {'client','challenge'} or not _CLIENT.fullmatch(fields['client'])
                    or not _TOKEN.fullmatch(fields['challenge'])):
                return self._reply(400)
            return self._reply(*api.discover(**fields))
        if self.path == '/v1/pair':
            if not api.valid(auth[0], seen=True):
                return self._reply(403)
            return self._reply(204 if payload == () else 400)
        if not isinstance(payload, tuple) or len(payload) != 1 or payload[0][0] != 'url':
            return self._reply(400)
        link = canonical_url(payload[0][1])
        if not link:
            return self._reply(422)
        now = time.monotonic()
        api.recent = [stamp for stamp in api.recent if now - stamp < 10]
        if len(api.recent) >= 8:
            return self._reply(429)
        if api.closed.is_set():
            return self._reply(503)
        self._reply(api.send_link(auth[0], link, now))


def fingerprint(token):
    return hashlib.sha256(token.encode('ascii')).hexdigest()[:24]


class MemoryStore:
    """Only for isolated tests and ephemeral receivers."""
    def __init__(self):
        self.records = {}

    def load(self):
        return self.records.copy()

    def save(self, records):
        self.records = records.copy()


class ProtectedStore:
    """Fail closed on damaged or unprotected data, including in development builds."""
    def __init__(self, path=None):
        from . import secure_store
        from .config import DATA
        if not secure_store.available():
            raise OSError('当前环境不支持系统加密存储')
        self.path = Path(path) if path else Path(DATA) / 'browser-grants.bin'

    def load(self):
        from . import secure_store
        try:
            blob = self.path.read_bytes()
        except FileNotFoundError:
            return {}
        if not blob.startswith(secure_store.MAGIC) or len(blob) > 65536:
            raise ValueError('无法读取浏览器授权')
        data = json.loads(secure_store.unprotect(blob))
        if not isinstance(data, dict) or data.get('extension') != EXTENSION_ID:
            raise ValueError('扩展标识不匹配')
        records = data.get('clients')
        if not isinstance(records, dict) or len(records) > 16 or not all(
                isinstance(v, str) and _TOKEN.fullmatch(v) and k == fingerprint(v)
                for k, v in records.items()):
            raise ValueError('授权记录无效')
        return records

    def save(self, records):
        from . import secure_store
        if not secure_store.available():
            raise OSError('系统加密服务不可用')
        secure_store.write_json(str(self.path), dict(extension=EXTENSION_ID, clients=records))


class Receiver:
    def __init__(self, extension_id, on_link, port, on_authorize=None, store=None):
        if not isinstance(extension_id, str) or not _ID.fullmatch(extension_id):
            raise ValueError('无效的扩展标识')
        if not callable(on_link):
            raise TypeError('需要链接接收方法')
        self.origin = 'chrome-extension://' + extension_id
        self.closed = threading.Event()
        self.on_link = on_link
        self.on_authorize = on_authorize
        self.recent = []
        self._lock = threading.RLock()
        self._persist = threading.Lock()
        self._store = store or MemoryStore()
        self._pending = {}
        self._refused = {}
        self._prompt_times = []
        self._seen = {}
        self._clients = {}
        self.token = ''
        server = self.server = _HTTP(('127.0.0.1', port), _Request)
        server.receiver = self
        self.port = server.server_port
        self.thread = threading.Thread(target=server.serve_forever, args=(.04,), daemon=True, name='link-inbox')
        try:
            if on_authorize is None:
                self.token = secrets.token_urlsafe(32)
                self._clients = {fingerprint(self.token): self.token}
            else:
                self._clients = self._store.load()
            self.thread.start()
        except Exception:
            server.server_close()
            raise

    def _expire(self):
        now = time.monotonic()
        for key, (_, until) in list(self._pending.items()):
            if until <= now:
                del self._pending[key]
                self._refused[key] = now + 600
        self._refused = {k: t for k, t in self._refused.items() if t > now}
        self._prompt_times = [t for t in self._prompt_times if now - t < 60]
        return now

    def request_permission(self, token):
        client = fingerprint(token)
        with self._lock:
            now = self._expire()
            if self.closed.is_set():
                return 503
            if client in self._clients:
                return 204 if hmac.compare_digest(token, self._clients[client]) else 403
            if client in self._refused:
                return 403
            if client in self._pending:
                return 202
            if self._pending or len(self._prompt_times) >= 4 or len(self._clients) >= 16:
                return 429
            self._prompt_times.append(now)
            self._pending[client] = (token, now + 120)
        try:
            self.on_authorize(EXTENSION_ID, client)
        except Exception:
            with self._lock:
                self._pending.pop(client, None)
            return 503
        return 202

    def discover(self, client, challenge):
        with self._lock:
            self._expire()
            if client in self._refused:
                return 403, None
            if client in self._pending:
                return 202, None
            token = self._clients.get(client)
            if not token or self.closed.is_set():
                return 401, None
            proof = hmac.new(token.encode('ascii'), challenge.encode('ascii'), 'sha256').hexdigest()
            return 200, {'proof': proof}

    def approve(self, request_id, allow):
        # Disk IO runs on the desktop worker, never under the GUI snapshot lock.
        with self._persist:
            with self._lock:
                now = self._expire()
                item = self._pending.get(request_id)
                if self.closed.is_set() or item is None:
                    return False
                if allow is not True:
                    self._pending.pop(request_id)
                    self._refused[request_id] = now + 600
                    return True
                updated = dict(self._clients)
                updated[request_id] = item[0]
            try:
                self._store.save(updated)
            except Exception:
                with self._lock:
                    self._pending.pop(request_id, None)
                    self._refused[request_id] = now + 600
                raise
            with self._lock:
                self._pending.pop(request_id, None)
                self._clients = updated
            return True

    def revoke(self, extension_id, client=None):
        if extension_id != EXTENSION_ID:
            return False
        with self._persist:
            with self._lock:
                ids = [k for k in self._clients if client is None or k == client]
                if not ids:
                    return False
                updated = {k: t for k, t in self._clients.items() if k not in ids}
            self._store.save(updated)
            with self._lock:
                self._clients = updated
                for key in ids:
                    self._seen.pop(key, None)
                    self._refused[key] = time.monotonic() + 600
            return True

    def snapshot(self):
        now = time.time()
        with self._lock:
            return [dict(id=EXTENSION_ID, client=client, last_seen=self._seen.get(client, 0),
                         online=not self.closed.is_set() and now-self._seen.get(client, 0) < 145)
                    for client in self._clients]

    def valid(self, auth, seen=False):
        if not auth.startswith('Bearer ') or not _TOKEN.fullmatch(auth[7:]):
            return False
        token = auth[7:]
        key = fingerprint(token)
        with self._lock:
            if self.closed.is_set() or not hmac.compare_digest(token, self._clients.get(key, '')):
                return False
            if seen:
                self._seen[key] = time.time()
            return True

    def send_link(self, auth, link, now):
        with self._lock:
            if not self.valid(auth, seen=True):
                return 403
            self.recent.append(now)
            try:
                self.on_link(link)
            except Exception:
                return 503
            return 202

    def close(self):
        with self._persist:
            if self.closed.is_set():
                return
            self.closed.set()
            with self._lock:
                self._pending.clear()
        active = getattr(self.server, 'active', None)
        if active:
            try:
                active.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=1)
        self.token = ''
        self.on_link = self.on_authorize = None


def serve(on_link, on_authorize, *, port=PORT, store=None):
    if not callable(on_authorize):
        raise TypeError('缺少本地授权回调')
    return Receiver(EXTENSION_ID, on_link, port, on_authorize, store if store is not None else ProtectedStore())


def start(extension_id, on_link, *, port=PORT):
    """Ephemeral isolated receiver for the legacy offline test harness only."""
    return Receiver(extension_id, on_link, port)
