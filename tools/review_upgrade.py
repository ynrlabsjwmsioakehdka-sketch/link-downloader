"""Run the real Inno/portable upgrades only on a disposable GitHub-hosted Windows VM.

Both public baseline clients and the newly installed clients run unmodified. The
intermediate GUI uses the current updater with the baseline version and path.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import APP_NAME, APP_VERSION, PRODUCT, REPO, app_update

OLD = os.environ.get('BASELINE', '')
OUT = ROOT / 'build' / 'upgrade-evidence'


def wait(action, seconds=100):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = action()
        if value:
            return value
        time.sleep(.35)
    raise TimeoutError(action)


def report(message):
    print(message, flush=True)
    for f in (OUT / 'report.txt', Path(os.environ['GITHUB_STEP_SUMMARY'])):
        with f.open('a', encoding='utf8') as out:
            out.write(message + '\n\n')


def fetch(folder):
    tag = 'v' + OLD
    assert app_update._TAG.fullmatch(tag) and app_update._norm(OLD) < app_update._norm(APP_VERSION)
    rel = json.loads(subprocess.check_output(['gh', 'api', f'repos/{REPO}/releases/tags/{tag}']))
    for portable in (False, True):
        item = app_update.parse_release(rel, 'windows', current='0', portable=portable)
        assert item['tag'] == tag and item['version'] == OLD and item['digest']
        subprocess.run(['gh', 'release', 'download', tag, '--pattern', item['name'], '-D', folder], check=True)
        path = folder / item['name']
        assert path.stat().st_size == item['size'] and app_update._sha256(path) == item['digest']
    report(f'从 GitHub 下载 {OLD} 并验证两个文件的 SHA256。')


def fixtures(home, seed):
    from app import core, task_store, secure_store
    from app.history import History
    from app.config import DATA, Settings
    Path(DATA).mkdir(exist_ok=True, parents=True)
    history = History()
    media = home / 'example.txt'
    cookie = Path(core.COOKIE_DIR) / 'qa.invalid.bin'
    if seed:
        Settings(nickname='升级验收', hotkey='', check_app_update=False, check_core_update=False, close_to_tray=False,
                 auto_parse_clipboard=False, show_tips=False, download_dir=str(home / 'media'), theme='light').save()
        media.write_text('保留已下载文件', 'utf8')
        history.add_record('qa:key', '升级样例', 'B站', '', 'https://qa.invalid/1', '1080p', str(media),
                           media.stat().st_size, caption='测试文案')
        opt = core.QualityOption('1080p', '1080p', 'best', 'video', size=2048)
        video = core.ParsedVideo('https://qa.invalid/2', {'id': 'qa'}, '暂停任务', 'B站', 10, '', [opt])
        task = core.DownloadTask(video, opt, str(home))
        task.status, task.progress, task.downloaded, task.total = core.PAUSED, .25, 512, 2048
        assert task_store.save([task]) == 1
        cookie.parent.mkdir(exist_ok=True)
        secure_store.save_cookies(str(cookie), secure_store.parse_cookies(
            '.qa.invalid' + '\tTRUE\t/\tTRUE\t2051222400\tqa_theme\tday\n'))
    assert Settings.load().nickname == '升级验收'
    assert media.read_text('utf8') == '保留已下载文件'
    row, = history.recent(vkey='qa:key')
    assert row['caption'] == '测试文案' and row['filepath'] == str(media)
    history.conn.close()
    t, = task_store.load()
    assert (t.video.title, t.status, t.downloaded, t.total) == ('暂停任务', core.PAUSED, 512, 2048)
    assert cookie.read_bytes().startswith(secure_store.MAGIC)
    assert secure_store.parse_cookies(secure_store.read(str(cookie)).decode())[0].value == 'day'
    return hashlib.sha256(cookie.read_bytes()).digest()


def connect(home, stage, approve=False):
    from extension.tests import smoke
    from playwright.sync_api import sync_playwright, expect
    challenges = []
    host = smoke.serve(lambda _: None, lambda _, client: challenges.append(client)) if approve else None
    smoke.OUTPUT = OUT
    try:
        with sync_playwright() as driver:
            browser = smoke.start_browser(driver, home / 'profile')
            try:
                _, popup = smoke.setup(browser)
                if approve:
                    expect(popup.locator('#state')).to_have_text('等待授权', timeout=15000)
                    assert len(challenges) == 1 and host.approve(challenges[0], True)
                expect(popup.locator('#state')).to_have_text('已连接', timeout=30000)
                expect(popup.locator('#send')).to_be_enabled()
                smoke.shot(popup, stage)
            finally:
                browser.close()
    finally:
        if host:
            host.close()


def process_at(exe):
    import psutil
    for p in psutil.process_iter(['exe']):
        if p.info['exe'] and Path(p.info['exe']) == exe:
            return p


def close_client(exe, expected, home, stage):
    proc = wait(lambda: process_at(exe))
    assert (exe.parent / '_internal/product-version.txt').read_text('utf8').strip() == expected
    def listening():
        with socket.socket() as sock:
            sock.settimeout(.3)
            return sock.connect_ex(('127.0.0.1', 18766)) == 0
    wait(listening)
    connect(home, stage)
    assert proc.is_running()
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                    f'if (!(Get-Process -Id {proc.pid}).CloseMainWindow()) {{exit 1}}'], check=True)
    proc.wait(timeout=40)
    wait(lambda: not listening(), 15)
    report(f'{stage} 正式客户端 {expected} 已启动，Chromium 使用同一配置自动连接，无第二次授权。')


def simulate(root, portable):
    from PySide6.QtCore import QTimer
    from app import gui, update_ui, portable_update, proc_job
    app = gui.setup_app([])
    app.setQuitOnLastWindowClosed(False)
    proc_job.install()
    kind = 'portable' if portable else 'setup'
    app_update.APP_VERSION = update_ui.APP_VERSION = portable_update.APP_VERSION = OLD
    rel = app_update.check('windows', current=OLD, portable=portable, timeout=30)
    assert rel and rel['version'] == APP_VERSION
    win = gui.MainWindow()
    win.show()
    update_ui.ROOT = str(root)
    sys.frozen = True
    sys.executable = str(root / (PRODUCT + '.exe'))
    assert update_ui.portable_copy() == portable and update_ui.can_install(rel)
    captured = set()
    state = {}
    class Dialog(update_ui.UpdateDialog):
        def __init__(self, *args):
            super().__init__(*args)
            QTimer.singleShot(400, self.start)

        def start(self):
            assert self.direct and self.go_btn.text() == '下载并安装'
            self.panel.grab().save(str(OUT / (kind + '-prompt.png')))
            self.go_btn.click()

        def _on_progress(self, frac):
            super()._on_progress(frac)
            if .05 < frac < 1 and kind not in captured:
                self.panel.grab().save(str(OUT / (kind + '-progress.png')))
                captured.add(kind)

        def _on_done(self, path, error):
            if error:
                print('下载未完成', error[:200], flush=True)
                app.exit(1)
                return
            state['verified'] = bool(path)
            super()._on_done(path, error)
    update_ui.UpdateDialog = Dialog

    def ready():
        if win._tasks_restored:
            assert len(win.manager.tasks) == 1
            win.show_update(rel)
        else:
            QTimer.singleShot(100, ready)
    QTimer.singleShot(500, ready)
    QTimer.singleShot(210000, lambda: app.exit(2))
    assert app.exec() == 0 and win._force_quit and win._shutting_down
    assert not win.tray or not win.tray.isVisible()
    assert state.get('verified')
    report(f'{kind} 模拟 {OLD} 从 latest 命中 {rel["name"]}，点击后真实下载和校验，交接成功并退出主窗口与托盘。')


def exercise():
    with tempfile.TemporaryDirectory(dir=os.environ['RUNNER_TEMP'], ignore_cleanup_errors=True) as directory:
        home = Path(directory)
        fetch(home)
        os.environ.pop('GH_TOKEN', None)
        os.environ['APPDATA'] = str(home / 'roaming')
        fingerprint = fixtures(home, True)
        connect(home, 'first-approval', True)
        for kind in ('setup', 'portable'):
            root = home / kind / APP_NAME
            exe = root / (PRODUCT + '.exe')
            prefix = home / f'{PRODUCT}-{OLD}-windows'
            if kind == 'setup':
                subprocess.run([str(prefix) + '-setup.exe', '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
                                '/DIR=' + str(root)], check=True, timeout=120)
            else:
                with ZipFile(str(prefix) + '.zip') as z:
                    z.extractall(root.parent)
                (root / '我的文件.txt').write_text('retain')
                subprocess.Popen([exe], cwd=root)
            close_client(exe, OLD, home, kind + '-before')
            assert fixtures(home, False) == fingerprint
            if kind == 'setup' and os.getenv('GITHUB_REF') == 'refs/heads/qa-upgrade-2121':
                for _ in range(36):
                    if app_update.check('windows', current=OLD, timeout=20):
                        break
                    time.sleep(25)
            subprocess.run([sys.executable, __file__, str(root), kind], check=True, timeout=250)
            close_client(exe, APP_VERSION, home, kind + '-after')
            assert fixtures(home, False) == fingerprint
            if kind == 'portable':
                assert (root / '我的文件.txt').read_text() == 'retain'
                assert (root / '.wanxiang-previous/_internal/product-version.txt').read_text().strip() == OLD
            report(f'{kind} 覆盖后设置、下载历史、素材、DPAPI 无效测试域名标记和 512/2048 字节暂停任务一致。')


if __name__ == '__main__':
    if not (__debug__ and sys.platform == 'win32' and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
            and os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('GITHUB_REPOSITORY') == REPO):
        raise SystemExit('仅限本仓库的一次性 GitHub 托管 Windows runner')
    OUT.mkdir(parents=True, exist_ok=True)
    if len(sys.argv) == 3:
        simulate(Path(sys.argv[1]), sys.argv[2] == 'portable')
    else:
        exercise()
