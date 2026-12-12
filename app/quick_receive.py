"""Opt-in desktop intake. A preview never changes the active view or the clipboard."""
from collections import OrderedDict
import re
from time import monotonic
from urllib.parse import urlsplit, parse_qs

from PySide6.QtCore import Qt, QTimer, QObject, Signal, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout

from . import core, ui
from .history import video_key
from .widgets import CoverView, ElidedLabel, cover_url

_SHARE = {
    'mp.weixin.qq.com': r'/s/[A-Za-z0-9_-]{8,120}/?',
    'weixin.qq.com': r'/sph/[A-Za-z0-9_-]{5,120}/?',
    'channels.weixin.qq.com': r'/(?:finder-preview|web)/pages/(?:feed|sph)/?',
    'v.douyin.com': r'/[a-zA-Z0-9_-]{4,80}/?',
    'xhslink.com': r'/(?:o/)?[A-Za-z0-9_-]{4,100}/?',
    'xhslink.cn': r'/(?:o/)?[A-Za-z0-9_-]{4,100}/?',
    'b23.tv': r'/[a-zA-Z0-9_-]{4,60}/?',
    'youtu.be': r'/[a-zA-Z0-9_-]{11}/?',
}


def accepted(raw):
    from .extension_host import canonical_url
    if not raw or len(raw) > 3072 or not raw.startswith('https://') or re.search(r'[\x00-\x20\\]', raw):
        return None
    try:
        parts = urlsplit(raw)
        fields = parse_qs(parts.query, max_num_fields=64)
    except (UnicodeError, ValueError):
        return None
    host = parts.netloc.lower()
    if host == 'mp.weixin.qq.com' and parts.path == '/s' and {'__biz', 'mid', 'idx', 'sn'} <= fields.keys():
        return parts._replace(fragment='').geturl()
    if host == 'channels.weixin.qq.com' and not ('id' in fields or 'eid' in fields):
        return None
    if host in _SHARE and re.fullmatch(_SHARE[host], parts.path):
        return parts._replace(fragment='').geturl()
    return canonical_url(raw)


def quick_links(text):
    if not text or len(text) > 65536:
        return []
    urls = (accepted(u) for u in core.extract_urls(text))
    return list(dict.fromkeys(u for u in urls if u))[:5]


class Bubble(QFrame):
    def __init__(self, win):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        self.setObjectName('quickCard')
        from .gui import button
        self.setFixedWidth(392)
        self.action = None
        self.source = ''
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 13, 15, 14)
        layout.setSpacing(11)
        row = QHBoxLayout()
        self.cover = CoverView(100, 60, radius=8)
        row.addWidget(self.cover)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.subtitle = ElidedLabel('', 'meta')
        self.title = ElidedLabel('', 'rowLabel')
        col.addWidget(self.subtitle)
        col.addWidget(self.title)
        row.addLayout(col, 1)
        close = ui.IconButton('x', '忽略', size=26, icon_size=14)
        close.clicked.connect(win._receiver.dismiss)
        row.addWidget(close, 0, Qt.AlignTop)
        layout.addLayout(row)
        bar = QHBoxLayout()
        bar.addStretch()
        self.open = button('查看详情', self.show_item, 'ghost')
        self.download = button('下载', self.save, 'primary', icon='download')
        bar.addWidget(self.open)
        bar.addWidget(self.download)
        layout.addLayout(bar)
        self.timer = QTimer(self, singleShot=True, interval=9500)
        self.timer.timeout.connect(win._receiver.dismiss)
        self.win = win
        win.thumbs.loaded.connect(self.loaded)

    def loaded(self, url):
        if self.source == url:
            pm = self.win.thumbs.get(url)
            if pm:
                self.cover.set_pixmap(pm)

    def display(self, title, detail, platform='', url='', action=None, loading=False):
        from .theme import c
        self.setStyleSheet('QFrame#quickCard { background: %s; border: 1px solid %s; border-radius: 12px; }'
                           % (c('surface').name(), c('border').name()))
        self.source, self.action = url, action
        self.title.set_full_text(' '.join(title.split()))
        self.subtitle.set_full_text(detail)
        self.cover.set_placeholder(platform)
        self.loaded(url)
        self.open.setVisible(action is not None)
        self.download.setVisible(action is not None)
        self.adjustSize()
        area = (self.win.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        self.move(area.right() - self.width() - 18, area.bottom() - self.height() - 18)
        self.show()
        self.timer.start(45000 if loading else 9500)

    def save(self):
        self._choose(True)

    def show_item(self):
        self._choose(False)

    def _choose(self, download):
        action = self.action
        if action:
            self.win._receiver.dismiss()
            action(download)

    def hideEvent(self, ev):
        self.timer.stop()
        self.action = None
        self.source = ''
        super().hideEvent(ev)


class Receiver(QObject):
    linked = Signal(int, str)
    requested = Signal(int, str, str)
    changed = Signal()
    parsed = Signal(str, object, bool)
    failed = Signal(str, str, bool)

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.bubble = None
        self.host = None
        self.serial = 0
        self.starting = False
        self.problem = ''
        self.approval = None
        self._last_host = None
        self._listener = None  # Accessed only by the ordered IO worker.
        self._waiting = {}
        self.requested.connect(self._authorize, Qt.QueuedConnection)
        self.pending = set()
        self.latest_preview = None
        self.recent = OrderedDict()
        self.linked.connect(self._link, Qt.QueuedConnection)
        self.parsed.connect(self._parsed, Qt.QueuedConnection)
        self.failed.connect(self._failed, Qt.QueuedConnection)

    def attach(self, menu):
        self.manage_action = menu.addAction('浏览器扩展', self.manage)
        group = menu.addMenu('后台链接')
        for mode, name in [('off', '仅前台提示'), ('ask', '后台预览，点击下载'), ('auto', '复制即静默下载')]:
            action = group.addAction(name)
            action.setCheckable(True)
            action.setData(mode)
            action.setChecked(self.mode == mode)
        group.triggered.connect(lambda choice: self.set_mode(group, choice))

    @property
    def mode(self):
        return self.win.settings.extra.get('desktop_intake', 'off') if self.win.settings.auto_parse_clipboard else 'off'

    def set_mode(self, menu, action):
        mode = action.data()
        if mode != 'off':
            self.win.settings.auto_parse_clipboard = True
            self.win._last_clip = QGuiApplication.clipboard().text()
        self.win.settings.extra['desktop_intake'] = mode
        for option in menu.actions():
            option.setChecked(option.data() == mode)
        self.win._save_settings()
        self.dismiss()

    def dismiss(self):
        self.latest_preview = None
        if self.bubble:
            self.bubble.hide()

    def show(self, *args, **kwargs):
        if self.bubble is None:
            self.bubble = Bubble(self.win)
        self.bubble.display(*args, **kwargs)

    def manage(self):
        if not self.win.isVisible() or self.win.isMinimized():
            self.win._show_from_tray()
        else:
            self.win.raise_()
            self.win.activateWindow()
        self.win._open_settings('extension')
        if self.approval:
            self.approval.raise_()
            self.approval.activateWindow()

    @property
    def enabled(self):
        return self.win.settings.extra.get('browser_extension', True) is True

    def enable(self, enabled):
        self.win.settings.extra['browser_extension'] = bool(enabled)
        self.win._save_settings()
        if enabled:
            self.connect_host()
        else:
            self.disconnect_host()

    def connect_host(self):
        if (self.starting or self.host or not self.enabled or
                getattr(self.win, '_shutting_down', False)):
            return
        self.serial += 1
        seq = self.serial
        self._last_host = None
        self.problem = ''
        self.starting = True
        self.changed.emit()

        def begin():
            try:
                from .extension_host import serve
                self._listener = serve(lambda url: self.linked.emit(seq, url),
                                       lambda ext, req: self.requested.emit(seq, ext, req))
                return self._listener
            except Exception as exc:
                return exc

        def ready(host):
            if seq != self.serial:
                return
            self.starting = False
            if isinstance(host, Exception):
                self.problem = ('请退出旧版客户端，检查本机端口 18766 是否被占用后重试。'
                                if isinstance(host, OSError) and host.errno is not None and not host.filename else
                                '无法读取本地授权，请检查当前用户的数据目录及 Windows 加密服务。')
            else:
                self.host = self._last_host = host
                self._next_request()
            self.changed.emit()
        self.win._bg(begin, ready, '启动本机链接接收')

    def disconnect_host(self):
        self.serial += 1
        self._waiting.clear()
        if self.approval:
            self.approval.reject()
        self.host = None
        self.starting = False
        self.problem = ''

        def stop():
            # Also closes a listener that finished starting while the UI was closing.
            if self._listener:
                self._listener.close()
                self._listener = None
        self.win._bg(stop)
        self.changed.emit()

    def devices(self):
        return self._last_host.snapshot() if self._last_host and not self.starting else []

    def revoke(self, extension_id, client):
        host, seq = self._last_host, self.serial
        if not host or self.starting:
            return

        def done(ok):
            if self.serial == seq:
                self.changed.emit()
                self.win.notify('已撤销授权' if ok else '撤销失败，请重试', 'ok' if ok else 'error')

        def work():
            try:
                return host.revoke(extension_id, client)
            except Exception:
                return False
        self.win._bg(work, done, '撤销扩展授权')

    @Slot(int, str, str)
    def _authorize(self, seq, extension_id, client):
        if self.serial != seq or (not self.host and not self.starting):
            return
        if not self.approval or self.approval.client != client:
            self._waiting.setdefault(client, (extension_id, monotonic()))
        self._next_request()

    def _next_request(self):
        if not self._waiting or not self.host or self.approval:
            return
        from .extension_panel import Consent
        client = next(iter(self._waiting))
        extension_id, since = self._waiting.pop(client)
        seq, host = self.serial, self.host
        remaining = max(0, int((since + 115 - monotonic()) * 1000))
        dlg = self.approval = Consent(self.win, extension_id, client)

        def decided(result):
            self.approval = None
            dlg.deleteLater()
            if seq != self.serial:
                return
            def work():
                try:
                    return host.approve(client, bool(result))
                except Exception:
                    return False
            def done(ok):
                if seq != self.serial:
                    return
                if not ok and result:
                    self.show('授权未完成', '请从浏览器扩展重新申请授权')
                self.changed.emit()
                self._next_request()
            self.win._bg(work, done, '确认浏览器扩展')
        dlg.finished.connect(decided)
        if not remaining:
            dlg.reject()
            return
        QTimer.singleShot(remaining, dlg, dlg.reject)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    @Slot(int, str)
    def _link(self, seq, url):
        if (self.host or self.starting) and self.serial == seq:
            self.receive([url], True)

    def receive(self, urls, auto=False):
        for url in urls[:5]:
            if not accepted(url) or url in self.pending or len(self.pending) >= 8:
                continue
            if monotonic() - self.recent.get(url, -1e6) < 25:
                continue
            self.pending.add(url)
            if not auto:
                self.latest_preview = url
            self.win.parser.submit(url,
                lambda _u, video, u=url: self.parsed.emit(u, video, auto),
                lambda _u, msg, _raw, u=url: self.failed.emit(u, msg, auto),
                lambda _u, _col, u=url: self.failed.emit(u, '合集请在主窗口选择需要的作品', auto),
                probe=False)
            if not auto:
                self.show('正在读取作品信息…', urlsplit(url).hostname or '', loading=True)
                break

    @Slot(str, str, bool)
    def _failed(self, url, msg, auto):
        self.pending.discard(url)
        if not auto and self.latest_preview != url:
            return
        self.show('未能加入下载', str(msg)[:90])

    @Slot(str, object, bool)
    def _parsed(self, url, video, auto):
        if url not in self.pending:
            return
        self.pending.discard(url)
        if not auto and self.latest_preview != url:
            return
        if not video.options:
            self._failed(url, '没有可用的下载格式', auto)
            return
        art = cover_url(video.info)
        if auto:
            self.commit(url, video, True)
        else:
            if art:
                self.win.thumbs.request(art, video.info.get('webpage_url') or url)
            self.show(video.title, ' · '.join(filter(None, [video.platform, video.uploader])), video.platform, art,
                      lambda save: self.commit(url, video, save))

    def commit(self, url, video, save):
        key = video_key(video.info)
        def checked(history):
            win = self.win
            if save:
                if any(h['exists'] for h in history) or any(
                    video_key(t.video.info) == key and not t.section and t.status in (
                        core.QUEUED, core.RUNNING, core.MERGING, core.PAUSED)
                    for t in win.manager.tasks):
                    self.show(video.title, '已经下载或正在排队', video.platform)
                    return
                if monotonic() - self.recent.get(key, -1e6) < 25:
                    return
                self.recent[key] = self.recent[url] = monotonic()
                while len(self.recent) > 128:
                    self.recent.popitem(last=False)
            token = win._new_row(url, at=0)
            row = win.rows[token]
            row.pending_render = False
            win._on_parsed(token, video)
            row.hist = history
            if save:
                if not win._download_row(token, quiet=True):
                    self.show(video.title, '未能入队，请在主窗口查看', video.platform)
            else:
                win._show_from_tray()
                win.fresh = False
                win._go('parse')
                win._update_parse_mode()
        self.win._bg(lambda: self.win._history_of(video), checked, '查询本地作品')
