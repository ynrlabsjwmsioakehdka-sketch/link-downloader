"""Windows OLE drag through Qt. Never offer a move or transfer remote URLs."""
import os

from PySide6.QtCore import Qt, QMimeData, QUrl, QEvent, QObject
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QApplication


def local_mime(path):
    location = os.fspath(path) if path else ''
    if not os.path.isabs(location) or location.startswith(('\\\\', '//')):
        return None
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(location)])
    return mime


def drag_copy(widget, path):
    mime = local_mime(path)
    if mime is None:
        return
    drag = QDrag(widget)
    drag.setMimeData(mime)
    drag.exec(Qt.CopyAction, Qt.CopyAction)
    drag.deleteLater()


class FileHandle(QObject):
    def __init__(self, owner, current):
        super().__init__(owner)
        self.current = current
        self.origin = None
        owner.installEventFilter(self)
        owner.setCursor(Qt.OpenHandCursor)
        owner.setToolTip('拖到剪辑软件、聊天窗口或桌面，复制本地文件')

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self.origin = event.position().toPoint()
            return True
        elif event.type() == QEvent.MouseMove and self.origin is not None and event.buttons() & Qt.LeftButton:
            if (event.position().toPoint() - self.origin).manhattanLength() >= QApplication.startDragDistance():
                self.origin = None
                drag_copy(obj, self.current())
                return True
        elif event.type() == QEvent.MouseButtonRelease:
            self.origin = None
        return False
