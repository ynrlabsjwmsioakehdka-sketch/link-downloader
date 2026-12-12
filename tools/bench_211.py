"""Run against a specified source tree. All profiles and the HTTP Range origin are disposable."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

clock = time.perf_counter


def seed(folder):
    from app.history import History
    from app.config import DATA, Settings
    from PySide6.QtGui import QImage, QColor
    Path(DATA).mkdir(exist_ok=True, parents=True)
    Settings(hotkey='', check_app_update=False, check_core_update=False, auto_parse_clipboard=False).save()
    history = History()
    img = QImage(1920, 1080, QImage.Format_RGB32)
    for i in range(624):
        p = folder / f'{i}.jpg'
        if not p.exists():
            img.fill(QColor.fromHsv((i*23) % 360, 85, 205))
            assert img.save(str(p), 'JPEG', 85)
        history.add_record(str(i), f'第 {i} 组本地素材', '小红书', '回归', '', '图集', str(p), p.stat().st_size,
                           count=1, caption='本地检索' * 128)
    history.conn.close()


def transfers(folder):
    import hashlib
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor
    from tools.test_core_offline import FastDownloadTest
    from app import fastdl

    data = os.urandom(24 << 20)
    server = FastDownloadTest._range_server(data, delay=lambda _: .004)
    path = f'http://127.0.0.1:{server.port}/bytes'
    def one(i):
        out = folder / f'chunk{i}.dat'
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def open_file(url, headers):
            return opener.open(urllib.request.Request(url, headers=headers), timeout=8)
        fastdl.download([path], {}, str(out), open_file, connections=4)
        with out.open('rb') as f:
            return hashlib.file_digest(f, 'sha256').digest()
    try:
        expected = hashlib.sha256(data).digest()
        start, cpu = clock(), time.process_time()
        with ThreadPoolExecutor(3) as pool:
            assert list(pool.map(one, range(3))) == [expected] * 3
        elapsed = clock()-start
        return dict(wall_s=round(elapsed, 3), cpu_pct_one_core=round((time.process_time()-cpu)*100/elapsed, 1),
                    requests=server.count, verified_mib=72)
    finally:
        server.close()


def ui_bench(article, video, start):
    from app import gui
    from PySide6.QtCore import QObject, Qt, QTimer, QEvent
    from measure_viewer import resident_mib
    from unittest.mock import patch

    result = {}
    app = gui.setup_app([])
    for name in ('_setup_tray','_check_bili','_secure_cookies','_apply_hotkey'):
        patch.object(gui.MainWindow, name, lambda *a, **k: None).start()
    win = gui.MainWindow()
    win.tray = None
    win.pan.start = lambda *_: None
    win.setAttribute(Qt.WA_DontShowOnScreen)
    win.resize(1200, 820)
    frames = []
    class Probe(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Paint:
                if obj is win:
                    result.setdefault('first_paint_ms', round((clock()-start)*1000))
                else:
                    frames.append(clock())
            return False

    probe = Probe(win)
    win.installEventFilter(probe)
    win.show()
    timer = QTimer(win, interval=16, timerType=Qt.PreciseTimer)
    rss = []
    def steps():
        while 'first_paint_ms' not in result:
            yield
        start_idle = clock()
        while clock()-start_idle < 4:
            yield
        result['idle_mib'] = resident_mib()
        result['loaded'] = [n for n in ('yt_dlp', 'cv2', 'torch', 'PySide6.QtMultimedia', 'numpy') if n in sys.modules]
        win._go('library')
        page = win.pages['library']
        page.grid.viewport().installEventFilter(probe)
        result['scroll'] = []
        for run in range(2):
            for num in (0,6,12):
                previous = page.model.rows
                if page.page != num:
                    page.turn(num-page.page)
                while page.model.rows is previous or not page.model.rows:
                    yield
                bar = page.grid.verticalScrollBar()
                assert page.total == 624 and bar.maximum() > 0
                frames.clear()
                start_s = clock()
                rendered = 0
                for i in range(88):
                    old = len(frames)
                    bar.setValue(round(bar.maximum() * (i % 44) / 43))
                    yield
                    rendered += len(frames) > old
                diff = sorted((b-a)*1000 for a, b in zip(frames, frames[1:]))
                result['scroll'].append([num, round(rendered/(clock()-start_s), 1),
                                         round(diff[int(.95*len(diff))], 1)])
        while page.covers.loading:
            yield
        result['before_reader_mib'] = resident_mib()
        mark = len(rss)
        t = clock()
        win._open_recent({'filepath':str(article)})
        view = win._viewer
        while not view.reader:
            yield
        result['reader_first_ms'] = round((clock()-t)*1000)
        while view.reader.batch.isActive() or not any(b.image for b in view.reader.blocks.values()):
            yield
        result['reader_complete_ms'] = round((clock()-t)*1000)
        result['reader_items'] = len(view.doc.items)
        bar = view.reader.verticalScrollBar()
        for i in range(32):
            bar.setValue(round(bar.maximum()*i/31))
            for _ in range(6):
                yield
        result['reader_peak_mib'] = max(rss[mark:])
        view.close_panel()
        for _ in range(65):
            yield
        result['reader_closed_mib'] = resident_mib()
        t = clock()
        win._open_recent({'filepath':str(video)})
        player = win._viewer.player
        player.sound.setMuted(True)
        while not player.screen.painted:
            yield
        result['decode_ms'] = round((clock()-t)*1000)
        while player.engine.position() < 400 or not player.engine.isSeekable():
            yield
        t = clock()
        player.engine.setPosition(9000)
        while player.screen.sink.videoFrame().startTime() < 8900000:
            yield
        result['seek_ms'] = round((clock()-t)*1000)
        win._viewer.close_panel()
        for _ in range(45):
            yield
        result['end_mib'] = resident_mib()
        result['peak_mib'] = max(rss)
    job = steps()
    def tick():
        rss.append(resident_mib())
        try:
            next(job)
        except StopIteration:
            app.exit(0)
        except Exception:
            import traceback
            traceback.print_exc()
            app.exit(1)
    timer.timeout.connect(tick)
    timer.start()
    QTimer.singleShot(125000, win, lambda: app.exit(2))
    code = app.exec()
    timer.stop()
    win.hide()
    win._io.shutdown(wait=True)
    if code:
        raise RuntimeError(f'benchmark {code}: {result}')
    return result


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('source', type=Path)
    p.add_argument('article', type=Path)
    p.add_argument('video', type=Path)
    p.add_argument('report', type=Path)
    p.add_argument('--child', choices=['seed','ui','network'])
    a = p.parse_args()
    root = a.source.resolve()
    if a.child:
        sys.path.insert(0, str(root))
        folder = Path(os.environ['APPDATA'])
        if a.child == 'seed':
            seed(folder)
        elif a.child == 'network':
            print(json.dumps(transfers(folder)))
        else:
            print(json.dumps(ui_bench(a.article, a.video, float(os.environ['BENCH_START']))))
    else:
        out = {}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            for action in ('seed','ui','network'):
                env = {**os.environ,'APPDATA':directory,'PYTHONPATH':'','BENCH_START':str(clock())}
                proc = subprocess.run([sys.executable, __file__, *sys.argv[1:], '--child', action],
                                      env=env, text=True, stdout=subprocess.PIPE, check=True, timeout=180)
                if action != 'seed':
                    out[action] = json.loads(proc.stdout.strip().splitlines()[-1])
                    print(action, out[action], flush=True)
                    a.report.write_text(json.dumps(out, indent=2), 'utf8')
