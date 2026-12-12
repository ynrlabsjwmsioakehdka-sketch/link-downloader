"""One native video surface per viewer, reused by inline article blocks and live photos."""
from __future__ import annotations

import tempfile
from functools import partial
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QPainter, QColor
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QSlider, QVBoxLayout,
                               QSizePolicy, QWidget)

from . import ui
from .gui import button, label
from .local_media import cut


def stamp(ms):
    minutes, seconds = divmod(max(0, ms) // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return (f'{hours}:' if hours else '') + f'{minutes:02d}:{seconds:02d}'


class Seek(QSlider):
    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.setSliderDown(True)
            self.mouseMoveEvent(ev)
        else:
            super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self.isSliderDown():
            self.setValue(round(self.maximum() * ev.position().x() / max(1, self.width())))

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self.setSliderDown(False)
        else:
            super().mouseReleaseEvent(ev)


class Token:
    def __init__(self):
        self.cancel = Event()

    def check_cancelled(self):
        if self.cancel.is_set():
            raise InterruptedError()


def _compatible(path, token):
    from ms_vendor.platform_adapters.wechat_video import prepare_playback_copy
    temp = tempfile.TemporaryDirectory(prefix='wanxiang-video-', ignore_cleanup_errors=True)
    try:
        token.check_cancelled()
        result = prepare_playback_copy(path, Path(temp.name) / 'playback.mp4', token)
        return temp, result
    except Exception:
        temp.cleanup()
        raise


class Surface(QWidget):
    """Paint only the latest native frame, in the same backing store as the scroll area."""
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.sink = QVideoSink(self)
        self.sink.videoFrameChanged.connect(self.invalidate, Qt.QueuedConnection)
        self.options = QVideoFrame.PaintOptions()
        self.options.aspectRatioMode = Qt.KeepAspectRatio
        self.options.backgroundColor = QColor(20, 20, 20)
        self.painted = 0

    @Slot()
    def invalidate(self):
        self.update()

    def paintEvent(self, event):
        frame = self.sink.videoFrame()
        with QPainter(self) as painter:
            if frame.isValid():
                frame.paint(painter, self.rect(), self.options)
                self.painted += 1
            else:
                painter.fillRect(self.rect(), self.options.backgroundColor)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()


class Player(QWidget):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.engine = QMediaPlayer(self)
        self.sound = QAudioOutput(self)
        self.engine.setAudioOutput(self.sound)
        self.screen = Surface()
        self.screen.setCursor(Qt.PointingHandCursor)
        self.screen.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.screen.clicked.connect(self.toggle)
        self.token = Token()
        self.temp = self.path = self.start = self.end = None
        self.resume = None
        self.video = self.converted = False
        self.monitor = QTimer(self, interval=900)
        self.monitor.timeout.connect(self.check_picture)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.screen, 1)
        self.message = label('', 'metaError', True)
        self.message.setTextFormat(Qt.PlainText)
        self.message.hide()
        layout.addWidget(self.message)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.play = ui.IconButton('play', '播放 / 暂停（空格）', variant='primary')
        self.play.clicked.connect(self.toggle)
        bar.addWidget(self.play)
        self.time = label('00:00 / 00:00', 'metaStrong')
        bar.addWidget(self.time)
        self.seek = Seek(Qt.Horizontal)
        self.seek.setCursor(Qt.PointingHandCursor)
        self.seek.setRange(0, 0)
        self.seek.sliderReleased.connect(lambda: self.engine.setPosition(self.seek.value()))
        self.seek.actionTriggered.connect(self.seek_action)
        self.seek.valueChanged.connect(self.tick)
        self.seek.setAccessibleName('播放进度')
        self.seek.setStyleSheet('QSlider::groove:horizontal {height:4px;background:#858582;border-radius:2px}'
                                'QSlider::sub-page:horizontal {background:#d97757;border-radius:2px}'
                                'QSlider::handle:horizontal {background:#d97757;width:12px;margin:-4px 0;border-radius:6px}')
        bar.addWidget(self.seek, 1)
        self.mute = button('静音', lambda: self.sound.setMuted(not self.sound.isMuted()), 'small')
        self.sound.mutedChanged.connect(lambda on: self.mute.setText('取消静音' if on else '静音'))
        bar.addWidget(self.mute)
        self.speed = ui.Combo()
        self.speed.setAccessibleName('播放速度')
        for rate in (.5, .75, 1, 1.25, 1.5, 2, 3):
            self.speed.addItem(f'{rate:g}×', rate)
        self.speed.setCurrentIndex(2)
        self.speed.currentIndexChanged.connect(lambda: self.engine.setPlaybackRate(self.speed.currentData()))
        bar.addWidget(self.speed)
        self.compat = button('兼容播放', self.compatible, 'small', '生成临时 H.264 播放副本，保留原片')
        bar.addWidget(self.compat)
        self.edit = button('截取 / 提取音频', self.toggle_tools, 'ghost', icon='scissors')
        bar.addWidget(self.edit)
        layout.addLayout(bar)
        self.tools = QWidget()
        line = QHBoxLayout(self.tools)
        line.setContentsMargins(0, 0, 0, 0)
        self.a = button('设起点', lambda: self.mark(True), 'small')
        self.b = button('设终点', lambda: self.mark(False), 'small')
        self.save_clip = button('导出片段', lambda: self.extract(False), 'primary')
        for w in (self.a, self.b, button('重置', self.reset, 'ghost')):
            line.addWidget(w)
        line.addStretch()
        line.addWidget(button('提取 MP3', lambda: self.extract(True), 'ghost', icon='music'))
        line.addWidget(self.save_clip)
        layout.addWidget(self.tools)
        self.tools.hide()
        self.engine.durationChanged.connect(self.duration)
        self.engine.positionChanged.connect(self.position)
        self.engine.playbackStateChanged.connect(self.state)
        self.engine.errorOccurred.connect(self.error)
        self.engine.mediaStatusChanged.connect(self.progress)
        self.hide()

    def load(self, path, video, converted=False, resume=None):
        self.stop()
        self.video, self.path, self.converted = video, path, converted
        self.resume = resume
        self.screen.painted = 0
        self.message.hide()
        self.screen.setVisible(video)
        self.engine.setVideoSink(self.screen.sink if video else None)
        self.screen.setAccessibleName(path.name)
        self.save_clip.setVisible(video)
        self.compat.setVisible(video and not converted)
        self.compat.setEnabled(True)
        self.seek.setRange(0, 0)
        self.duration(0)
        self.reset()
        if resume:
            self.start, self.end, a, b, expanded, _ = resume
            self.a.setText(a)
            self.b.setText(b)
            self.tools.setVisible(expanded)
        self.show()
        self.engine.setSource(QUrl.fromLocalFile(str(path)))
        self.engine.setPlaybackRate(self.speed.currentData())
        # The file may have finished loading while the owner was hidden in the tray.
        if self.owner.isVisible():
            self.engine.play()
        if video and not converted:
            self.monitor.start()

    def progress(self, status):
        if status == QMediaPlayer.LoadedMedia and self.resume:
            pos = self.resume[-1]
            self.resume = None
            if pos > 0:
                self.engine.setPosition(pos)
        if status in (QMediaPlayer.EndOfMedia, QMediaPlayer.InvalidMedia):
            self.monitor.stop()
            if self.path and self.video and not self.converted and not self.screen.painted:
                self.compatible()

    def error(self, *_):
        self.monitor.stop()
        if self.path:
            if self.video and not self.converted and self.compat.isEnabled():
                token = self.token
                QTimer.singleShot(0, self, lambda: self.compatible() if token is self.token else None)
                return
            self.message.setText('无法解码，请尝试兼容播放' if self.video and not self.converted else
                                 '无法播放，请检查文件是否完整')
            self.message.show()

    def check_picture(self):
        if self.screen.sink.videoFrame().isValid():
            self.monitor.stop()
        elif self.engine.position() > 2500 and not self.converted:
            self.monitor.stop()
            self.compatible()

    def compatible(self):
        if not self.path or self.converted or not self.compat.isEnabled():
            return
        self.monitor.stop()
        self.engine.pause()
        self.compat.setEnabled(False)
        self.message.setText('正在生成临时兼容副本，原文件保持不变…')
        self.message.show()
        original, token = self.path, self.token
        state = (self.start, self.end, self.a.text(), self.b.text(), self.tools.isVisible(),
                 self.engine.position() if self.screen.painted else 0)
        def ready(result):
            if isinstance(result, Exception):
                if token is self.token:
                    self.message.setText(str(result) or '无法生成兼容副本')
                    self.compat.setEnabled(True)
                return
            temp, path = result
            if token is not self.token:
                temp.cleanup()
                return
            self.load(path, True, True, state)
            self.temp = temp
            self.path = original
        self.owner.jobs.submit(partial(_compatible, original, token), ready)

    def state(self, state):
        self.play.set_icon('pause' if state == QMediaPlayer.PlayingState else 'play')

    def toggle(self):
        if self.engine.playbackState() == QMediaPlayer.PlayingState:
            self.engine.pause()
        elif self.path and self.compat.isEnabled():
            self.engine.play()

    def duration(self, ms):
        self.seek.setMaximum(ms)
        self.edit.setEnabled(ms > 0)
        self.tick(self.seek.value())

    def position(self, ms):
        if not self.seek.isSliderDown():
            self.seek.setValue(ms)

    def tick(self, ms):
        self.time.setText(f'{stamp(ms)} / {stamp(self.seek.maximum())}')

    def seek_action(self, _action):
        if not self.seek.isSliderDown():
            self.engine.setPosition(self.seek.sliderPosition())

    def toggle_tools(self):
        self.tools.setVisible(not self.tools.isVisible())

    def reset(self):
        self.start = self.end = None
        self.a.setText('设起点')
        self.b.setText('设终点')

    def mark(self, first):
        value = self.seek.value()
        if first:
            self.start = value
        else:
            self.end = value
        (self.a if first else self.b).setText(('起点 ' if first else '终点 ') + stamp(value) + f'.{value % 1000:03d}')

    def extract(self, audio):
        first = self.start or 0
        last = self.end if self.end is not None else self.engine.duration()
        if last <= first:
            self.owner.status('请将终点设在起点之后')
            return
        ext = '.mp3' if audio else '.mp4'
        self.engine.pause()
        name = self.path.with_name(self.path.stem + ('-音频' if audio else '-片段') + ext)
        dest = QFileDialog.getSaveFileName(self, '导出为新文件', str(name), f'媒体文件 (*{ext})',
                                           options=QFileDialog.DontConfirmOverwrite)[0]
        if dest:
            self.owner.save(partial(cut, self.path, Path(dest).with_suffix(ext), first, last, audio,
                                    self.owner.cancel))

    def stop(self):
        self.token.cancel.set()
        self.token = Token()
        self.monitor.stop()
        self.path = None
        self.engine.stop()
        self.engine.setVideoSink(None)
        self.engine.setSource(QUrl())
        self.screen.sink.setVideoFrame(QVideoFrame())
        self.hide()
        self.tools.hide()
        if self.temp:
            self.temp.cleanup()
            self.temp = None
