"""Offline packaging smoke test. No user settings, network, accounts or download jobs."""
from pathlib import Path


def check(path):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QMainWindow, QWidget
    from .gui import setup_app
    from .viewer import Viewer
    from .local_media import kind_of

    path = Path(path)
    if not path.is_file() or kind_of(path) != '视频':
        return 2
    app = setup_app([])
    host = QMainWindow()
    host.central, host.history = QWidget(), None
    host.setCentralWidget(host.central)
    host.resize(960, 640)
    host.setAttribute(Qt.WA_DontShowOnScreen)
    host.show()
    viewer = Viewer(host, {'filepath': str(path)})
    viewer.player.sound.setMuted(True)
    viewer.open()
    timer = QTimer(viewer, interval=60)

    def verify():
        player = viewer.player
        if player.screen.painted >= 2 and player.engine.position() > 180:
            frame = player.screen.sink.videoFrame()
            if frame.isValid() and not frame.toImage().isNull():
                app.exit(0)
    timer.timeout.connect(verify)
    timer.start()
    QTimer.singleShot(90_000, viewer, lambda: app.exit(3))
    code = app.exec()
    viewer.dispose()
    app.processEvents()
    return code
