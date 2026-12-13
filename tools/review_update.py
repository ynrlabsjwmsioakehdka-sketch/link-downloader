"""在临时配置下检查两个分支，使用模拟更新数据，不联网或运行安装包。"""
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def review():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QWidget
    from PySide6.QtTest import QTest
    from app import gui, app_update, update_ui, theme
    from tools.test_app_update import release

    app = gui.setup_app([])
    host = QWidget()
    host.setAttribute(Qt.WA_DontShowOnScreen)
    host.resize(860, 640)
    host.show()
    out = ROOT / 'build' / 'review'
    out.mkdir(parents=True, exist_ok=True)
    from app import APP_VERSION
    notes = (ROOT / '发布说明' / f'{APP_VERSION}.md').read_text('utf-8')
    payload = release(body=notes, version=APP_VERSION)
    payload.pop('published_at', None)
    rel = app_update.parse_release(payload, 'windows', current='0.0.0')
    installer = ROOT / 'dist' / 'installer' / f'WanxiangDownloader-{APP_VERSION}-windows-setup.exe'
    rel['size'] = installer.stat().st_size if installer.is_file() else 0
    for mode, installed in [('light', True), ('dark', False)]:
        theme.apply(app, mode)
        with patch.object(update_ui, 'installed_copy', return_value=installed), \
                patch.object(update_ui, 'APP_VERSION', '2.10.0'), patch.object(app_update, 'APP_VERSION', '2.10.0'):
            dialog = update_ui.UpdateDialog(host, rel)
            dialog.open()
            QTest.qWait(250)
            assert dialog.direct == installed
            assert dialog.go_btn.text() == ('下载并安装' if installed else '去下载页')
            assert dialog.panel.grab().save(str(out / f'update-{mode}.png'))
            dialog.skip_btn.click()
            assert dialog.result == 'skip'
            dialog.close()
        QTest.qWait(150)
    # Late completion must never defeat an earlier Cancel click. Simulate the portable target too.
    with patch.object(update_ui, 'portable_copy', return_value=True), patch.object(app_update, 'APP_VERSION', '2.12.0'):
        rel = app_update.parse_release(payload, 'windows', current='2.12.0', portable=True)
        dialog = update_ui.UpdateDialog(host, rel)
        dialog.open()
        assert dialog.direct and dialog.go_btn.text() == '下载并安装'
        dialog._busy = True
        dialog._later()
        dialog._on_done('verified.zip', '')
        assert not dialog.installer and dialog.result != 'install' and not dialog._busy
        dialog.close()
    host.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as data:
        os.environ['APPDATA'] = data
        if os.name != 'nt':
            os.environ['QT_QPA_PLATFORM'] = 'offscreen'
        review()
