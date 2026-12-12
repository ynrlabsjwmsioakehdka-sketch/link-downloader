"""Render local article nodes as native widgets. Only the viewport retains decoded pictures."""
from functools import partial

from PySide6.QtCore import Qt, QTimer, QRectF, QPoint
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget, QSizePolicy, QAbstractButton

from . import ui, icons
from .gui import label
from .local_media import picture
from .theme import c


def _paragraph_runs(items):
    """Group short adjacent paragraphs for selection and layout. Keep original media indices."""
    from dataclasses import replace
    start, run, chars = 0, [], 0
    for index, item in enumerate(items):
        plain = item.kind == '文字' and not item.path
        if run and (not plain or len(run) == 5 or chars + len(item.text) > 1024):
            yield start, replace(items[start], text='\n\n'.join(run))
            run.clear()
            chars = 0
        if not plain:
            yield index, item
            continue
        if not run:
            start = index
        run.append(item.text)
        chars += len(item.text)
    if run:
        yield start, replace(items[start], text='\n\n'.join(run))


class Block(QAbstractButton):
    def __init__(self, item):
        super().__init__()
        self.item = item
        self.image = None
        self.failed = False
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName('查看原图' if item.kind == '图文' else '播放' + item.kind)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        bounds = QRectF(self.rect())
        kind = self.item.kind
        p.setPen(Qt.NoPen)
        p.setBrush(c('hover' if self.underMouse() else 'subtle'))
        p.drawRoundedRect(bounds, 10, 10)
        if self.image:
            size = self.image.size().scaled(self.size(), Qt.KeepAspectRatio)
            dest = QRectF(0, 0, size.width(), size.height())
            dest.moveCenter(bounds.center())
            p.drawImage(dest, self.image)
        if kind != '图文':
            x = 36 if kind == '音频' else bounds.center().x()
            y = bounds.center().y()
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawEllipse(QRectF(x-23, y-23, 46, 46))
            icons.paint(p, 'play', QRectF(x-10, y-11, 22, 22), QColor('white'))
            if kind == '音频':
                p.setPen(c('text2'))
                p.drawText(bounds.adjusted(76, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, '播放音频')
        elif not self.image:
            p.setPen(c('text3'))
            p.drawText(bounds, Qt.AlignCenter, '图片无法预览' if self.failed else '正在载入图片…')


class Reader(ui.SmoothScrollArea):
    def __init__(self, viewer, items):
        super().__init__(bar='fluent_center')
        self.viewer = viewer
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.blocks, self.loading = {}, set()
        self.paragraphs = []
        self.active = None
        wrap = QWidget()
        row = QHBoxLayout(wrap)
        row.setContentsMargins(2, 0, 2, 0)
        column = QWidget()
        column.setMaximumWidth(744)
        column.setStyleSheet('QLabel#articleTitle {font-size:21px; font-weight:600}'
                             'QLabel#articleText {font-size:16px; font-weight:400}')
        column.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        row.addStretch()
        row.addWidget(column, 100)
        row.addStretch()
        self.body = QVBoxLayout(column)
        self.body.setContentsMargins(8, 16, 8, 42)
        self.body.setSpacing(16)
        self.body.setAlignment(Qt.AlignTop)
        self.queue = iter(_paragraph_runs(items))
        self.scan = QTimer(self, interval=45, singleShot=True)
        self.scan.timeout.connect(self.load_visible)
        self.verticalScrollBar().valueChanged.connect(self.schedule_scan)
        self.batch = QTimer(self, interval=8)
        self.batch.timeout.connect(self.append_batch)
        self.setWidget(wrap)
        self.batch.start()
        self.append_batch()

    def append_batch(self):
        for _ in range(12):
            entry = next(self.queue, None)
            if entry is None:
                self.batch.stop()
                break
            i, item = entry
            if item.path:
                block = Block(item)
                block.clicked.connect(partial(self.activate, i))
                self.blocks[i] = block
                self.body.addWidget(block)
            elif item.text:
                title = item.kind == '标题'
                node = label('', 'articleTitle' if title else 'articleText', True)
                node.setTextFormat(Qt.PlainText)
                node.setTextInteractionFlags(Qt.TextSelectableByMouse)
                node.setText(item.text)
                # Avoid negotiating the height of every preceding paragraph on each insertion.
                policy = node.sizePolicy()
                policy.setHeightForWidth(False)
                node.setSizePolicy(policy)
                self.body.addWidget(node)
                self.paragraphs.append(node)
        self.reflow()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.reflow()

    def reflow(self):
        width = min(728, max(220, self.viewport().width() - 20))
        for node in self.paragraphs:
            if node.minimumWidth() != width:
                node.ensurePolished()
                node.setFixedSize(width, max(24, node.heightForWidth(width)))
        for block in self.blocks.values():
            kind = block.item.kind
            h = 64 if kind == '音频' else int(width * (block.item.ratio or .5625))
            height = max(48, min(1400, h))
            if block.minimumHeight() != height:
                block.setFixedHeight(height)
        self.schedule_scan()

    def schedule_scan(self):
        # Throttle rather than debounce. Continuous smooth scrolling must not starve decoding.
        if not self.scan.isActive():
            self.scan.start()

    def load_visible(self):
        if not self.isVisible() or self.viewer.jobs.closed:
            return
        height = self.viewport().height()
        for i, block in self.blocks.items():
            top = block.mapTo(self.viewport(), QPoint()).y()
            if top > height + 400 or top + block.height() < -400:
                block.image = None
                continue
            if i in self.loading or block.failed or block.image or len(self.loading) >= 4:
                continue
            if block.item.kind == '音频' or i == self.active:
                continue
            self.loading.add(i)
            source = block.item.poster or block.item.path
            edge = 1440 if block.item.kind == '图文' else 720
            self.viewer.jobs.submit(partial(picture, source, edge), partial(self.decoded, i))

    def decoded(self, i, result):
        self.loading.discard(i)
        block = self.blocks[i]
        block.failed = isinstance(result, Exception) or result.isNull()
        block.image = None if block.failed else result
        block.update()
        self.schedule_scan()

    def detach(self):
        if self.active is not None:
            self.viewer.player.stop()
            self.body.removeWidget(self.viewer.player)
            self.blocks[self.active].show()
            self.active = None

    def activate(self, i):
        item = self.blocks[i].item
        self.detach()
        if item.kind == '图文':
            self.viewer.show_item(i)
            return
        block, player = self.blocks[i], self.viewer.player
        self.active = i
        block.hide()
        self.body.insertWidget(self.body.indexOf(block), player)
        player.screen.setFixedHeight(min(405, max(200, self.height() - 128)))
        player.load(item.path, item.kind == '视频')
        self.body.activate()
        self.ensureWidgetVisible(player, 10, 20)
        QTimer.singleShot(0, self, lambda: self.ensureWidgetVisible(player, 10, 20))
