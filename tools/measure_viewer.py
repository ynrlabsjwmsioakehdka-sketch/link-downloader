"""Measure steady Qt event delivery and distinct presented frames. No screenshots or user state."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import sys
import tempfile
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def resident_mib():
    if os.name != 'nt':
        return None
    # PROCESS_MEMORY_COUNTERS, two DWORD fields followed by eight SIZE_T fields.
    class Memory(ctypes.Structure):
        _fields_ = [('size', ctypes.c_uint32), ('faults', ctypes.c_uint32),
                    ('peak', ctypes.c_size_t), ('rss', ctypes.c_size_t), ('other', ctypes.c_size_t * 6)]
    value = Memory()
    value.size = ctypes.sizeof(value)
    if ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(value), value.size):
        return round(value.rss / 1048576, 1)


def handles():
    if os.name == 'nt':
        count = ctypes.c_ulong()
        if ctypes.windll.kernel32.GetProcessHandleCount(ctypes.c_void_p(-1), ctypes.byref(count)):
            return count.value


def run(path, seconds, repeats):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QMainWindow, QWidget
    from app.gui import setup_app
    from app.viewer import Viewer

    app = setup_app([])
    host = QMainWindow()
    host.central, host.history = QWidget(), None
    host.setCentralWidget(host.central)
    host.resize(1200, 820)
    host.setAttribute(Qt.WA_DontShowOnScreen)
    host.show()
    rows = []
    timer = QTimer(host, interval=16, timerType=Qt.PreciseTimer)
    view = None
    initial = resident_mib()
    frames, beats, resident = set(), [], []
    start = first = last = painted = None

    def begin():
        nonlocal view, start, first, last, painted
        frames.clear()
        beats.clear()
        resident.clear()
        start = perf_counter()
        first = last = None
        painted = 0
        view = Viewer(host, {'filepath': str(path)})
        view.player.sound.setMuted(True)
        view.open()
        timer.start()

    def after_close():
        import shiboken6
        assert not shiboken6.isValid(view), 'viewer is still alive after dispose'
        rows[-1]['closed_rss_mib'] = resident_mib()
        rows[-1]['closed_handles'] = handles()
        if len(rows) >= repeats:
            app.exit(0)
        else:
            begin()

    def tick():
        nonlocal first, last, painted
        now = perf_counter()
        player = view.player
        if now - start > 120 + seconds:
            app.exit(2)
            return
        if not player.screen.painted:
            return
        if first is None:
            first = last = now
        else:
            beats.append((now - last) * 1000)
            last = now
        if len(beats) % 15 == 0:
            resident.append(resident_mib())
        if player.screen.painted > painted:
            frames.add(player.screen.sink.videoFrame().startTime())
            painted = player.screen.painted
        if now - first < seconds:
            return
        timer.stop()
        beats.sort()
        rows.append(dict(first_paint_s=round(first - start, 3), converted=player.converted,
                         paint_count=painted, distinct_pts_sampled=len(frames),
                         media_ms=player.engine.position(), p95_ms=round(beats[int(len(beats)*.95)], 1),
                         max_ms=round(max(beats), 1), max_rss_mib=max(filter(None, resident), default=None)))
        view.dispose()
        QTimer.singleShot(450, after_close)

    timer.timeout.connect(tick)
    QTimer.singleShot(0, begin)
    code = app.exec()
    print(json.dumps({'initial_rss_mib': initial, 'seconds': seconds, 'cycles': rows}, indent=2))
    return code or int(any(r['distinct_pts_sampled'] < 2 for r in rows))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--seconds', type=int, default=6)
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        os.environ['APPDATA'] = profile
        sys.exit(run(args.video.resolve(strict=True), args.seconds, args.repeats))
