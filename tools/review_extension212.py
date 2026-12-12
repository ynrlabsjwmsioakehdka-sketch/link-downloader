"""Launch two disposable Windows Qt processes and two Chromium sessions on the release port."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / 'build' / 'extension212'
OUT.mkdir(parents=True, exist_ok=True)


def client(data, phase):
    os.environ['APPDATA'] = str(data)
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QSystemTrayIcon
    from app import gui
    from app.config import Settings

    def wait(condition, label, timeout=45):
        deadline = time.monotonic() + timeout
        while not condition():
            QTest.qWait(15)
            time.sleep(.008)
            if time.monotonic() >= deadline:
                raise TimeoutError(label)

    Settings(check_app_update=False, check_core_update=False, auto_parse_clipboard=False,
             notify_sound=False, notify_done=False, hotkey='', theme='light', download_dir=str(data),
             save_danmaku=False, burn_danmaku=False, open_dir_when_done=False).save()
    app = gui.setup_app([])
    with patch.object(QSystemTrayIcon, 'show'), patch.object(gui.MainWindow, '_apply_hotkey'), \
            patch.object(gui.MainWindow, '_secure_cookies'), patch.object(gui.MainWindow, '_check_bili'):
        win = gui.MainWindow()
        win.pan.start = lambda *_: None
        win.setAttribute(Qt.WA_DontShowOnScreen)
        submitted = []
        # Stop at the actual parser boundary. Do not fetch the example or create a user download.
        win.parser.submit = lambda url, *a, **kw: submitted.append(url)
        win.show()
        receiver = win._receiver
        try:
            wait(lambda: receiver.host or receiver.problem, 'listener')
            assert receiver.host, receiver.problem
            next(a for a in win.tray.contextMenu().actions() if a.text() == '浏览器扩展').trigger()
            panel = win.settings_panel.extension_panel
            wait(panel.isVisible, 'settings')
            (data / ('ready' + phase)).touch()
            if phase == '1':
                wait(lambda: receiver.approval, 'desktop consent')
                wait(lambda: (data / 'confirm').exists(), 'browser confirmation')
                assert receiver.approval.client[:8] in (data / 'confirm').read_text('utf8')
                QTest.qWait(200)
                assert receiver.approval.grab().save(str(OUT / 'joint-approval.png'))
                QTest.mouseClick(receiver.approval.allow, Qt.LeftButton)
            else:
                assert len(receiver.devices()) == 1
            wait(lambda: panel.badge.text() == '已连接' or receiver.approval, 'background reconnection')
            assert not receiver.approval and len(receiver.devices()) == 1
            QTest.qWait(200)
            assert win.grab().save(str(OUT / ('joint-client' + phase + '.png')))
            (data / ('online' + phase)).touch()
            wait(lambda: submitted, 'link at native parser')
            assert submitted == ['https://www.bilibili.com/video/BV1GJ411x7h7?p=2'], submitted
            print('Qt', os.getpid(), 'connected and received exactly one link at parser', flush=True)
        finally:
            win.hide()
            receiver.disconnect_host()
            receiver.dismiss()
            if hasattr(win, '_history_images'):
                win._history_images.close()
            if hasattr(win, '_viewer_workers'):
                win._viewer_workers.shutdown(wait=True)
            win._io.shutdown(wait=True)
            if win.history:
                win.history.conn.close()
            app.processEvents()


def main():
    from extension.tests import smoke
    from playwright.sync_api import sync_playwright, expect
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, sync_playwright() as driver:
        data = Path(tmp)
        for phase in ['1', '2']:
            proc = subprocess.Popen([sys.executable, __file__, tmp, phase], cwd=ROOT)
            context = None
            try:
                def wait_marker(name):
                    deadline = time.monotonic() + 55
                    while not (data / (name + phase)).exists():
                        assert proc.poll() is None and time.monotonic() < deadline, name
                        time.sleep(.08)

                wait_marker('ready')
                context = smoke.start_browser(driver, data / 'browser')
                if phase == '2':
                    wait_marker('online')  # No popup, no desktop click.
                page, popup = smoke.setup(context)
                if phase == '1':
                    expect(popup.locator('#state')).to_have_text('等待授权')
                    smoke.shot(popup, 'joint-browser-approval')
                    (data / 'confirm').write_text(popup.locator('#hint').inner_text(), 'utf8')
                    wait_marker('online')
                expect(popup.locator('#send')).to_be_enabled(timeout=10000)
                smoke.shot(popup, 'joint-browser' + phase)
                page.bring_to_front()
                popup.locator('#send').click()
                expect(popup.locator('#status')).to_have_text('已发送到万象下载器')
                assert proc.wait(timeout=30) == 0
            finally:
                if context:
                    context.close()
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=15)
        print('Two fresh Qt processes and two browser launches, one consent, two parser submissions OK')


if __name__ == '__main__':
    if len(sys.argv) == 3:
        client(Path(sys.argv[1]), sys.argv[2])
    else:
        main()
