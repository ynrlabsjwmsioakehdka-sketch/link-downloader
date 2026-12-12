"""Count HTTP/1.1 connections for the real multi-asset path in a disposable profile."""
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(sys.argv[1] if len(sys.argv) > 1 else '.').resolve()))
data = bytes(range(256))*8


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def handle(self):
        with contextlib.suppress(ConnectionAbortedError, ConnectionResetError):
            super().handle()

    def do_GET(self):
        self.server.ports.append(self.client_address[1])
        span = self.headers.get('Range')
        first, last = 0, len(data) - 1
        if span:
            a, b = span.removeprefix('bytes=').split('-')
            first, last = int(a), int(b) if b else last
        body = data[first:last+1]
        self.send_response(206 if span else 200)
        self.send_header('Content-Length', str(len(body)))
        if span:
            self.send_header('Content-Range', f'bytes {first}-{last}/{len(data)}')
        self.end_headers()
        self.wfile.write(body)


def measure(folder):
    from app.config import Settings
    from app.material_studio.download import Transfer
    def transfer():
        return Transfer(Settings(connections=1), folder, lambda: False, lambda *_: None, lambda *_: None)
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for reuse in (False, True):
                server.ports = []
                with transfer() as same:
                    for i in range(4):
                        target = folder / f'{reuse}_{i}.bin'
                        with contextlib.nullcontext(same) if reuse else transfer() as session:
                            session.transfer(f'http://127.0.0.1:{server.server_port}/{i}', target, {})
                        assert target.read_bytes() == data
                print('shared', reuse, 'GETs', len(server.ports), 'TCP', len(set(server.ports)))
        finally:
            server.shutdown()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ['APPDATA'] = tmp
        measure(Path(tmp))
