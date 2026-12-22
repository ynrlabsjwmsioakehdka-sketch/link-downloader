"""Original download records presented as a lazy, virtualized, local cover grid."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from weakref import WeakSet

from PySide6.QtCore import QAbstractListModel, QModelIndex, QObject, QRectF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QLineEdit, QListView, QStyle,
                               QStyledItemDelegate, QVBoxLayout, QWidget)
from . import icons, ui
from . import library_query
from .local_covers import thumbnail
from .drag_files import drag_copy
from .theme import c
from .titlebar import TITLE_H


class MediaJobs(QObject):
    """A short-lived owner receives results on the GUI thread. Closing invalidates every callback."""
    delivered = Signal(object, object)

    def __init__(self, parent, *, shared_owner=None):
        super().__init__(parent)
        self.private = shared_owner is None
        self.futures = WeakSet()
        if self.private:
            self.pool = ThreadPoolExecutor(2, thread_name_prefix='local-media')
        else:
            if not hasattr(shared_owner, '_viewer_workers'):
                pool = ThreadPoolExecutor(2, thread_name_prefix='viewer-media')
                shared_owner._viewer_workers = pool
                shared_owner.destroyed.connect(lambda: pool.shutdown(wait=False, cancel_futures=True))
            self.pool = shared_owner._viewer_workers
        self.closed = False
        self.delivered.connect(self._apply, Qt.QueuedConnection)
        parent.destroyed.connect(self.close)

    def submit(self, work, done):
        if self.closed:
            return
        def completed(future):
            if self.closed or future.cancelled():
                return
            try:
                self.delivered.emit(done, future.exception() or future.result())
            except RuntimeError:  # QObject removed between completion and delivery
                pass
        future = self.pool.submit(work)
        self.futures.add(future)
        future.add_done_callback(completed)
        return future

    @Slot(object, object)
    def _apply(self, done, result):
        if not self.closed:
            done(result)

    @Slot()
    def close(self):
        if self.closed:
            return
        self.closed = True
        for job in list(self.futures):
            job.cancel()
        self.futures.clear()
        if self.private:
            self.pool.shutdown(wait=False, cancel_futures=True)


class Records(QAbstractListModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def flags(self, index):
        flags = super().flags(index)
        return flags | Qt.ItemIsDragEnabled if index.isValid() else flags

    def data(self, idx, role=Qt.DisplayRole):
        if not idx.isValid():
            return None
        rec = self.rows[idx.row()]
        if role in (Qt.DisplayRole, Qt.AccessibleTextRole):
            return rec.get('title') or ''
        if role == Qt.UserRole:
            return rec


class Covers(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.cache = OrderedDict()
        self.loading = set()
        self.jobs = MediaJobs(self)

    def cover(self, row, edge):
        key = (row['filepath'], row['ts'], edge)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        if key not in self.loading and len(self.loading) < 8:
            self.loading.add(key)
            def ready(image):
                self.loading.discard(key)
                self.cache[key] = None if isinstance(image, Exception) or image.isNull() else image
                if len(self.cache) > 64:
                    self.cache.popitem(last=False)
                if not self.view.repaint_timer.isActive():
                    self.view.repaint_timer.start()
            self.jobs.submit(partial(thumbnail, key[0], edge, key[1]), ready)

    def sizeHint(self, option, idx):
        return self.view.gridSize()

    def paint(self, p, option, idx):
        from .gui import fmt_ago
        row = idx.data(Qt.UserRole)
        bounds = QRectF(option.rect).adjusted(2, 2, -2, -6)
        rect = bounds.adjusted(8, 8, -8, -62)
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.setPen(Qt.NoPen)
        if option.state & (QStyle.State_MouseOver | QStyle.State_Selected):
            p.setBrush(c('hover'))
            p.drawRoundedRect(bounds, 13, 13)
        p.setBrush(c('subtle'))
        p.drawRoundedRect(rect, 10, 10)
        edge = min(448, max(192, int((rect.width() * self.view.devicePixelRatioF() + 63) // 64) * 64))
        image = self.cover(row, edge)
        kind = row['label']
        if image is not None:
            p.save()
            mask = QPainterPath()
            mask.addRoundedRect(rect, 10, 10)
            p.setClipPath(mask)
            ratio = min(image.width()/rect.width(), image.height()/rect.height())
            source = QRectF(0, 0, ratio*rect.width(), ratio*rect.height())
            source.moveCenter(QRectF(image.rect()).center())
            p.drawImage(rect, image, source)
            p.restore()
        else:
            glyph = {'图文': 'image', '视频': 'film', '音频': 'music', '文章': 'book'}.get(kind, 'file_text')
            glyph_rect = QRectF(0, 0, 36, 36)
            glyph_rect.moveCenter(rect.center())
            icons.paint(p, glyph, glyph_rect, c('text3'), 1.45)
        tag = kind + (f" · {row['count']}" if row.get('count') and kind in ('图文', 'AI 生图') else '')
        p.setFont(ui.px_font(12))
        w = p.fontMetrics().horizontalAdvance(tag) + 16
        chip = QRectF(rect.right()-w-8, rect.bottom()-31, w, 23)
        p.setBrush(QColor(17, 17, 16, 174))
        p.drawRoundedRect(chip, 6, 6)
        p.setPen(Qt.white)
        p.drawText(chip, Qt.AlignCenter, tag)
        details = '  ·  '.join(filter(None, [row['platform'], row.get('uploader'), fmt_ago(row['ts'])]))
        for text, top, size, color, weight in ((row['title'], 6, 15, 'text', 600), (details, 29, 13, 'text3', 400)):
            p.setFont(ui.px_font(size, weight))
            p.setPen(c(color))
            line = QRectF(rect.left()+1, rect.bottom()+top, rect.width()-2, 23)
            value = p.fontMetrics().elidedText(' '.join((text or '').split()), Qt.ElideRight, int(line.width()))
            p.drawText(line, Qt.AlignLeft | Qt.AlignVCenter, value)
        p.restore()


class Grid(QListView):
    def __init__(self):
        super().__init__()
        self.repaint_timer = QTimer(self, interval=20, singleShot=True)
        self.repaint_timer.timeout.connect(self.viewport().update)

    def startDrag(self, actions):
        row = self.currentIndex().data(Qt.UserRole)
        if row:
            drag_copy(self, row['filepath'])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(180, self.viewport().width()-2)
        col = width // max(1, width//226)
        self.setGridSize(QSize(col, int((col-20)*0.56)+78))


class LibraryPage(QWidget):
    def __init__(self, win):
        from .gui import button, label
        super().__init__()
        self.win = win
        outer = QVBoxLayout(self)
        outer.setContentsMargins(29, TITLE_H+14, 29, 12)
        outer.setSpacing(16)
        head = QHBoxLayout()
        head.addWidget(label('素材库', 'pageTitle'))
        self.count = label('', 'meta')
        head.addWidget(self.count)
        head.addStretch()
        head.addWidget(button('打开本地素材', self.pick, 'ghost', icon='folder'))
        outer.addLayout(head)
        toolbar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setObjectName('search')
        self.search.setPlaceholderText('搜索标题、作者、文案或文件名')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh)
        toolbar.addWidget(self.search, 1)
        self.platform, self.kind = ui.Combo(), ui.Combo()
        self.platform.addItem('全部平台')
        self.kind.addItems(['全部类型', '视频', '图文', 'AI 生图', '文章', '音频', '文本', '文件'])
        for widget in (self.platform, self.kind):
            toolbar.addWidget(widget)
            widget.currentIndexChanged.connect(self.refresh)
        outer.addLayout(toolbar)
        self.empty = label('', 'metaStrong')
        self.empty.setAlignment(Qt.AlignCenter)
        outer.addWidget(self.empty, 1)
        self.grid = grid = Grid()
        grid.setViewMode(QListView.IconMode)
        grid.setMovement(QListView.Static)
        grid.setDragDropMode(QListView.DragOnly)
        grid.setDragEnabled(True)
        grid.setDefaultDropAction(Qt.CopyAction)
        grid.setResizeMode(QListView.Adjust)
        grid.setVerticalScrollMode(QListView.ScrollPerPixel)
        # 卡片高度取决于视口宽度。固定滚动条占位，避免临界高度下反复显隐、换行。
        # FluentStyle 在内容放得下时不画滚动条，和其他滚动页一致。
        grid.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        grid.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        grid.setUniformItemSizes(True)
        grid.setMouseTracking(True)
        grid.viewport().setCursor(Qt.PointingHandCursor)
        grid.setStyleSheet('QListView { background: transparent; border: none; outline: 0; }')
        self.model = Records(grid)
        grid.setModel(self.model)
        self.covers = Covers(grid)
        grid.setItemDelegate(self.covers)
        grid.clicked.connect(self.open_record)
        grid.activated.connect(self.open_record)
        grid.setContextMenuPolicy(Qt.CustomContextMenu)
        grid.customContextMenuRequested.connect(self.menu)
        outer.addWidget(grid, 1)
        self.sequence = 0
        self.timer = QTimer(self, singleShot=True, interval=150)
        self.timer.timeout.connect(self._query)
        self.page = 0
        self.last_query = None
        self.total = 0
        line = QHBoxLayout()
        self.pager = QWidget()
        self.pager.setLayout(line)
        self.before = button('上一页', lambda: self.turn(-1), 'ghost', icon='chevron_left')
        self.after = button('下一页', lambda: self.turn(1), 'ghost', icon='chevron_right')
        self.pages = label('', 'meta')
        line.addStretch()
        for w in (self.before, self.pages, self.after):
            line.addWidget(w)
        line.addStretch()
        outer.addWidget(self.pager)
        self.pager.hide()
        # Importing the HTML parser can contend for the GIL even on a worker.
        # Only prepare it for pages with an article and after scrolling has settled.
        self._reader_warmed = False
        self._reader_idle = QTimer(self, singleShot=True, interval=600)
        self._reader_idle.timeout.connect(self._warm_reader)
        grid.verticalScrollBar().valueChanged.connect(self._scroll_activity)

    def open_record(self, index):
        row = index.data(Qt.UserRole)
        if row:
            self.win._open_recent(dict(row))

    def turn(self, step):
        self.page = max(0, min(self.page + step, (self.total-1)//48))
        self.after.setEnabled(False)
        self.before.setEnabled(False)
        self.sequence += 1
        self.timer.stop()
        self._query()

    def pick(self):
        menu = ui.popup_menu(self)
        def open_path(folder):
            path = (QFileDialog.getExistingDirectory(self, '打开图集或离线文章目录') if folder else
                    QFileDialog.getOpenFileName(self, '打开本地文件')[0])
            if path:
                self.win._open_recent({'title': Path(path).name if folder else Path(path).stem, 'filepath': path})
        menu.addAction('文件…', lambda: open_path(False))
        menu.addAction('图集或文章目录…', lambda: open_path(True))
        widget = self.sender()
        menu.exec(widget.mapToGlobal(widget.rect().bottomLeft()))

    def menu(self, pos):
        idx = self.grid.indexAt(pos)
        if idx.isValid():
            self.win._item_menu(idx.data(Qt.UserRole), self.grid.viewport().mapToGlobal(pos))

    def refresh(self, *_):
        if _:
            self.page = 0
        self.sequence += 1
        self.timer.start()

    def _query(self):
        seq, search = self.sequence, self.search.text().strip()
        db, page = self.win.history, self.page
        if db is None:
            self.empty.setText('历史记录不可用')
            self.grid.hide()
            return
        platform = self.platform.currentText() if self.platform.currentIndex() > 0 else ''
        kind = self.kind.currentText() if self.kind.currentIndex() > 0 else ''
        def work():
            return library_query.page(db, search, platform, kind, page*48, 48, desktop=True)
        def ready(data):
            if seq != self.sequence:
                return
            rows, total = data['rows'], data['total']
            self.platform.blockSignals(True)
            self.platform.clear()
            self.platform.addItems(['全部平台', *data['platforms']])
            if platform:
                self.platform.setCurrentText(platform)
            self.platform.blockSignals(False)
            if platform and platform not in data['platforms'] or not rows and page:
                self.page = 0
                self.refresh()
                return
            query = (search, platform, kind, page)
            pos = self.grid.verticalScrollBar().value() if query == self.last_query else 0
            self.last_query, self.total = query, total
            self.model.replace(rows)
            self.grid.verticalScrollBar().setValue(pos)
            self.grid.setVisible(bool(rows))
            self.empty.setVisible(not rows)
            self.empty.setText('没有符合条件的素材' if platform or kind or search else '下载完成的素材会显示在这里')
            self.count.setText(f'{total} 项')
            self.pager.setVisible(total > 48)
            self.pages.setText(f'{page + 1} / {(total + 47) // 48}')
            self.before.setEnabled(page > 0)
            self.after.setEnabled((page + 1)*48 < total)
            self._reader_idle.stop()
            if not self._reader_warmed and any(row['label'] == '文章' for row in rows):
                self._reader_idle.start()
        self.win._bg(work, ready, '读取本地素材')

    def _scroll_activity(self, _position):
        if self._reader_idle.isActive():
            self._reader_idle.start()

    def _warm_reader(self):
        if not self.isVisible() or self._reader_warmed:
            return
        if self.covers.loading:
            self._reader_idle.start()
            return
        from importlib import import_module
        self._reader_warmed = True
        self.covers.jobs.submit(partial(import_module, 'bs4'), lambda _: None)
