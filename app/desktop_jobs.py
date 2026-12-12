"""Small dispatch primitives owned by the desktop window, with no dependency in Android."""
from threading import Lock

from PySide6.QtCore import QObject, QTimer, Qt, Signal, Slot


class ProgressGate(QObject):
    """Coalesce repeated progress per task before posting Qt events. Never drop transitions."""
    wake = Signal()

    def __init__(self, parent, deliver):
        super().__init__(parent)
        self.deliver = deliver
        self._lock = Lock()
        self._last, self._pending = {}, {}
        self._armed = False
        self.wake.connect(self.schedule, Qt.QueuedConnection)
        self.timer = QTimer(self, interval=83, singleShot=True)
        self.timer.timeout.connect(self.flush)

    def post(self, task):
        from . import core
        key, status = task.id, task.status
        alert = False
        with self._lock:
            last = self._last.get(key)
            if status not in (core.RUNNING, core.MERGING):
                self._last.pop(key, None)
                self._pending.pop(key, None)
            elif last != status:
                self._last[key] = status
                self._pending.pop(key, None)
            else:
                self._pending[key] = task
                if not self._armed:
                    self._armed = alert = True
                if not alert:
                    return
        if alert:
            self.wake.emit()
        else:
            self.deliver(task)

    @Slot()
    def schedule(self):
        self.timer.start()

    @Slot()
    def flush(self):
        with self._lock:
            pending, self._pending = self._pending, {}
            self._armed = False
        for task in pending.values():
            self.deliver(task)


class Pages(dict):
    """Materialize only when the user navigates to the page, or a restored task needs a row."""
    def __init__(self, win):
        super().__init__()
        self.win = win

    def __missing__(self, key):
        if key == 'library':
            from .library import LibraryPage
            page = LibraryPage(self.win)
        elif key in ('parse', 'history', 'tasks', 'log'):
            page = getattr(self.win, f'_build_{key}_page')()
        else:
            raise KeyError(key)
        self[key] = page
        self.win.stack.addWidget(page)
        return page
