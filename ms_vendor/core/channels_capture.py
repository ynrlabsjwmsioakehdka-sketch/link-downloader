"""Local, bounded WeChat media capture.

The media getter hook is adapted from putyy/res-downloader (Apache-2.0).
Unlike a general traffic recorder, only three exact WeChat hosts are inspected;
other CONNECT traffic is relayed unchanged. No request headers are recorded.
"""
import atexit
import hashlib
import json
import re
import select
import socket
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import requests

INSPECT_HOSTS = frozenset({'channels.weixin.qq.com', 'res.wx.qq.com', 'wxapp.tc.qq.com'})
CAPTURE_PATH = '/material-downloader/capture'
MAX_BODY = 24 * 1024 * 1024


def normalize_media(value):
    """Keep only video metadata. Never retain page cookies or unrelated JSON."""
    if not isinstance(value, dict):
        return None
    obj = value.get('objectDesc') or value
    media = obj.get('media') or []
    if not isinstance(media, list) or not media or not isinstance(media[0], dict):
        return None
    item = media[0]
    url = item.get('url') or ''
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not (
        parts.hostname == 'finder.video.qq.com' or (parts.hostname or '').endswith('.finder.video.qq.com')
    ) or item.get('mediaType') == 9:
        return None
    token = item.get('urlToken') or ''
    if token and not isinstance(token, str):
        return None
    url += token
    key = item.get('decodeKey')
    if key is not None and not re.fullmatch(r'\d{1,20}', str(key)):
        return None
    return {'id': hashlib.sha256(url.encode()).hexdigest()[:20],
            'title': str(obj.get('description') or '视频号视频')[:500],
            'url': url, 'decode_key': str(key) if key is not None else None,
            'cover': item.get('coverUrl') or '', 'size': item.get('fileSize') or 0,
            'captured_at': time.time()}


def inject_getter(text, capture_token):
    """Capture only the objectDesc media getter used by the WeChat player."""
    endpoint = 'https://wxapp.tc.qq.com' + CAPTURE_PATH + '?token=' + capture_token
    send = ('try{const __d=this.objectDesc;const __u=__d?.media?.[0]?.url;'
            'const __s=window.__materialCaptureSeen||(window.__materialCaptureSeen=new Set());'
            'if(__u&&!__s.has(__u)){__s.add(__u);fetch(' + json.dumps(endpoint) +
            ',{method:"POST",mode:"no-cors",body:JSON.stringify(this.objectDesc)})'
            '.catch(()=>{});}}catch(__captureError){}')
    return re.sub(r'get\s*media\(\)\s*\{', lambda m: m.group() + send, text)


class CaptureService:
    def __init__(self):
        self.lock = threading.RLock()
        self.items = {}
        self.server = None
        self.lease = None
        self.token = ''
        self.expires = 0
        self.script_hits = 0
        self.last_error = ''
        atexit.register(self.stop)

    def status(self):
        with self.lock:
            return {'running': self.server is not None, 'port': self.server.server_port if self.server else None,
                    'expires_at': self.expires, 'script_hits': self.script_hits,
                    'error': self.last_error,
                    'items': [{k: v for k, v in item.items() if k not in ('url', 'decode_key')}
                              for item in self.items.values()]}

    def accept(self, value):
        item = normalize_media(value)
        if not item:
            return False
        with self.lock:
            self.items[item['id']] = item
            while len(self.items) > 100:
                self.items.pop(next(iter(self.items)))
        return True

    def get(self, item_id):
        with self.lock:
            item = self.items.get(item_id)
            if not item or time.time() - item['captured_at'] > 3600:
                raise ValueError('采集结果不存在或已过期，请重新播放视频')
            return dict(item)

    def start(self):
        from ms_vendor.core.capture_windows import WindowsCaptureLease
        with self.lock:
            if self.server:
                return self.status()
            self.lease = WindowsCaptureLease(INSPECT_HOSTS)
            self.token = self.lease.token
            service = self

            class Handler(BaseHTTPRequestHandler):
                protocol_version = 'HTTP/1.1'

                def log_message(self, *_args):
                    pass

                def do_CONNECT(self):
                    try:
                        host, port = self.path.rsplit(':', 1)
                        if int(port) != 443:
                            self.send_error(403)
                            return
                        if host not in INSPECT_HOSTS:
                            service.tunnel(self, host, int(port))
                            return
                        self.send_response(200, 'Connection established')
                        self.end_headers()
                        self.wfile.flush()
                        self.connection = service.lease.context(host).wrap_socket(self.connection, server_side=True)
                        self.connection.settimeout(35)
                        self.rfile = self.connection.makefile('rb')
                        self.wfile = self.connection.makefile('wb')
                        self.tls_host = host
                        self.close_connection = False
                        while not self.close_connection:
                            self.handle_one_request()
                    except (OSError, ValueError):
                        self.close_connection = True

                def do_GET(self):
                    service.forward(self)

                do_POST = do_GET
                do_OPTIONS = do_GET
                do_HEAD = do_GET
                do_PUT = do_GET
                do_DELETE = do_GET
                do_PATCH = do_GET

            try:
                self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
                self.server.daemon_threads = True
                self.expires = time.time() + 900
                threading.Thread(target=self.server.serve_forever, daemon=True).start()
                self.lease.activate(self.server.server_port, self.expires)
                self.last_error = ''
            except Exception:
                self.stop()
                raise
            active_token = self.token
            timer = threading.Timer(900, lambda: self.stop_if_current(active_token))
            timer.daemon = True
            timer.start()
            return self.status()

    def stop_if_current(self, token):
        with self.lock:
            if token == self.token:
                self.stop()

    def stop(self):
        with self.lock:
            if self.lease:
                try:
                    self.lease.restore()
                except Exception as exc:
                    self.last_error = '恢复代理失败：' + str(exc)
                    return  # Keep forwarding traffic rather than breaking the network.
                self.lease = None
            if self.server:
                self.server.shutdown()
                self.server.server_close()
                self.server = None
            self.last_error = ''

    def tunnel(self, handler, host, port):
        upstream = self.lease.upstream
        if upstream:
            proxy = urlsplit(upstream)
            target = socket.create_connection((proxy.hostname, proxy.port or 80), timeout=15)
            target.sendall(f'CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n'.encode())
            head = bytearray()
            while b'\r\n\r\n' not in head and len(head) < 16384:
                chunk = target.recv(1)
                if not chunk:
                    break
                head.extend(chunk)
            if b' 200 ' not in head.split(b'\r\n')[0]:
                target.close()
                raise OSError('上游代理拒绝连接')
        else:
            target = socket.create_connection((host, port), timeout=15)
        handler.send_response(200, 'Connection established')
        handler.end_headers()
        handler.wfile.flush()
        handler.close_connection = True
        with target:
            sockets = [target, handler.connection]
            while True:
                readable, _, _ = select.select(sockets, [], [], 30)
                if not readable:
                    break
                for source in readable:
                    chunk = source.recv(65536)
                    if not chunk:
                        return
                    (target if source is handler.connection else handler.connection).sendall(chunk)

    def forward(self, handler):
        try:
            host = getattr(handler, 'tls_host', '')
            url = 'https://' + host + handler.path if host else handler.path
            parts = urlsplit(url)
            if parts.scheme not in ('http', 'https'):
                handler.send_error(400)
                return
            if handler.headers.get('Transfer-Encoding'):
                handler.send_error(411)
                return
            size = int(handler.headers.get('Content-Length') or 0)
            if not 0 <= size <= MAX_BODY:
                handler.send_error(413)
                return
            body = handler.rfile.read(size) if size else None
            if parts.hostname == 'wxapp.tc.qq.com' and parts.path == CAPTURE_PATH:
                from urllib.parse import parse_qs
                from secrets import compare_digest
                supplied = parse_qs(parts.query).get('token', [''])[0]
                if not compare_digest(supplied, self.token):
                    handler.send_error(403)
                    return
                self.accept(json.loads(body or b'{}'))
                handler.send_response(204)
                handler.send_header('Content-Length', '0')
                handler.end_headers()
                return
            headers = {k: v for k, v in handler.headers.items() if k.lower() not in {
                'host', 'connection', 'proxy-connection', 'proxy-authorization', 'accept-encoding', 'content-length'}}
            headers['Accept-Encoding'] = 'identity'
            with requests.Session() as session:
                session.trust_env = False
                if self.lease.upstream:
                    session.proxies = {'http': self.lease.upstream, 'https': self.lease.upstream}
                with session.request(handler.command, url, headers=headers, data=body,
                                     timeout=(15, 45), allow_redirects=False, stream=True) as response:
                    rewrite = parts.hostname in INSPECT_HOSTS and (
                        '.js' in parts.path or 'text/html' in response.headers.get('Content-Type', ''))
                    if rewrite and response.status_code == 200:
                        data = response.raw.read(MAX_BODY + 1, decode_content=True)
                        if len(data) > MAX_BODY:
                            raise ValueError('页面资源过大，已停止处理')
                        text = data.decode('utf-8', errors='replace')
                        if '.js' in parts.path:
                            updated = inject_getter(text, self.token)
                            if updated != text:
                                self.script_hits += 1
                            text = updated
                        # Force the player's JS to reload while a capture session is active.
                        text = re.sub(r'\.js(["\'])', '.js?material_capture=' + self.token + r'\1', text)
                        data = text.encode('utf-8')
                    else:
                        data = None
                    handler.send_response(response.status_code)
                    for key, value in response.headers.items():
                        if key.lower() not in {'content-length', 'content-encoding', 'transfer-encoding',
                                               'connection', 'cache-control', 'etag'}:
                            handler.send_header(key, value)
                    handler.send_header('Connection', 'close')
                    handler.send_header('Cache-Control', 'no-store')
                    if data is not None:
                        handler.send_header('Content-Length', str(len(data)))
                    handler.end_headers()
                    handler.close_connection = True
                    if handler.command != 'HEAD':
                        if data is not None:
                            handler.wfile.write(data)
                        else:
                            for chunk in response.iter_content(65536):
                                handler.wfile.write(chunk)
        except (requests.RequestException, OSError, ValueError):
            handler.close_connection = True
            try:
                handler.send_error(502, 'Local capture forwarding failed')
            except OSError:
                pass


capture_service = CaptureService()
