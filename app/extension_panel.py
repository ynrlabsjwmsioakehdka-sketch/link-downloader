"""Desktop-only controls for the local browser receiver. No credential is passed to a widget."""
from pathlib import Path
import sys

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QDialog, QHBoxLayout, QVBoxLayout, QWidget

from . import APP_NAME, ui
from .config import ROOT
from .gui import button, label, restyle


def extension_folder():
    return Path(getattr(sys, '_MEIPASS', ROOT)) / 'extension'


class Consent(QDialog):
    """A single nonblocking, expiring prompt. Remains visible when the main window is in the tray."""
    def __init__(self, win, extension_id, client):
        super().__init__(None, Qt.Dialog | Qt.WindowStaysOnTopHint | Qt.WindowCloseButtonHint)
        self.setWindowTitle(f'{APP_NAME} · 浏览器扩展')
        self.setWindowIcon(win.windowIcon())
        self.setAttribute(Qt.WA_QuitOnClose, False)
        if win.testAttribute(Qt.WA_DontShowOnScreen):
            self.setAttribute(Qt.WA_DontShowOnScreen)
        self.client = client
        self.setMinimumWidth(452)
        body = QVBoxLayout(self)
        body.setContentsMargins(26, 22, 26, 20)
        body.setSpacing(12)
        body.addWidget(label('允许此浏览器发送作品链接吗？', 'dialogTitle', True))
        body.addWidget(label('授权后，万象下载器会接收你从扩展发送的链接并加入下载队列。'
                             '下次将自动连接，可随时在设置中撤销。', 'dialogText', True))
        body.addWidget(label(f'扩展 ID  {extension_id}\n浏览器标识  {client[:8]}', 'metaStrong', True))
        body.addWidget(label('请核对扩展弹窗中的浏览器标识。若非本人操作，请拒绝。', 'metaBusy', True))
        controls = QHBoxLayout()
        controls.addStretch()
        self.deny = button('拒绝', self.reject)
        self.allow = button('允许连接', self.accept, 'primary')
        # Pressing Enter elsewhere while this appears must never authorize a browser.
        for choice in (self.deny, self.allow):
            choice.setAutoDefault(False)
            controls.addWidget(choice)
        body.addSpacing(4)
        body.addLayout(controls)
        self.deny.setFocus()
        self.adjustSize()


class ExtensionPanel(QWidget):
    def __init__(self, win):
        super().__init__()
        self.setObjectName('clear')
        self.win, self.receiver = win, win._receiver
        self.rows = {}
        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(9)
        body.addWidget(label('浏览器扩展', 'sectionTitle'))
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(label('接收 Chrome 和 Edge 的作品链接', 'rowLabel', True), 1)
        self.badge = label('等待连接', 'tagInfo')
        top.addWidget(self.badge, 0, Qt.AlignVCenter)
        self.switch = ui.Toggle(self.receiver.enabled)
        self.switch.setAccessibleName('接收浏览器扩展链接')
        self.switch.clicked.connect(self.receiver.enable)
        top.addWidget(self.switch)
        body.addLayout(top)
        note = QHBoxLayout()
        self.info = label('', 'rowDesc', True)
        note.addWidget(self.info, 1)
        self.retry = button('重试', self.receiver.connect_host, 'small')
        note.addWidget(self.retry)
        body.addLayout(note)
        body.addSpacing(9)
        body.addWidget(ui.HLine())
        body.addSpacing(9)
        self.devices = label('', 'sectionTitle')
        body.addWidget(self.devices)
        self.empty = label('', 'rowDesc', True)
        body.addWidget(self.empty)
        self.devices_box = QVBoxLayout()
        self.devices_box.setSpacing(12)
        body.addLayout(self.devices_box)
        body.addSpacing(9)
        body.addWidget(ui.HLine())
        body.addSpacing(9)
        body.addWidget(label('首次加载', 'sectionTitle'))
        body.addWidget(label('1. 在浏览器地址栏打开扩展管理页，开启「开发者模式」。', 'rowLabel', True))
        links = QHBoxLayout()
        for name, url in [('Chrome', 'chrome://extensions/'), ('Edge', 'edge://extensions/')]:
            links.addWidget(button(f'复制 {name} 管理页地址',
                                   lambda _=False, u=url: self.copy(u), 'small'))
        links.addStretch()
        body.addLayout(links)
        body.addWidget(label('2. 点击「加载已解压的扩展程序」，选择下方按钮打开的文件夹。', 'rowLabel', True))
        folder = QHBoxLayout()
        self.open = button('打开扩展文件夹', self.open_folder, 'primary', icon='folder')
        folder.addWidget(self.open)
        folder.addWidget(button('复制文件夹路径', lambda: self.copy(str(extension_folder())), 'ghost'))
        folder.addStretch()
        body.addLayout(folder)
        body.addWidget(label('3. 打开「发送到万象」扩展，在本机弹窗点击「允许连接」。'
                             '重启客户端或浏览器后会自动重连。', 'rowLabel', True))
        self.timer = QTimer(self, interval=1500)
        self.timer.timeout.connect(self.refresh)
        self.receiver.changed.connect(self.refresh)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def copy(self, value):
        QGuiApplication.clipboard().setText(value)
        self.win.notify('已复制')

    def open_folder(self):
        path = extension_folder()
        def checked(ok):
            if not ok or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                self.win.notify('无法打开扩展文件夹，请从本版发布页下载扩展 ZIP', 'error')
        self.win._bg(lambda: (path / 'manifest.json').is_file(), checked, '检查扩展文件夹')

    def refresh(self):
        receiver = self.receiver
        self.switch.setChecked(receiver.enabled)
        devices = receiver.devices()
        active = sum(bool(item['online']) for item in devices) if receiver.host else 0
        if not receiver.enabled:
            status, description = '已关闭', '已停止接收链接。重新开启后，本机已授权的浏览器可自动连接。'
        elif receiver.problem:
            status, description = '启动失败', receiver.problem
        elif not receiver.host:
            status, description = '启动中', '正在准备本机连接…'
        elif active:
            status, description = '已连接', '收到作品链接后将自动加入下载队列。浏览器关闭后，连接状态可能延迟约两分钟更新。'
        else:
            status, description = '等待连接', '本机服务已开启。打开浏览器扩展即可连接，首次使用需在电脑上确认。'
        style = 'tagOk' if active else 'tagAccent' if receiver.problem else 'tagInfo'
        if style != self.badge.objectName():
            restyle(self.badge, style)
        self.badge.setText(status)
        self.badge.setMinimumWidth(self.badge.sizeHint().width())
        self.info.setText(description)
        self.retry.setVisible(bool(receiver.problem))
        self.devices.setText(f'已授权的浏览器 · {len(devices)}' if devices else '已授权的浏览器')
        self.empty.setVisible(not devices)
        self.empty.setText('尚无授权。仅允许你正在使用的浏览器连接。' if receiver.host else '开启服务后可查看已授权列表。')
        for client in list(self.rows):
            if not any(item['client'] == client for item in devices):
                row, _, _ = self.rows.pop(client)
                self.devices_box.removeWidget(row)
                row.hide()
                row.deleteLater()
        for item in devices:
            client = item['client']
            if client not in self.rows:
                self.rows[client] = self.make_row(item['id'], client)
            _, title, _ = self.rows[client]
            online = '已连接' if receiver.host and item['online'] else '离线'
            title.setText(f'万象下载器 · {client[:8]}   {online}')

    def make_row(self, ident, client):
        row = QWidget()
        row.setObjectName('clear')
        box = QHBoxLayout(row)
        box.setContentsMargins(0, 0, 0, 0)
        text = QVBoxLayout()
        text.setSpacing(3)
        title = label('', 'rowLabel', True)
        text.addWidget(title)
        details = label(f'扩展 ID  {ident}', 'meta', True)
        details.setTextInteractionFlags(Qt.TextSelectableByMouse)
        text.addWidget(details)
        box.addLayout(text, 1)
        revoke = button('撤销授权', lambda: self.receiver.revoke(ident, client), 'danger')
        box.addWidget(revoke)
        self.devices_box.addWidget(row)
        return row, title, revoke
