"""Measure the native reader in an ordinary event loop, without QTest waits or screenshots."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def measure(folder, repeats=3):
    from measure_viewer import resident_mib, handles
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QMainWindow, QWidget
    from app import theme
    from app.gui import setup_app
    from app.viewer import Viewer

    app = setup_app([])
    host = QMainWindow()
    host.central, host.history = QWidget(), None
    host.setCentralWidget(host.central)
    host.resize(1200, 820)
    host.setAttribute(Qt.WA_DontShowOnScreen)
    host.show()
    theme.apply(app, 'light')
    rows = []
    view = first = start = last = None
    beats = []

    def begin():
        nonlocal first, start, last, view
        first = None
        beats.clear()
        start = last = perf_counter()
        view = Viewer(host, {'filepath': str(folder)})
        view.open()
        timer.start()

    def after_close():
        import shiboken6
        assert not shiboken6.isValid(view), 'reader is still alive after dispose'
        rows[-1]['closed_rss_mib'] = resident_mib()
        rows[-1]['closed_handles'] = handles()
        if len(rows) >= repeats:
            app.exit(0)
        else:
            begin()

    def tick():
        nonlocal last, first
        now = perf_counter()
        beats.append(now - last)
        last = now
        reader = view.reader
        if not reader:
            return
        if first is None:
            first = now - start
        if reader.batch.isActive() or not any(b.image for b in reader.blocks.values()):
            return
        timer.stop()
        rows.append(dict(reader_ms=round(first * 1000), complete_with_image_ms=round((now - start) * 1000),
                         max_interval_ms=round(max(beats) * 1000), blocks=len(view.doc.items),
                         open_rss_mib=resident_mib()))
        view.dispose()
        QTimer.singleShot(500, after_close)

    timer = QTimer(host, interval=16, timerType=Qt.PreciseTimer)
    timer.timeout.connect(tick)
    QTimer.singleShot(0, begin)
    QTimer.singleShot(60000, lambda: app.exit(2))
    code = app.exec()
    print(json.dumps(rows, indent=2))
    return code


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path, help='A local article containing images near the top')
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        os.environ['APPDATA'] = profile
        sys.exit(measure(args.folder.resolve(strict=True), args.repeats))
