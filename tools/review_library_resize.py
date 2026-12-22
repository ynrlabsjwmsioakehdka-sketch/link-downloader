"""Resize the real library page around scrollbar and column thresholds in an isolated profile."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def wait(check):
    from PySide6.QtTest import QTest
    end = monotonic() + 15
    while not check():
        QTest.qWait(12)
        sleep(.004)
        assert monotonic() < end, "library didn't finish loading"


def exercise(out, baseline):
    from PySide6.QtCore import QObject, QEvent, Qt
    from PySide6.QtTest import QTest
    from app import gui
    from app.config import Settings
    from app.history import History
    from app.quick_receive import Receiver

    Settings(theme='light', hotkey='', close_to_tray=False, auto_parse_clipboard=False,
             check_app_update=False, check_core_update=False).save()
    db = History()
    for i in range(52):
        title = ['首页', '浅色主题', '深色主题', '紧凑窗口'][i % 4]
        cover = ROOT / 'docs/screenshots' / (['home', 'light', 'dark', 'compact'][i % 4] + '.png')
        db.add_record(f'layout:{i}', title, '本地', '窗口测试', '', '图文', str(cover), cover.stat().st_size,
                      caption=' '.join(f'set{n}' for n in [1, 3, 4, 9] if i < n))
    db.conn.close()

    class Probe(QObject):
        resizes = paints = 0

        def eventFilter(self, obj, event):
            if event.type() == QEvent.Resize:
                self.resizes += 1
            elif event.type() == QEvent.Paint:
                self.paints += 1
            return False

    app = gui.setup_app([])
    for name in ('_setup_tray', '_check_bili', '_secure_cookies', '_apply_hotkey'):
        patch.object(gui.MainWindow, name, lambda *a, **kw: None).start()
    patch.object(Receiver, 'connect_host', lambda *a: None).start()
    win = gui.MainWindow()
    win.tray = None
    win.pan.start = lambda *_: None
    win.setAttribute(Qt.WA_DontShowOnScreen)
    win.resize(1200, 820)
    win.show()
    wait(lambda: win.history is not None)
    win._go('library')
    page = win.pages['library']
    grid, model = page.grid, page.model
    if baseline:
        grid.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)  # v2.12.1 behavior
    bar = grid.verticalScrollBar()
    probe = Probe(win)
    grid.viewport().installEventFilter(probe)
    wait(lambda: model.rowCount() == 48 and bar.maximum() > 0)
    bar.setValue(bar.maximum())
    QTest.qWait(50)
    assert grid.visualRect(model.index(47)).bottom() < grid.viewport().height()
    page.after.click()
    wait(lambda: model.rowCount() == 4 and not bar.maximum())
    page.before.click()
    wait(lambda: model.rowCount() == 48 and bar.maximum() > 0)

    samples = []
    for count, width, height in [(3, 670, 504), (4, 676, 507), (9, 1100, 658), (1, 662, 520)]:
        page.search.setText(f'set{count}')
        wait(lambda: model.rowCount() == count and not page.pager.isVisible())
        QTest.qWait(80)
        dx, dy = win.width() - grid.width(), win.height() - grid.height()
        for w in (680, 690, 689, 690, 906, 915, 916, 1142, 1500, 916, 915, 690, 689, 662):
            win.resize(w + dx, 720)
            QTest.qWait(14)
            if not baseline:
                cell = grid.visualRect(model.index(0))
                assert cell.size() == grid.gridSize()
                assert grid.indexAt(cell.center()).row() == 0
                for n in range(count):
                    rect = grid.visualRect(model.index(n))
                    assert 0 <= rect.left() <= rect.right() < grid.viewport().width()
        win.resize(width + dx, height + dy)
        QTest.qWait(200)
        wait(lambda: not page.covers.loading and not grid.repaint_timer.isActive())
        probe.resizes = probe.paints = 0
        QTest.qWait(200)
        sample = dict(count=count, window=win.size().toTuple(), grid=grid.size().toTuple(),
                      cell=grid.gridSize().toTuple(), idle_resizes=probe.resizes, idle_paints=probe.paints)
        print(sample, flush=True)
        samples.append(sample)
        if count in (3, 4):
            assert win.grab().save(str(out / f'library-{count}.png'))
        if not baseline:
            assert probe.resizes == 0 and probe.paints <= 1, sample
            if count == 1:
                continue
            # Force overflow and then clear it by exactly one logical pixel.
            last = model.index(count - 1)
            bar.setValue(0)
            full = grid.visualRect(last).bottom() + 1
            for delta in (-1, 0, 1, -1, 1):
                win.resize(width + dx, full + dy + delta)
                QTest.qWait(40)
                assert bar.maximum() == max(0, -delta), (count, full, grid.height(), delta, bar.maximum())
                assert grid.gridSize().toTuple() == sample['cell']
            assert grid.indexAt(grid.visualRect(last).center()) == last
    (out / 'resize.json').write_text(json.dumps(samples, indent=2), encoding='utf8')
    win.close()
    app.processEvents()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', action='store_true', help='Replay the v2.12.1 scrollbar policy without stability assertions')
    args = parser.parse_args()
    folder = ROOT / 'build/library-resize' / ('before' if args.baseline else 'after')
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        os.environ['APPDATA'] = temp
        # Suppress migration from any legacy installation on the test machine.
        profile = Path(temp) / 'WanxiangDownloader'
        profile.mkdir()
        (profile / 'config.json').write_text('{}', encoding='utf8')
        exercise(folder, args.baseline)
