"""Reduce repeated playback to Qt Multimedia alone, without library, viewer or application code."""
import argparse
import gc
import json
from pathlib import Path
import sys

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import QApplication

from measure_viewer import handles, resident_mib


def measure(url, repeats, records):
    for mode in ('empty', 'video', 'both', 'reuse'):
        engine = sound = sink = None
        samples = records[mode] = []
        for _ in range(repeats):
            if engine is None:
                engine = QMediaPlayer()
                sink = QVideoSink()
                sound = QAudioOutput()
                sound.setMuted(True)
            engine.setVideoSink(sink)
            if mode != 'video':
                engine.setAudioOutput(sound)
            if mode != 'empty':
                engine.setSource(url)
                engine.play()
                for _ in range(200):
                    if sink.videoFrame().isValid():
                        break
                    yield 20
                if not sink.videoFrame().isValid():
                    raise RuntimeError(engine.errorString() or 'No valid frame after 4 seconds')
            engine.stop()
            engine.setVideoSink(None)
            engine.setSource(QUrl())
            sink.setVideoFrame(QVideoFrame())
            engine.setAudioOutput(None)
            if mode != 'reuse':
                for obj in (engine, sound, sink):
                    obj.deleteLater()
                engine = sound = sink = None
            yield 120
            gc.collect()
            yield 40
            samples.append(dict(handles=handles(), rss_mib=resident_mib()))
        engine = sound = sink = None
        yield 300


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('--repeats', type=int, default=18)
    args = parser.parse_args()
    if sys.platform != 'win32' or args.repeats < 2:
        parser.error('Handle counts require Windows and at least two iterations')
    app = QApplication([])
    records = {}
    steps = measure(QUrl.fromLocalFile(str(args.video.resolve(strict=True))), args.repeats, records)

    def tick():
        try:
            QTimer.singleShot(next(steps), tick)
        except StopIteration:
            print(json.dumps(records, indent=2))
            app.exit(0)
        except Exception:
            sys.excepthook(*sys.exc_info())
            app.exit(1)

    QTimer.singleShot(0, tick)
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
