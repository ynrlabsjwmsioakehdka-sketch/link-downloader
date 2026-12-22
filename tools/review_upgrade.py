"""Run the real Inno/portable upgrades only on a disposable GitHub-hosted Windows VM.

The default drives the unmodified release UI. A source-level simulation is available
only via explicit opt-in and never replaces a failed packaged update.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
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
    assert app_update._TAG.fullmatch(tag)
    if os.environ.get('PREFLIGHT') != 'true':
        assert app_update._norm(OLD) < app_update._norm(APP_VERSION)
    rel = json.loads(subprocess.check_output(['gh', 'api', f'repos/{REPO}/releases/tags/{tag}']))
    for portable in (False, True):
        item = app_update.parse_release(rel, 'windows', current='0', portable=portable)
        assert item['tag'] == tag and item['version'] == OLD and item['digest']
        subprocess.run(['gh', 'release', 'download', tag, '--pattern', item['name'], '-D', folder], check=True)
        path = folder / item['name']
        assert path.stat().st_size == item['size'] and app_update._sha256(path) == item['digest']
    name = f'{PRODUCT}-{OLD}-extension.zip'
    extension, = (a for a in rel['assets'] if a['name'] == name)
    subprocess.run(['gh', 'release', 'download', tag, '--pattern', name, '-D', folder], check=True)
    path = folder / name
    assert path.stat().st_size == extension['size'] and 'sha256:' + app_update._sha256(path) == extension['digest']
    with ZipFile(path) as archive:
        assert all(Path(member).name == member for member in archive.namelist())
        archive.extractall(folder / 'extension')
    assert json.loads((folder / 'extension/manifest.json').read_text('utf8'))['version'] == OLD
    report(f'从 GitHub 下载 {OLD} 的安装版、便携版、浏览器扩展并验证三份 SHA256。')


def fixtures(home, seed):
    from app import core, task_store, secure_store
    from app.history import History
    from app.config import DATA, Settings
    Path(DATA).mkdir(exist_ok=True, parents=True)
    history = History()
    media = home / 'example.txt'
    cookie = Path(core.COOKIE_DIR) / 'qa.invalid.bin'
    if seed:
        Settings(nickname='升级验收', hotkey='', check_app_update=True, check_core_update=False, close_to_tray=False,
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
    # Use the actual released archive across client restarts, not the checkout's newer code.
    smoke.EXTENSION = home / 'extension'
    version = json.loads((smoke.EXTENSION / 'manifest.json').read_text('utf8'))['version']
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
                assert popup.evaluate('chrome.runtime.getManifest().version') == version
                smoke.shot(popup, stage)
                report(f'{stage} Chromium 实际载入扩展 {version}。')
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


def listening():
    with socket.socket() as sock:
        sock.settimeout(.3)
        return sock.connect_ex(('127.0.0.1', 18766)) == 0


def client(exe, expected, home, stage, reconnect=True):
    import windows_upgrade_ui as ui
    proc = wait(lambda: process_at(exe))
    assert (exe.parent / '_internal/product-version.txt').read_text('utf8').strip() == expected
    wait(listening)
    hwnd = wait(lambda: ui.find_window(proc.pid, APP_NAME))
    if reconnect:
        connect(home, stage)
        report(f'{stage} 正式客户端 {expected} 已启动，Chromium 使用同一配置自动连接，无第二次授权。')
    assert proc.is_running()
    return proc, hwnd


def stop_client(proc, hwnd):
    import windows_upgrade_ui as ui
    ui.close(hwnd)
    proc.wait(timeout=40)
    wait(lambda: not listening(), 15)


def upgrade(proc, hwnd, kind, exe, home):
    import winreg
    import windows_upgrade_ui as ui
    command = f'"{exe}" --autostart'
    key = r'Software\Microsoft\Windows\CurrentVersion\Run'
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, access=winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as run:
        def startup():
            try:
                value, typ = winreg.QueryValueEx(run, PRODUCT)
            except FileNotFoundError:
                return None
            assert typ == winreg.REG_SZ and value == command, '启动命令与预期不符'
            return value

        assert startup() is None, '并非空白 Windows 用户'
        # Version 2.12.1 did not offer the toggle. Exercise preservation of a pre-existing
        # per-user launch command for setup, and verify an absent Run value stays absent for ZIP.
        if kind == 'setup':
            winreg.SetValueEx(run, PRODUCT, 0, winreg.REG_SZ, command)
        try:
            before = startup()
            ui.click(hwnd, ui.element(hwnd, f'新版本 {APP_VERSION} · 查看', seconds=60))
            button = ui.element(hwnd, '下载并安装')
            ui.element(hwnd, f'{APP_NAME} {APP_VERSION}')
            ui.shot(hwnd, kind + '-prompt')
            package = PRODUCT + '-' + APP_VERSION + ('-windows-setup.exe' if kind == 'setup' else '-windows.zip')
            update = home / 'roaming' / PRODUCT / 'update'
            target = update / package
            assert not target.exists()
            ui.click(hwnd, button)
            try:
                wait(lambda: target.exists() or any(update.glob(package + '*.part')), 35)
                ui.shot(hwnd, kind + '-progress')
                wait(target.is_file, 150)
                proc.wait(timeout=60)
            except Exception:
                if proc.is_running():
                    ui.shot(hwnd, kind + '-failed')
                raise
            report(f'{kind} 真实 {OLD} 的更新提示和「下载并安装」已点击，生成 {package}，旧进程 PID {proc.pid} 已退出。')
            new, top = client(exe, APP_VERSION, home, kind + '-after')
            assert new.pid != proc.pid and not proc.is_running()
            assert startup() == before
            report(f'{kind} 正式新版进程 PID {new.pid} 自动重启，覆盖前后自启均为{("开" if before else "关")}。')

            def toggle(on):
                switch = ui.element(top, '开机自启动', kind='switch')
                ui.click(top, switch)
                wait(lambda: bool(startup()) is on, 12)
                time.sleep(.4)
                ui.shot(top, f'{kind}-startup-{"on" if on else "off"}')

            ui.settings(top)
            if before:
                toggle(False)
            toggle(True)
            stop_client(new, top)

            if kind == 'portable':
                # In the final cycle update the unpacked extension at the same path and keep
                # the same persistent browser profile used before either client update.
                bundled = exe.parent / '_internal' / 'extension'
                assert json.loads((bundled / 'manifest.json').read_text('utf8'))['version'] == APP_VERSION
                shutil.copytree(bundled, home / 'extension', dirs_exist_ok=True)

            # Start the exact Run command, without invoking an arbitrary value from HKCU.
            launch = startup()
            assert launch == command
            child = subprocess.Popen(launch, cwd=exe.parent)
            wait(listening, 30)
            assert child.poll() is None and process_at(exe).pid == child.pid
            hidden = not ui.find_window(child.pid, APP_NAME)
            if hidden:
                assert subprocess.run([exe], cwd=exe.parent, timeout=20).returncode == 0
            new, top = client(exe, APP_VERSION, home, kind + '-startup')
            assert new.pid == child.pid and startup() == command
            report(f'{kind} 执行注册表命令后后台监听可用，启动时{"隐藏主窗口，手动再次启动时唤醒原进程" if hidden else "主界面可见，检查托盘支持"}。')
            ui.settings(top)
            toggle(False)
            stop_client(new, top)
            subprocess.Popen([exe], cwd=exe.parent)
            new, top = client(exe, APP_VERSION, home, kind + '-manual', reconnect=False)
            assert startup() is None
            ui.settings(top)
            time.sleep(.4)
            ui.shot(top, kind + '-off-after-restart')
            stop_client(new, top)
            assert startup() is None
            report(f'{kind} 关闭开机自启动，重启客户端后 Run 值仍为空。未重启虚拟机或执行真实系统登录。')
        finally:
            if startup() == command:
                winreg.DeleteValue(run, PRODUCT)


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
    import windows_upgrade_ui as ui
    preflight = os.environ.get('PREFLIGHT') == 'true'
    with tempfile.TemporaryDirectory(dir=os.environ['RUNNER_TEMP'], ignore_cleanup_errors=True) as directory:
        home = Path(directory)
        fetch(home)
        os.environ.pop('GH_TOKEN', None)
        os.environ.update(APPDATA=str(home / 'roaming'), QT_ACCESSIBILITY='1')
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
            proc, hwnd = client(exe, OLD, home, kind + '-before')
            assert fixtures(home, False) == fingerprint
            if preflight:
                ui.preflight(hwnd, OLD, kind)
                stop_client(proc, hwnd)
                report(f'{kind} 已用真实旧版确认常规设置、关于和在线检查入口，未发起安装。')
                continue
            if os.environ.get('SIMULATE') == 'true':
                stop_client(proc, hwnd)
                subprocess.run([sys.executable, __file__, str(root), kind], check=True, timeout=250)
                proc, hwnd = client(exe, APP_VERSION, home, kind + '-after')
                stop_client(proc, hwnd)
            else:
                upgrade(proc, hwnd, kind, exe, home)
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
