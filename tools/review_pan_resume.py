"""Check the Go engines from two trusted Windows release ZIPs, using an isolated loopback source.

Usage: python tools/review_pan_resume.py build/public-2.12.1 build/public-2.12.2
Each directory must contain its trusted SHA256SUMS and corresponding Windows portable ZIP.
This checks queue persistence and real multi-range transfers, not provider authentication.
"""
import argparse
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import re
import subprocess
import tempfile
import threading
import time
from zipfile import ZipFile


MIB = 1 << 20
PAYLOAD = random.Random(2122).randbytes(8 * MIB)
TASK = 'isolated-resume-check'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def unpack(folder, dest):
    (archive,) = folder.glob('WanxiangDownloader-*-windows.zip')
    with archive.open('rb') as src:
        digest = hashlib.file_digest(src, 'sha256').hexdigest()
    sums = (folder / 'SHA256SUMS').read_text('utf8').splitlines()
    require(f'{digest}  {archive.name}' in sums, f'ZIP checksum mismatch: {archive.name}')
    with ZipFile(archive) as z:
        (engine,) = [n for n in z.namelist() if n.endswith('/_internal/pan-engine.exe')]
        require(z.getinfo(engine).file_size < 256 * MIB, 'Unexpected engine size')
        data = z.read(engine)
        dest.write_bytes(data)
    return {'zip': archive.name, 'sha256': digest, 'engine_sha256': hashlib.sha256(data).hexdigest()}


class Source(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        header = self.headers.get('Range', '')
        match = re.fullmatch(r'bytes=(\d+)-(\d+)', header)
        if not match or self.path != '/fixture.bin':
            return self.send_error(400)
        start, last = map(int, match.groups())
        if not 0 <= start <= last < len(PAYLOAD):
            return self.send_error(416)
        self.send_response(206)
        self.send_header('Content-Range', f'bytes {start}-{last}/{len(PAYLOAD)}')
        self.send_header('Content-Length', str(last - start + 1))
        self.end_headers()
        if header == 'bytes=0-0':  # Size and range probe
            return self.wfile.write(PAYLOAD[:1])
        if not self.server.restart.is_set():
            # Hold the connection halfway through each 2 MiB segment until the first process stops.
            self.wfile.write(PAYLOAD[start:start + MIB])
            self.server.restart.wait(30)
        else:
            self.server.resumed.append((start, last + 1))
            self.wfile.write(PAYLOAD[start:last + 1])


@contextmanager
def engine(binary, home):
    cmd = [binary, '-data', home, '-download', home]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=home,
                          creationflags=subprocess.CREATE_NO_WINDOW, encoding='utf8') as proc:
        timer = threading.Timer(30, proc.kill)
        timer.start()
        try:
            def request(method, **params):
                msg = {'id': 1, 'method': method, 'params': params}
                proc.stdin.write(json.dumps(msg) + '\n')
                proc.stdin.flush()
                for line in proc.stdout:
                    event = json.loads(line)
                    if event.get('id') == 1:
                        require(not event.get('error'), event.get('error'))
                        return event['result']
                raise RuntimeError('Engine stopped unexpectedly')

            yield request
            request('shutdown')
            require(proc.wait(timeout=10) == 0, 'Engine returned an error')
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


def until(request, predicate):
    deadline = time.monotonic() + 15
    while True:
        (task,) = request('listTasks')
        require(task['id'] == TASK and task['status'] != 'failed', 'Missing or failed download')
        if predicate(task):
            return task
        require(time.monotonic() < deadline, f"Stalled: {task['status']} {task['downloaded']}")
        time.sleep(.05)


def transfer(old, new, home, server, pause):
    # The desktop RPC has no add-direct command. Seed only a queued task, with no data downloaded.
    url = f'http://127.0.0.1:{server.server_port}/fixture.bin'
    initial = dict(id=TASK, name='fixture.bin', source={'url': url}, provider='direct',
                   saveDir=str(home), status='queued', conns=4, state={})
    saved = home / 'tasks.json'
    saved.write_text(json.dumps({'tasks': [initial]}), 'utf8')
    with engine(old, home) as request:
        until(request, lambda t: t['conns'] == 4 and t['downloaded'] == 4 * MIB)
        if pause:
            request('pause', id=TASK)
            until(request, lambda t: t['status'] == 'paused')
    server.restart.set()
    (task,) = json.loads(saved.read_text('utf8'))['tasks']
    require(task['status'] == ('paused' if pause else 'queued'), 'Incorrect shutdown state')
    require(task['downloaded'] == 4 * MIB, 'Progress checkpoint missing')
    remaining = sorted((s['s'] + s['d'], s['e']) for s in task['state']['segments'])
    with engine(new, home) as request:
        if pause:
            (restored,) = request('listTasks')
            require(restored['status'] == 'paused' and restored['downloaded'] == 4 * MIB, 'Pause lost')
            request('resume', id=TASK)
        complete = until(request, lambda t: t['status'] == 'completed')
    require(complete['downloaded'] == len(PAYLOAD), 'Incomplete transfer')
    require(sorted(server.resumed) == remaining and len(remaining) == 4, 'Unexpected ranges on restart')
    require(sum(end - start for start, end in remaining) == 4 * MIB, 'Repeated data')
    file = home / 'fixture.bin'
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    require(digest == hashlib.sha256(PAYLOAD).hexdigest(), 'Content mismatch')
    require(not list(home.glob('*.pandl')), 'Partial file left behind')
    return dict(checkpoint=task['status'], saved=task['downloaded'], resumed=len(PAYLOAD) - task['downloaded'],
                requested_byte_ranges=[[a, b - 1] for a, b in remaining], size=file.stat().st_size, sha256=digest)


def review(before, after):
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        old, new = base / 'old.exe', base / 'new.exe'
        result = {'before': unpack(before, old), 'after': unpack(after, new)}
        for mode in ('pause', 'shutdown'):
            home = base / mode
            home.mkdir()
            with ThreadingHTTPServer(('127.0.0.1', 0), Source) as server:
                server.resumed = []
                server.restart = threading.Event()
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    result[mode] = transfer(old, new, home, server, mode == 'pause')
                finally:
                    server.restart.set()
                    server.shutdown()
                    worker.join()
        print(json.dumps(result, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before', type=Path)
    parser.add_argument('after', type=Path)
    args = parser.parse_args()
    require(os.name == 'nt', 'Requires Windows')
    review(args.before, args.after)
