"""Exercise the Windows settings UI with a real, isolated, non-startup registry key."""
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / 'build' / 'startup-check'


def review(key_name):
    import winreg
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from app import PRODUCT, autostart, gui
    from app.config import Settings
    from app.quick_receive import Receiver

    Settings(theme='light', hotkey='', close_to_tray=False, auto_parse_clipboard=False,
             check_app_update=False, check_core_update=False).save()
    app = gui.setup_app([])
    OUT.mkdir(parents=True, exist_ok=True)
    for name in ('_setup_tray', '_check_bili', '_secure_cookies', '_apply_hotkey'):
        patch.object(gui.MainWindow, name, lambda *a, **kw: None).start()
    patch.object(Receiver, 'connect_host', lambda *a: None).start()
    win = gui.MainWindow()
    win.tray = None
    win.pan.start = lambda *_: None
    win.setAttribute(Qt.WA_DontShowOnScreen)
    win.resize(1200, 820)
    win.show()
    win._open_settings('general')
    panel = win.settings_panel
    switch = panel.autostart_toggle

    def check(on, label=None):
        end = monotonic() + 12
        while panel._autostart_busy:
            QTest.qWait(20)
            sleep(.01)
            assert monotonic() < end
        QTest.qWait(195)
        assert switch.isEnabled() and switch.isChecked() is on
        assert switch.isVisible() and switch.visibleRegion().boundingRect().size() == switch.size()
        if label:
            assert panel.panel.grab().save(str(OUT / (label + '.png')))

    check(False)
    QTest.mouseClick(switch, Qt.LeftButton)
    check(True, 'on')
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name) as key:
        assert winreg.QueryValueEx(key, PRODUCT) == (autostart.command(), winreg.REG_SZ)
    panel.close_panel()
    win._open_settings()
    check(True)
    with patch.object(winreg, 'DeleteValue', side_effect=PermissionError()):
        QTest.mouseClick(switch, Qt.LeftButton)
        check(True)
        assert panel.autostart_desc.objectName() == 'metaError'
    QTest.mouseClick(switch, Qt.LeftButton)
    check(False, 'off')
    with patch.object(winreg, 'SetValueEx', side_effect=PermissionError()):
        QTest.mouseClick(switch, Qt.LeftButton)
        check(False)
        assert panel.autostart_desc.objectName() == 'metaError'
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, PRODUCT, 0, winreg.REG_SZ, '"D:\\另一副本\\WanxiangDownloader.exe" --autostart')
    panel.show_page('general')
    check(False)
    assert '其他副本' in panel.autostart_desc.text()
    assert not autostart.configure(False).enabled
    with patch.object(sys, 'frozen', True, create=True), patch.object(
            sys, 'executable', r'C:\Program Files\万象下载器\WanxiangDownloader.exe'):
        assert autostart.command() == r'"C:\Program Files\万象下载器\WanxiangDownloader.exe" --autostart'
        assert autostart.configure(True).enabled
        assert autostart.configure().enabled
        assert not autostart.configure(False).enabled
    with patch.object(autostart, 'command', return_value='X' * 261):
        assert autostart.configure(True).error
    assert autostart.configure() == autostart.State(False)
    panel.close_panel()
    win.close()
    app.processEvents()
    print('Settings toggle, re-open, access denied, duplicates, quoted paths and length limit passed.')


if __name__ == '__main__':
    if sys.platform != 'win32':
        raise SystemExit('Windows only')
    import winreg
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        os.environ['APPDATA'] = temp
        folder = Path(temp) / 'WanxiangDownloader'
        folder.mkdir()
        (folder / 'config.json').write_text('{}', encoding='utf8')
        name = 'Software\\WanxiangTest-' + uuid.uuid4().hex
        try:
            with patch('app.autostart.RUN_KEY', name):
                review(name)
        finally:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, name)
            except FileNotFoundError:
                pass
