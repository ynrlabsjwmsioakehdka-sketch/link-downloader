"""Exercise tray intake, UI throttling, pagination, local artwork and drag data in a disposable profile."""
import argparse
import hashlib
import hmac
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / 'build' / 'desktop211'
OUT.mkdir(exist_ok=True, parents=True)
profile = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ['APPDATA'] = profile.name
if os.name != 'nt':
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QThread, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QSystemTrayIcon
from app import gui, core, extension_host
from app.desktop_jobs import ProgressGate
from app.config import Settings
from app.local_media import ffmpeg
from app.material_studio.bridge import build_video
from app.quick_receive import Bubble, quick_links
from app.ui import IconButton

URL = 'https://www.bilibili.com/video/BV1GJ411x7h7'


def wait(check, reason, timeout=20):
    deadline = monotonic() + timeout
    while not check():
        QTest.qWait(12)
        sleep(.006)  # Release the GIL for the parser and SQLite workers.
        if monotonic() >= deadline:
            raise RuntimeError(reason)


def extension_roundtrip(win):
    """Actual Qt actions, loopback listener and the system-protected store on Windows."""
    receiver = win._receiver
    wait(lambda: receiver.host or receiver.problem, 'automatic listener')
    assert receiver.host, receiver.problem
    menu = win.tray.contextMenu()
    assert menu is win.tray_menu
    action = next(a for a in menu.actions() if a.text() == '浏览器扩展')
    assert action.isVisible() and action.isEnabled()
    menu.setAttribute(Qt.WA_DontShowOnScreen)
    menu.adjustSize()
    assert menu.grab().save(str(OUT / 'extension-tray.png'))
    action.trigger()
    panel = win.settings_panel.extension_panel
    wait(lambda: panel.isVisible() and panel.badge.text() == '等待连接', 'visible extension page')
    assert win.settings_panel.navs['extension'].isChecked()
    assert panel.switch.isChecked()
    QTest.qWait(170)
    assert panel.badge.width() >= panel.badge.fontMetrics().horizontalAdvance(panel.badge.text())
    assert win.grab().save(str(OUT / 'extension-settings.png'))
    win.settings_panel.close_panel()
    win._open_settings('general')
    QTest.mouseClick(win.settings_panel.navs['extension'], Qt.LeftButton)
    assert panel.isVisible()
    win.settings_panel.close_panel()
    win.hide()

    def request(path, fields, bearer=''):
        headers = {'Origin': 'chrome-extension://' + extension_host.EXTENSION_ID,
                   'Content-Type': 'application/json'}
        if bearer:
            headers['Authorization'] = 'Bearer ' + bearer
        http = HTTPConnection('127.0.0.1', receiver.host.port, timeout=5)
        try:
            http.request('POST', '/v1/' + path, json.dumps(fields), headers)
            response = http.getresponse()
            return response.status, response.read()
        finally:
            http.close()

    denied = secrets.token_urlsafe(32)
    assert request('authorize', {'token': denied})[0] == 202
    wait(lambda: receiver.approval, 'initial permission request')
    QTest.mouseClick(receiver.approval.deny, Qt.LeftButton)
    wait(lambda: request('authorize', {'token': denied})[0] == 403, 'denial')
    assert not receiver.approval and not receiver.devices()

    token = secrets.token_urlsafe(32)
    client = hashlib.sha256(token.encode()).hexdigest()[:24]
    assert request('authorize', {'token': token})[0] == 202
    wait(lambda: receiver.approval, 'one click permission request')
    assert not win.isVisible()
    assert receiver.approval.client == client and receiver.approval.isVisible()
    assert receiver.approval.grab().save(str(OUT / 'extension-approval.png'))
    QTest.mouseClick(receiver.approval.allow, Qt.LeftButton)
    wait(lambda: receiver.devices(), 'saved grant')
    assert request('pair', {}, token)[0] == 204
    assert not win.isVisible() and not receiver.approval
    if os.name == 'nt':
        assert token.encode() not in extension_host.ProtectedStore().path.read_bytes()
    action.trigger()
    wait(lambda: panel.badge.text() == '已连接' and client in panel.rows, 'online browser')
    QTest.qWait(230)
    assert win.grab().save(str(OUT / 'extension-connected.png'))
    previous = receiver.host
    QTest.mouseClick(panel.switch, Qt.LeftButton)
    wait(lambda: previous.closed.is_set() and not Settings.load().extra['browser_extension'], 'persisted off')
    assert receiver.host is None and panel.badge.text() == '已关闭'
    QTest.mouseClick(panel.switch, Qt.LeftButton)
    wait(lambda: receiver.host and Settings.load().extra['browser_extension'], 'persisted on')
    assert receiver.host is not previous
    challenge = secrets.token_urlsafe(32)
    status, body = request('discover', {'challenge': challenge, 'client': client})
    proof = hmac.new(token.encode(), challenge.encode(), 'sha256').hexdigest()
    assert status == 200 and hmac.compare_digest(json.loads(body)['proof'], proof)
    assert request('pair', {}, token)[0] == 204
    wait(lambda: panel.badge.text() == '已连接', 'automatic reconnect')
    assert not receiver.approval
    QTest.qWait(170)
    assert win.grab().save(str(OUT / 'extension-reconnected.png'))
    win.apply_theme('dark')
    QTest.qWait(290)
    assert win.grab().save(str(OUT / 'extension-dark.png'))
    win.apply_theme('light')
    QTest.qWait(160)
    QTest.mouseClick(panel.rows[client][2], Qt.LeftButton)
    wait(lambda: not receiver.devices() and not panel.rows, 'revocation')
    assert request('link', {'url': URL}, token)[0] == 403
    win.settings_panel.close_panel()
    win.show()
    print('Tray + settings, deny, approve, encrypted restart, challenge, reconnect and revoke OK', flush=True)


def run(win, live):
    wait(lambda: win.history is not None, 'history startup')
    assert set(win.pages) == {'parse'}
    assert 'yt_dlp' not in sys.modules and 'PySide6.QtMultimedia' not in sys.modules
    from app.library import MediaJobs
    first = MediaJobs(win, shared_owner=win)
    next_view = MediaJobs(win, shared_owner=win)
    delivered = []
    release = threading.Event()
    try:
        first.submit(lambda: release.wait(5), delivered.append)
        first.submit(lambda: release.wait(5), delivered.append)
        cancelled = first.submit(lambda: 'stale', delivered.append)
        first.close()
        assert cancelled.cancelled() and next_view.pool is first.pool
        next_view.submit(lambda: 'current', delivered.append)
    finally:
        release.set()
    wait(lambda: delivered, 'shared viewer worker delivery')
    assert delivered == ['current']
    next_view.close()
    receiver = win._receiver
    receiver.bubble = Bubble(win)
    receiver.bubble.setAttribute(Qt.WA_DontShowOnScreen)
    assert quick_links('https://www.bilibili.com/') == []
    status = []
    gate = ProgressGate(win, lambda item: status.append(item.status))
    task = SimpleNamespace(id=88, status=core.RUNNING)
    def progress():
        for _ in range(10000):
            gate.post(task)
    worker = threading.Thread(target=progress)
    worker.start()
    worker.join()
    QTest.qWait(220)
    task.status = core.DONE
    gate.post(task)
    assert status == [core.RUNNING, core.RUNNING, core.DONE], status
    print('10,000 progress callbacks and completion:', len(status), flush=True)
    win.resize(980, 640)
    win.set_side_width(200)
    extension_roundtrip(win)
    win._show_downloads()
    ready = []
    def seed():
        assert QThread.currentThread() != win.thread()
        article = Path(profile.name) / 'article'
        article.mkdir()
        cover = QImage(640, 360, QImage.Format_RGB32)
        cover.fill(0xff176769)
        assert cover.save(str(article / 'cover.jpg'))
        for index in range(55):
            win.history.add_record(f'wechat:{index}', f'离线阅读 {index}', '微信公众号', '', '', '离线图文包',
                                   str(article), 1234, caption='检索文案')
    win._bg(seed, lambda _: ready.append(1))
    wait(lambda: ready, 'seed', 75)
    win._refresh_history(reset=True)
    def current(num):
        return any(row.isVisible() and row.h['title'] == f'离线阅读 {num}' for row in win.findChildren(gui.HistoryRow))
    wait(lambda: current(54), 'first page')
    assert sum(row.isVisible() for row in win.findChildren(gui.HistoryRow)) == 24
    win._more_history()
    wait(lambda: current(30), 'second page')
    assert not current(54)
    win._more_history()
    wait(lambda: current(6), 'last page')
    win._more_history(-1)
    wait(lambda: current(30), 'previous page')
    wait(lambda: any(w.isVisible() and w._pm is not None for w in win.findChildren(gui.CoverView)),
         'local thumbnails')
    win._refresh_sidebar()
    QTest.qWait(400)
    assert win.grab().save(str(OUT / 'history.png'))
    win._go('library')
    library = win.pages['library']
    wait(lambda: library.model.rowCount() == 48, 'article grid')
    assert all(row['label'] == '文章' for row in library.model.rows)
    bar = library.grid.verticalScrollBar()
    wait(lambda: bar.maximum() > 0, 'scrollable grid')
    # A full second of continued scrolling must not trigger HTML preloading.
    for n in range(10):
        bar.setValue(bar.maximum() if n % 2 == 0 else 0)
        QTest.qWait(100)
        assert not library._reader_warmed
    wait(lambda: library._reader_warmed and hasattr(sys.modules.get('bs4'), 'BeautifulSoup'),
         'idle reader warm-up')
    print('48 article labels and scroll-aware background HTML preparation OK')
    win._go('parse')
    win.hide()
    agent = SimpleNamespace()
    if not live:
        image = QImage(900, 540, QImage.Format_RGB32)
        image.fill(0xff176769)
        art = 'https://example.invalid/art.jpg'
        cover = Path(profile.name) / 'test.jpg'
        assert image.save(str(cover))
        video = build_video(dict(title='离线图文交互回归', cover=art,
                                 assets=[dict(type='image', url=art)]), 'xiaohongshu', URL)
        win.thumbs._store_raw(art, cover.read_bytes())
        win.parser.submit = lambda url, ok, *_a, **_kw: ok(url, video)
        agent.queue = []
        win.manager.add = agent.queue.append
    receiver.receive([URL])
    wait(lambda: receiver.bubble.action is not None or not receiver.pending, 'metadata', 70)
    if not receiver.bubble.action:
        raise RuntimeError(receiver.bubble.subtitle._full)
    wait(lambda: receiver.bubble.cover._pm is not None, 'cover', 40)
    assert not win.isVisible()
    assert receiver.bubble.testAttribute(Qt.WA_ShowWithoutActivating)
    assert receiver.bubble.grab().save(str(OUT / ('live-bubble.png' if live else 'bubble.png')))
    if not live:
        QTest.mouseClick(receiver.bubble.download, Qt.LeftButton)
        wait(lambda: len(agent.queue) == 1, 'quick download')
        assert not win.isVisible()
        row = next(iter(win.rows.values()))
        assert not any('只下载其中一段' in b.toolTip() for b in row.card.findChildren(IconButton))
        receiver.receive([URL], True)
        QTest.qWait(150)
        assert len(agent.queue) == 1
        chosen = []
        receiver.show('预览', '点击预览', '', '', chosen.append)
        QTest.mouseClick(receiver.bubble.open, Qt.LeftButton)
        assert chosen == [False] and not receiver.bubble.isVisible()
        receiver.latest_preview = URL
        receiver.pending.add(URL)
        receiver.show('解析中', '忽略后不再显示')
        close = next(b for b in receiver.bubble.findChildren(IconButton) if b.toolTip() == '忽略')
        QTest.mouseClick(close, Qt.LeftButton)
        receiver._parsed(URL, video, False)
        assert not receiver.bubble.isVisible() and receiver.latest_preview is None
    else:
        receiver.dismiss()
        receiver.disconnect_host()
        seq = receiver.serial
        host = receiver.host = extension_host.start('a'*32, lambda u: receiver.linked.emit(seq, u), port=0)
        try:
            client = HTTPConnection('127.0.0.1', host.port, timeout=6)
            client.request('POST', '/v1/link', json.dumps({'url': URL}), {
                'Content-Type':'application/json','Origin':host.origin,'Authorization':'Bearer '+host.token})
            assert client.getresponse().status == 202
            client.close()
            wait(lambda: win.manager.tasks, 'silent intake', 75)
            clip = win.manager.tasks[0]
            assert not win.isVisible()
            wait(lambda: clip.status in (core.DONE, core.FAILED), 'download', 210)
            assert clip.status == core.DONE, clip.error
            assert not win.isVisible()
            file = Path(clip.filepath)
            proc = subprocess.run([ffmpeg(),'-hide_banner','-nostdin','-xerror','-threads','3','-i', str(file),
                                   '-map','0:V:0','-map','0:a:0','-f','null','-'],
                                  stderr=subprocess.PIPE, encoding='utf8', errors='replace', timeout=100)
            assert proc.returncode == 0 and '1920x1080' in proc.stderr
            print('silent download: 1080p + audio, bytes', file.stat().st_size)
            win.show()
            QTest.qWait(450)
            assert win.grab().save(str(OUT / 'live-card.png'))
        finally:
            host.close()
            receiver.host = None
    receiver.show('测试完成', '超时关闭检查')
    receiver.bubble.timer.start(100)
    wait(lambda: not receiver.bubble.isVisible(), 'dismiss')
    print('tray, cover, queue, lazy startup, pagination, timeout OK')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', action='store_true')
    args = parser.parse_args()
    Settings(check_app_update=False, check_core_update=False, auto_parse_clipboard=False,
             notify_sound=False, notify_done=False, hotkey='', theme='light', download_dir=profile.name,
             save_danmaku=False, burn_danmaku=False, open_dir_when_done=False).save()
    app = gui.setup_app([])
    failures = []
    def hook(*args):
        failures.append(args)
        sys.__excepthook__(*args)
    sys.excepthook = hook
    start = extension_host.serve
    store = None if os.name == 'nt' else extension_host.MemoryStore()
    def isolated(link, authorize):
        return start(link, authorize, port=0, store=store)
    with patch.object(extension_host, 'serve', isolated), patch.object(QSystemTrayIcon, 'show'), \
            patch.object(gui.MainWindow, '_apply_hotkey'), \
            patch.object(gui.MainWindow, '_secure_cookies'), patch.object(gui.MainWindow, '_check_bili'):
        win = gui.MainWindow()
        win.pan.start = lambda *_: None
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.show()
        try:
            run(win, args.live)
            assert not failures
        finally:
            win.hide()
            win._receiver.disconnect_host()
            win._receiver.dismiss()
            if hasattr(win, '_history_images'):
                win._history_images.close()
            if 'library' in win.pages:
                win.pages['library'].covers.jobs.close()
            win._viewer_workers.shutdown(wait=True)
            win._io.shutdown(wait=True)
            if win.history:
                win.history.conn.close()
