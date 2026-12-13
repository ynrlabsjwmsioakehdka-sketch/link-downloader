"""Native detail overlay shared by finished jobs, history, sidebar and library."""
from functools import partial
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPainter, QPixmap, QShortcut, QKeySequence
from PySide6.QtWidgets import (QApplication, QFileDialog, QGraphicsScene, QGraphicsView, QHBoxLayout,
                               QPlainTextEdit, QStackedWidget, QVBoxLayout, QWidget, QSizePolicy)

from . import ui
from .gui import button, label, reveal_in_explorer
from .library import MediaJobs
from .drag_files import FileHandle
from .local_media import catalog, export_copy, picture, read_text
from .reader import Reader
from .widgets import ElidedLabel


class Canvas(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setFrameShape(QGraphicsView.NoFrame)
        self.factor = 1.

    def put(self, image, preserve=False):
        center = self.mapToScene(self.viewport().rect().center())
        self.scene().clear()
        if image is not None:
            pix = self.scene().addPixmap(QPixmap.fromImage(image))
            pix.setTransformationMode(Qt.SmoothTransformation)
            self.scene().setSceneRect(pix.boundingRect())
            if not preserve:
                self.fit()
            else:
                self.centerOn(center)

    def fit(self):
        self.factor = 1.
        self.fitInView(self.scene().sceneRect(), Qt.KeepAspectRatio)

    def zoom(self, step):
        scale = min(16., max(.25, self.factor * step))
        self.scale(scale / self.factor, scale / self.factor)
        self.factor = scale

    def wheelEvent(self, ev):
        self.zoom(1.2 if ev.angleDelta().y() > 0 else 1/1.2)
        ev.accept()

    def mouseDoubleClickEvent(self, ev):
        self.fit()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.factor == 1:
            self.fit()


class TextPreview(QWidget):
    """Keep long unbroken text out of the Qt layout engine until the user requests a page."""
    CHARS = 16384

    def __init__(self):
        super().__init__()
        self.source = ''
        self.page = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.body = QPlainTextEdit()
        self.body.setReadOnly(True)
        layout.addWidget(self.body)
        self.bar = QWidget()
        row = QHBoxLayout(self.bar)
        row.setContentsMargins(0, 0, 0, 0)
        self.back = button('上一段', lambda: self.render(self.page - 1), 'small')
        self.forward = button('下一段', lambda: self.render(self.page + 1), 'small')
        self.info = label('', 'meta')
        row.addStretch()
        for w in (self.back, self.info, self.forward):
            row.addWidget(w)
        row.addStretch()
        layout.addWidget(self.bar)

    def set_text(self, value):
        self.source = value
        self.render(0)

    def render(self, page):
        last = max(0, (len(self.source) - 1) // self.CHARS)
        self.page = max(0, min(page, last))
        self.bar.setVisible(last > 0)
        self.back.setEnabled(self.page > 0)
        self.forward.setEnabled(self.page < last)
        self.info.setText(f'第 {self.page + 1} / {last + 1} 段')
        offset = self.page * self.CHARS
        self.body.setPlainText(self.source[offset:offset + self.CHARS])


class Viewer(ui.Overlay):
    def __init__(self, win, record):
        super().__init__(win.central, 1480, 1024)
        self.win, self.record = win, dict(record)
        self.jobs = MediaJobs(self, shared_owner=win)
        self.cancel = Event()
        self.doc = self.reader = self.pending = None
        self.index, self.seq = 0, 0
        self.order = []
        self.clean = self.saving = False
        self.closed.connect(self.dispose)
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(20, 14, 20, 14)
        layout.setSpacing(10)
        head = QHBoxLayout()
        self.back = ui.IconButton('arrow_left', '返回（Esc）', size=36, icon_size=20)
        self.back.clicked.connect(self.leave)
        head.addWidget(self.back)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title = ElidedLabel(record.get('title') or Path(record['filepath']).name, 'dialogTitle')
        self.meta = ElidedLabel('  ·  '.join(filter(None, [record.get('platform'), record.get('uploader'),
                                                          record.get('quality')])), 'meta')
        titles.addWidget(self.title)
        self.drag_handle = FileHandle(self.title, lambda: self.current_path() or record['filepath'])
        titles.addWidget(self.meta)
        head.addLayout(titles, 1)
        self.note = button('文案', self.toggle_caption, 'ghost', icon='file_text')
        self.note.hide()
        head.addWidget(self.note)
        self.copy = button('复制文案', self.copy_caption, 'ghost', icon='copy')
        head.addWidget(self.copy)
        folder = ui.IconButton('folder', '在文件夹中显示')
        folder.clicked.connect(lambda: win._bg(partial(reveal_in_explorer, record['filepath'])))
        head.addWidget(folder)
        self.export = button('导出', self.export_menu, 'primary', icon='download')
        self.export.setEnabled(False)
        head.addWidget(self.export)
        close = ui.IconButton('x', '关闭查看器')
        close.clicked.connect(self.close_panel)
        head.addWidget(close)
        layout.addLayout(head)
        layout.addWidget(ui.HLine())
        self.caption = QPlainTextEdit()
        self.caption.setReadOnly(True)
        self.caption.setMaximumHeight(120)
        self.caption.hide()
        layout.addWidget(self.caption)
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.wait = label('正在读取本地素材…', 'metaStrong', True)
        self.wait.setAlignment(Qt.AlignCenter)
        self.wait.setTextFormat(Qt.PlainText)
        self.canvas = Canvas()
        self.text = TextPreview()
        self._player = None
        for w in (self.wait, self.canvas, self.text):
            self.stack.addWidget(w)
        layout.addWidget(self.stack, 1)
        self.nav = QWidget()
        controls = QHBoxLayout(self.nav)
        controls.setContentsMargins(0, 0, 0, 0)
        self.prev = ui.IconButton('chevron_left', '上一页（←）')
        self.prev.clicked.connect(lambda: self.move_by(-1))
        self.counter = label('', 'metaStrong')
        self.next = ui.IconButton('chevron_right', '下一页（→）')
        self.next.clicked.connect(lambda: self.move_by(1))
        for w in (self.prev, self.counter, self.next):
            controls.addWidget(w)
        self.name = ElidedLabel('', 'meta')
        controls.addWidget(self.name, 1)
        self.motion = button('实况播放', self.live, 'ghost', icon='play_circle')
        self.compare = button('查看修复图', self.compare_image, 'ghost', icon='image')
        controls.addWidget(self.motion)
        controls.addWidget(self.compare)
        self.zoom = []
        for symbol, tip, fn in [('zoom_out', '缩小', lambda: self.canvas.zoom(.8)),
                               ('zoom_in', '放大', lambda: self.canvas.zoom(1.25)),
                               ('monitor', '适应窗口', self.canvas.fit)]:
            b = ui.IconButton(symbol, tip)
            b.clicked.connect(fn)
            controls.addWidget(b)
            self.zoom.append(b)
        layout.addWidget(self.nav)
        self.nav.hide()
        self.feedback = ElidedLabel('', 'metaStrong')
        self.feedback.hide()
        layout.addWidget(self.feedback)
        self.expire = QTimer(self, interval=4000, singleShot=True)
        self.expire.timeout.connect(self.feedback.hide)
        self.copy.setEnabled(False)
        for key, action in [('Esc', self.leave), ('Left', partial(self.navigate, -1)),
                            ('Right', partial(self.navigate, 1)), ('Space', self.toggle_play)]:
            shortcut = QShortcut(QKeySequence(key), self, activated=action)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)

    @property
    def player(self):
        if self._player is None:
            from .playback import Player
            self._player = Player(self)
        return self._player

    def use_player(self):
        if self.stack.indexOf(self.player) < 0:
            self.stack.addWidget(self.player)
        self.stack.setCurrentWidget(self.player)

    def open(self):
        super().open()
        record, history = dict(self.record), self.win.history
        def read():
            doc = catalog(record['filepath'])
            if 'caption' not in record and record.get('id') and history:
                from .library_query import by_uri
                result = by_uri(history, record['filepath'], record['id'])
                if result:
                    record['caption'] = result[0]['caption']
            return doc, record

        def loaded(result):
            if isinstance(result, Exception):
                self.ready(result)
            else:
                doc, self.record = result
                self.ready(doc)
        self.jobs.submit(read, loaded)

    def ready(self, doc):
        if isinstance(doc, Exception) or not doc.items:
            self.wait.setText('文件已移动或删除，请从历史记录重新解析。' if isinstance(doc, FileNotFoundError)
                              else str(doc) if isinstance(doc, Exception) else '目录中没有可预览的素材。')
            return
        self.doc = doc
        self.export.setEnabled(True)
        self.copy.setEnabled(True)
        self.note.setVisible(bool(not doc.article and (self.record.get('caption') or doc.caption)))
        if doc.article:
            self.order = [i for i, item in enumerate(doc.items) if item.kind == '图文']
            self.reader = Reader(self, doc.items)
            self.stack.addWidget(self.reader)
            self.stack.setCurrentWidget(self.reader)
            self.reader.schedule_scan()
        else:
            self.order = list(range(len(doc.items)))
            self.show_item(0)

    def status(self, message):
        self.feedback.set_full_text(message)
        self.feedback.show()
        self.expire.start()

    def toggle_caption(self):
        if self.caption.isHidden():
            caption = self.record.get('caption') or self.doc.caption
            info = '\n〔此处仅展示首段，复制文案可获取已读取的全文〕' if len(caption) > TextPreview.CHARS else ''
            self.caption.setPlainText(caption[:TextPreview.CHARS] + info)
        self.caption.setVisible(self.caption.isHidden())

    def copy_caption(self):
        if self.doc:
            text = (self.doc.caption if self.doc.article else self.record.get('caption')) or self.doc.caption
            QApplication.clipboard().setText(text or self.title._full)
            self.status('已复制文案' if text else '没有独立文案，已复制标题')

    def current_path(self):
        if not self.doc:
            return None
        if self.reader and self.stack.currentWidget() is self.reader:
            return self.player.path if self.reader.active is not None else None
        item = self.doc.items[self.index]
        if self.stack.currentWidget() is self._player:
            return self.player.path
        return item.clean if self.clean else item.path

    def export_menu(self):
        path = self.current_path()
        source = self.doc.source
        if not path or path == source:
            self.export_to(source)
            return
        menu = ui.popup_menu(self)
        menu.addAction('导出当前文件', partial(self.export_to, path))
        whole = ('导出当前 HTML' if source.suffix.lower() in ('.html', '.htm') else
                 '导出整篇文章' if self.reader else '导出全部素材')
        menu.addAction(whole, partial(self.export_to, source))
        menu.exec(self.export.mapToGlobal(self.export.rect().bottomLeft()))

    def export_to(self, source):
        dest = QFileDialog.getExistingDirectory(self, '导出到新目录')
        if dest:
            members = self.doc.members if source == self.doc.source else ()
            self.save(partial(export_copy, source, dest, members=members))

    def save(self, work):
        if self.saving:
            self.status('已有一项导出正在进行')
            return
        self.saving = True
        self.export.setEnabled(False)
        self.status('正在导出，请保持查看器打开…')
        self.expire.stop()

        def done(result):
            self.saving = False
            self.export.setEnabled(True)
            self.status(str(result) if isinstance(result, Exception) else f'已导出到 {result}')
        self.jobs.submit(work, done)

    def move_by(self, delta):
        if self.nav.isVisible():
            target = self.order.index(self.index) + delta
            if 0 <= target < len(self.order):
                self.show_item(self.order[target])

    def show_item(self, index):
        if self._player:
            self.player.stop()
        self.clean = False
        self.seq += 1
        if self.pending:
            self.pending.cancel()
        self.canvas.put(None)
        self.text.set_text('')
        self.index = index
        item = self.doc.items[index]
        pos, count = self.order.index(index), len(self.order)
        self.prev.setEnabled(pos > 0)
        self.next.setEnabled(pos + 1 < count)
        self.counter.setText(f'{pos + 1} / {count}')
        self.name.set_full_text(item.path.name)
        self.nav.setVisible(count > 1 or item.kind == '图文')
        self.compare.setVisible(bool(item.clean))
        self.compare.setText('查看修复图')
        self.motion.setText('实况播放')
        self.motion.setVisible(bool(item.live))
        for w in self.zoom:
            w.setVisible(item.kind == '图文')
        if item.kind in ('视频', '音频'):
            self.use_player()
            self.player.load(item.path, item.kind == '视频')
            return
        self.wait.setText('正在读取…')
        self.stack.setCurrentWidget(self.wait)
        if item.kind == '图文':
            self.draw_image(False)
        elif item.kind == '文本':
            self.pending = self.jobs.submit(partial(read_text, item.path), partial(self.show_text, self.seq))
        else:
            self.show_text(self.seq, item.text)

    def show_text(self, seq, result):
        if seq == self.seq:
            self.text.set_text(str(result))
            self.stack.setCurrentWidget(self.text)

    def draw_image(self, preserve):
        self.seq += 1
        if self.pending:
            self.pending.cancel()
        seq = self.seq
        path = self.current_path()
        def ready(image):
            if self.seq != seq:
                return
            if isinstance(image, Exception) or image.isNull():
                self.wait.setText('图片无法解码或尺寸过大，仍可导出原件。')
                self.stack.setCurrentWidget(self.wait)
                return
            self.stack.setCurrentWidget(self.canvas)
            self.canvas.put(image, preserve)
            self.name.set_full_text(f'{path.name}  ·  {image.width()} × {image.height()}')
        self.pending = self.jobs.submit(partial(picture, path, 4096), ready)

    def compare_image(self):
        self.clean = not self.clean
        self.compare.setText('查看原图' if self.clean else '查看修复图')
        self.draw_image(True)

    def live(self):
        if self.stack.currentWidget() is self._player:
            self.show_item(self.index)
            return
        self.seq += 1
        self.use_player()
        self.motion.setText('返回照片')
        self.compare.hide()
        for w in self.zoom:
            w.hide()
        self.player.load(self.doc.items[self.index].live, True)

    def leave(self):
        if self.reader and self.stack.currentWidget() is not self.reader:
            self.seq += 1
            self.canvas.put(None)
            self.nav.hide()
            self.stack.setCurrentWidget(self.reader)
            self.reader.schedule_scan()
        elif self.doc and not self.reader and self.doc.items[self.index].live and self.stack.currentWidget() is self._player:
            self.show_item(self.index)
        else:
            self.close_panel()

    def toggle_play(self):
        if self._player and self.player.isVisible():
            self.player.toggle()

    def navigate(self, step):
        if self._player and self.player.isVisible():
            self.player.engine.setPosition(max(0, self.player.engine.position() + step * 5000))
        else:
            self.move_by(step)

    def hideEvent(self, ev):
        if self._player and self.player.path:
            self.player.engine.pause()
        super().hideEvent(ev)

    def close_panel(self):
        if self.saving:
            self.status('请等待导出完成后再关闭')
            return
        super().close_panel()

    def dispose(self):
        if self.jobs.closed:
            return
        self.cancel.set()
        self.jobs.close()
        self.canvas.put(None)
        self.pending = None
        self.drag_handle.current = lambda: None
        if self.reader:
            self.reader.scan.stop()
            self.reader.batch.stop()
            for block in self.reader.blocks.values():
                block.image = None
        if self._player:
            self.player.stop()
            self.player.engine.setAudioOutput(None)
        self.host.removeEventFilter(self)
        if getattr(self.win, '_viewer', None) is self:
            self.win._viewer = None
        self.deleteLater()
