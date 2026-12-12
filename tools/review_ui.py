"""用隔离的数据目录和离线样例复现原生卡片与快捷键，生成评审截图。"""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if os.name != 'nt':
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
temp = tempfile.TemporaryDirectory()
os.environ['APPDATA'] = temp.name

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from app import gui, theme
from app.config import DATA, Settings
from app.material_studio.bridge import build_video

OUT = ROOT / 'build' / 'review'
OUT.mkdir(parents=True, exist_ok=True)
Path(DATA).mkdir(parents=True, exist_ok=True)
Settings(check_app_update=False, check_core_update=False, hotkey='').save()


def screenshot(name):
    QTest.qWait(200)
    assert win.grab().save(str(OUT / (name + '.png')))


if __name__ == '__main__':
    app = gui.setup_app([])
    with patch.object(gui.MainWindow, '_setup_tray'), patch.object(gui.MainWindow, '_check_bili'), \
            patch.object(gui.MainWindow, '_apply_hotkey'), patch.object(gui.ThumbLoader, 'request'):
        win = gui.MainWindow()
        win.pan.start = lambda *_: None
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.tray = None
        win.resize(1200, 800)
        win.show()
        theme.apply(app, 'light')
        QTest.qWait(400)
        screenshot('home')
        samples = [
            ('wechat', '山谷里的声音 · 夏日观察笔记', '自然笔记', 'https://mp.weixin.qq.com/s/demo',
             ['image'] * 6 + ['video'] * 2 + ['audio']),
            ('douyin', '午后，沿着海岸线散步', '林间散步', 'https://www.douyin.com/note/1234567890123456789',
             ['image'] * 8 + ['live', 'audio']),
            ('doubao', '从草图到插画的三个步骤', '设计手记', 'https://www.doubao.com/thread/demo', ['video'])]
        with patch.object(win.parser, 'submit') as submit:
            win.composer.edit.setPlainText('\n'.join(s[3] for s in samples))
            QTest.keyClick(win.composer.edit, Qt.Key_Return, Qt.ControlModifier)
            assert submit.call_count == len(samples), submit.call_count
            for (platform, title, author, url, kinds), call in zip(samples, submit.call_args_list):
                parsed = dict(title=title, author=author, platform=platform, source_url=url,
                              assets=[dict(type=k, url=f'https://example.org/{i}') for i, k in enumerate(kinds)])
                if platform == 'wechat':
                    parsed['_article'] = {'markdown': title}
                call.args[1](url, build_video(parsed, platform, url))
        win.toast.hide()
        for mode in ('light', 'dark'):
            theme.apply(app, mode)
            screenshot(mode)
        win.resize(980, 640)
        screenshot('compact')
        article = next(iter(win.rows.values())).combo
        assert article.width() >= article.fontMetrics().horizontalAdvance(article.currentText()) + 48
        # 只模拟外部剪贴板和登录 UI，不改用户剪贴板或启动真实登录窗口。
        with patch.object(gui, 'QGuiApplication') as desktop, patch.object(win, '_submit_text', return_value=None) as submit:
            sample = '分享 https://www.doubao.com/thread/clipboard'
            desktop.clipboard.return_value.text.return_value = sample
            desktop.applicationState.return_value = Qt.ApplicationInactive
            win.settings.auto_parse_clipboard = True
            win._clipboard_changed()
            desktop.clipboard.assert_not_called()
            desktop.applicationState.return_value = Qt.ApplicationActive
            win._clipboard_changed()
            assert win.clip_bar.isVisible() and win._clip_urls == [sample.split()[1]]
            submit.assert_not_called()
            win._parse_clip()
            submit.assert_called_once_with(sample)
            win._clipboard_changed()
            assert not win.clip_bar.isVisible()
        with patch('app.core.site_logged_in', return_value=True), patch('app.login_ui.login', return_value=False) as login:
            for _ in range(3):
                win._schedule_renewal(samples[1][3])
                QTest.qWait(60)
            assert not win._renewing
            login.assert_called_once()
        win._really_quit = True
        win.hide()
        win._io.shutdown(wait=True)
        if win.history:
            win.history.conn.close()
        print('Ctrl+Enter, cards, themes, clipboard and renewal cooldown OK', OUT)
