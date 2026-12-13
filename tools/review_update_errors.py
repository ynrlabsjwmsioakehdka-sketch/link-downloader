"""Exercise actual Qt signals and streaming, with synthetic data and no executing downloaded files."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / 'build' / 'update-errors'
PAYLOAD = bytes(range(256)) * 16384


class Stream(io.BytesIO):
    status = 200
    headers = {'Content-Length': str(len(PAYLOAD))}

    def read(self, n=-1):
        time.sleep(.05)
        return super().read(n)


def review():
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QWidget
    from app import gui, theme, update_ui, app_update, APP_VERSION
    from tools.test_app_update import release

    def wait(check):
        until = time.monotonic() + 15
        while not check():
            QTest.qWait(15)
            time.sleep(.005)
            assert time.monotonic() < until

    OUT.mkdir(parents=True, exist_ok=True)
    app = gui.setup_app([])
    theme.apply(app, 'light')
    host = QWidget()
    host.setAttribute(Qt.WA_DontShowOnScreen)
    host.resize(940, 740)
    host.show()
    baseline = '2.12.0'
    notes = (ROOT / '发布说明' / (APP_VERSION + '.md')).read_text('utf8')
    data = release(body=notes, version=APP_VERSION, digest='sha256:' + hashlib.sha256(PAYLOAD).hexdigest())
    data.pop('published_at', None)
    with patch.object(app_update, 'APP_VERSION', baseline), patch.object(update_ui, 'APP_VERSION', baseline), \
            patch.object(app_update, '_opener') as opener:
        for mode in ['setup', 'portable']:
            portable = mode == 'portable'
            rel = app_update.parse_release(data, 'windows', current=baseline, portable=portable)
            rel.update(size=len(PAYLOAD))
            with patch.object(update_ui, 'installed_copy', return_value=not portable), \
                    patch.object(update_ui, 'portable_copy', return_value=portable), \
                    patch.object(update_ui.subprocess, 'Popen') as spawn, \
                    patch('app.portable_update.launch') as launch:
                def shot(name):
                    QTest.qWait(60)
                    assert dialog.panel.grab().save(str(OUT / f'{mode}-{name}.png'))

                dialog = update_ui.UpdateDialog(host, rel)
                dialog.open()
                QTest.qWait(250)
                assert dialog.direct
                opener.return_value.open.side_effect = lambda *_a, **_k: Stream(PAYLOAD)
                dialog.go_btn.click()
                wait(lambda: 200 <= dialog.progress.value() < 950)
                shot('progress')
                dialog.later_btn.click()
                wait(lambda: not dialog._busy)
                assert not dialog.installer and not list(Path(update_ui.UPDATE_DIR).iterdir())
                assert '取消' in dialog.status.text()
                shot('cancel')
                opener.return_value.open.side_effect = lambda *_a, **_k: Stream(b'X' + PAYLOAD[1:])
                dialog.go_btn.click()
                wait(lambda: not dialog._busy)
                assert not dialog.installer and '校验不通过' in dialog.status.text()
                assert not list(Path(update_ui.UPDATE_DIR).iterdir())
                shot('rejected')
                assert not spawn.called and not launch.called
                opener.return_value.open.side_effect = lambda *_a, **_k: Stream(PAYLOAD)
                dialog.go_btn.click()
                wait(lambda: dialog.result == 'install')
                path = Path(dialog.installer)
                assert path.read_bytes() == PAYLOAD
                path.write_bytes(b'X' + PAYLOAD[1:])
                try:
                    update_ui.run_installer(str(path), rel)
                except RuntimeError as exc:
                    assert '校验失败' in str(exc)
                else:
                    raise AssertionError('文件被修改后仍被接受')
                assert not spawn.called and not launch.called
                path.write_bytes(PAYLOAD)
                update_ui.run_installer(str(path), rel)
                assert launch.called == portable and spawn.called != portable
                if not portable:
                    args = spawn.call_args.args[0]
                    assert '/SILENT' in args and f'/WANXIANGPID={os.getpid()}' in args
                path.unlink()
                dialog.close()
                QTest.qWait(150)
                print(mode, 'cancel | incorrect SHA256 | tamper after download | corrected retry | launch boundary: passed')
    host.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temp:
        os.environ['APPDATA'] = temp
        review()
