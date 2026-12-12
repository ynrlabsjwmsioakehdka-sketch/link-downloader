"""Run the native viewer against real files, without touching user settings or credentials."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / 'build' / 'viewer'
OUT.mkdir(exist_ok=True, parents=True)
state = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ['APPDATA'] = state.name
os.environ.setdefault('QT_MEDIA_BACKEND', 'ffmpeg')
if os.name != 'nt':
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt, QTimer, QThread
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from app import gui, theme
from app.config import DATA, Settings
from app.local_media import catalog, cut, export_copy, ffmpeg


def wait(check, what, timeout=12):
    until = time.monotonic() + timeout
    while not check():
        QTest.qWait(24)
        if time.monotonic() >= until:
            raise AssertionError('Timeout: ' + what)
    assert QThread.currentThread() == QApplication.instance().thread()


def sample(tmp):
    def make(dest, *args):
        subprocess.run([ffmpeg(), '-v', 'error', '-y', '-nostdin', *args, str(dest)], check=True, timeout=40)
        return dest
    video = make(tmp/'测试片.mp4', '-f','lavfi','-i','testsrc2=size=960x540:rate=30:duration=12',
                 '-f','lavfi','-i','sine=frequency=440:duration=12','-c:v','libx264','-threads','2',
                 '-pix_fmt','yuv420p','-c:a','aac','-movflags','faststart')
    album = tmp/'画集'
    album.mkdir()
    for i, name in enumerate(('01.png', '01_clean.png', '02.jpg', '03.jpg')):
        make(album/name, '-ss', str(i+1), '-i', str(video), '-frames:v','1')
    shutil.copyfile(video, album/'01.mp4')
    (album/'说明.txt').write_text('测试素材 · 第 1 组\n一段文案 #摄影', 'utf8')
    audio = cut(video,tmp/'声音.mp3',1200,3700,True,Event())
    clip = cut(video,tmp/'剪辑.mp4',1000,3000,False,Event())
    for file in (clip, audio):
        subprocess.run([ffmpeg(),'-v','error','-xerror','-i',str(file),'-f','null','-'],check=True)
    article = tmp/'本地阅读'
    article.mkdir()
    for file in (audio, video, album/'01.png'):
        shutil.copyfile(file, article/file.name)
    (article/'index.html').write_text('<main><h1>影像与声音</h1><p>第一节</p><img src="01.png">'
        '<audio controls src="声音.mp3"></audio><video><source src="测试片.mp4"></video>'
        '<p>第二节</p><video src="测试片.mp4"></video></main>', 'utf8')
    out = tmp/'导出'
    out.mkdir()
    backup = export_copy(article, out)
    assert len(catalog(backup).items) == 7
    return video, album, audio, article


def verify_extract(source, tmp):
    """Cut an interior interval, verify decoded timestamps, cancellation and source integrity."""
    def digest(path):
        with path.open('rb') as f:
            return hashlib.file_digest(f, 'sha256').hexdigest()

    before = digest(source)
    result = {}
    for audio in (False, True):
        out = tmp / ('摘录.mp3' if audio else '摘录.mp4')
        cut(source, out, 8500, 11750, audio, Event())
        maps = ['-map', '0:a:0']
        if not audio:
            maps += ['-map', '0:V:0']
        check = subprocess.run([ffmpeg(), '-nostdin', '-v', 'error', '-xerror', '-i', str(out),
                                *maps, '-progress', 'pipe:1', '-f', 'null', '-'],
                               check=True, timeout=30, stdout=subprocess.PIPE, text=True)
        times = [int(t.split('=')[1]) for t in check.stdout.splitlines() if t.startswith('out_time_us=')]
        assert abs(times[-1] - 3250000) < 150000
        result[out.suffix] = [out.stat().st_size, times[-1]]
        try:
            cut(source, out, 2000, 3600, audio, Event())
        except FileExistsError:
            pass
        else:
            raise AssertionError('same-name output was replaced')
    stop = Event()
    stop.set()
    target = tmp / '取消.mp4'
    try:
        cut(source, target, 0, 8000, False, stop)
    except InterruptedError:
        pass
    assert not target.exists() and not list(tmp.glob('.wanxiang-*'))
    assert digest(source) == before
    return result


def run(win, external):
    metrics, delays = {}, []
    def shot(name):
        QTest.qWait(180)
        assert win.grab().save(str(OUT/(name+'.png')))

    def observe():
        now = time.perf_counter()
        if delays:
            delays.append((now, (now-delays[-1][0])*1000))
        else:
            delays.append((now, 0))
    timer = QTimer(win, interval=40)
    timer.timeout.connect(observe)
    tmp = Path(state.name)
    video, album, audio, article = sample(tmp)
    metrics['exports'] = verify_extract(video, tmp)
    if external:
        clips = [item.path for item in catalog(external).items if item.kind == '视频']
        if clips:
            dest = tmp / '原片导出'
            dest.mkdir()
            metrics['external_exports'] = verify_extract(clips[min(2, len(clips)-1)], dest)
    timer.start()
    rows = [('抖音','实况图集 · 照片与文案',album,3),('小红书','图文笔记',album,3),
            ('微信公众号','影像与声音',article,0),('B站','动态画面测试',video,0),
            ('豆包','本地画廊',album,3),('微信视频号','短片测试',video,0),('B站','音频片段',audio,0)]
    if external:
        rows.append(('微信公众号', external.name,external,0))
    wait(lambda: win.history is not None, 'asynchronous history startup')
    for i,(platform,title,path,count) in enumerate(rows):
        win.history.add_record(str(i),title,platform,'原生回归','', '离线图文' if path==article else '',
                               str(path),0,count=count,caption='检索词 '+title)
    win.nav_library.click()
    page = win.pages['library']
    wait(lambda: page.model.rowCount()==len(rows), 'library')
    wait(lambda: len(page.covers.cache)>=len(rows), 'covers')
    shot('library')
    page.search.setText('检索词 实况')
    wait(lambda: page.model.rowCount()==1, 'search')
    idx = page.model.index(0)
    QTest.mouseClick(page.grid.viewport(), Qt.LeftButton, pos=page.grid.visualRect(idx).center())
    wait(lambda: getattr(win, '_viewer', None) and win._viewer.canvas.isVisible(), 'open gallery')
    v = win._viewer
    assert v.compare.isVisible() and v.motion.isVisible()
    assert v.record['caption'] == '检索词 实况图集 · 照片与文案'
    with patch('app.viewer.QApplication') as qt:
        v.copy.click()
        qt.clipboard.return_value.setText.assert_called_once_with(v.record['caption'])
    v.note.click()
    assert v.caption.toPlainText() == v.record['caption']
    v.note.click()
    v.zoom[1].click()
    assert v.canvas.factor > 1
    v.compare.click()
    wait(lambda: '_clean' in v.name._full, 'compare')
    shot('gallery')
    v.motion.click()
    v.player.sound.setMuted(True)
    wait(lambda: v.player.engine.position()>150 and v.player.screen.sink.videoFrame().isValid(), 'motion')
    v.leave()
    v.next.click()
    wait(lambda: '02.jpg' in v.name._full, 'gallery next')
    v.close_panel()
    QTest.qWait(50)
    page.search.clear()
    wait(lambda: page.model.rowCount()==len(rows), 'reset')
    page.platform.setCurrentText('B站')
    wait(lambda: page.model.rowCount()==2, 'platform')
    page.kind.setCurrentText('视频')
    wait(lambda: page.model.rowCount()==1, 'type')
    theme.apply(QApplication.instance(), 'dark')
    win.resize(980, 640)
    win._open_recent({'filepath':str(video),'title':'动态画面测试','platform':'B站'})
    v = win._viewer
    player = v.player
    player.sound.setMuted(True)
    wait(lambda: player.engine.position()>200, 'video')
    player.speed.setCurrentIndex(4)
    assert player.engine.playbackRate()==1.5
    player.edit.click()
    player.a.click()
    player.engine.setPosition(4600)
    wait(lambda: player.seek.value()>4400, 'seek')
    player.b.click()
    player.engine.pause()
    assert player.start < player.end
    with patch('app.playback.QFileDialog.getSaveFileName',return_value=(str(tmp/'真实截取.mp4'),'')):
        player.save_clip.click()
        wait(lambda: not v.saving and (tmp/'真实截取.mp4').is_file(), 'export selection')
    shot('player')
    QTest.keyClick(player.seek, Qt.Key_Home)
    wait(lambda: player.engine.position() < 100, 'keyboard seek')
    v.close_panel()
    QTest.qWait(40)
    theme.apply(QApplication.instance(), 'light')
    win.resize(1200, 820)
    for root in filter(None, (article,external)):
        opened = time.monotonic()
        win._open_recent({'filepath':str(root),'title':root.name,'platform':'微信公众号'})
        v = win._viewer
        player = v.player
        player.sound.setMuted(True)
        try:
            wait(lambda: v.reader and not v.reader.batch.isActive(), 'article')
        except AssertionError:
            print('reader status', v.wait.text(), bool(v.reader), v.jobs.closed, flush=True)
            raise
        metrics['local_reader_s' if root != article else 'fixture_reader_s'] = round(time.monotonic()-opened, 3)
        reader = v.reader
        QTest.qWait(350)
        assert all(n.height() >= n.heightForWidth(n.width()) for n in reader.paragraphs)
        win.resize(980, 640)
        QTest.qWait(180)
        assert all(n.height() >= n.heightForWidth(n.width()) for n in reader.paragraphs)
        win.resize(1200, 820)
        shot('article' if root == article else 'local-article')
        samples = []
        for i,block in reader.blocks.items():
            if block.item.kind == '音频':
                block.click()
                wait(lambda: player.engine.position()>50, 'audio')
            elif block.item.kind == '视频':
                reader.ensureWidgetVisible(block)
                QTest.qWait(40)
                block.click()
                try:
                    wait(lambda: player.engine.position()>200 and player.screen.sink.videoFrame().isValid(), 'first frame', 45)
                except AssertionError:
                    print('error', player.message.text(), player.engine.errorString(), player.engine.mediaStatus(),
                          player.engine.position(), player.engine.hasVideo(), player.screen.painted, flush=True)
                    raise
                player.engine.setPosition(9000)
                wait(lambda: player.engine.position()>9170, '9s')
                f = player.screen.sink.videoFrame()
                im = f.toImage()
                assert f.isValid() and im.width()>0 and f.startTime()>8_000_000
                assert player.screen.painted > 0
                samples.append([im.width(),im.height(), f.startTime(), hashlib.sha256(im.constBits()).hexdigest()[:12],
                                player.converted])
                if len(samples) == 1 or root != article:
                    shot('inline' if root==article else 'local-inline'+str(len(samples)))
                print('decoded', samples[-1], flush=True)
        assert len(samples) == (2 if root==article else sum(i.kind=='视频' for i in v.doc.items))
        metrics['fixture' if root==article else 'external'] = samples
        pics = [i for i,b in reader.blocks.items() if b.item.kind=='图文']
        if pics:
            reader.activate(pics[0])
            wait(lambda: v.canvas.isVisible(), 'image preview')
            v.leave()
            assert reader.isVisible()
        v.close_panel()
        QTest.qWait(80)
    # Send the same finished DownloadTask through the normal card and history callbacks.
    from app import core
    from app.material_studio.bridge import build_video
    url = 'https://www.xiaohongshu.com/explore/0123456789abcdef01234567'
    parsed = build_video(dict(title='已完成的笔记', assets=[dict(type='image',url='https://example.org/1.jpg')]),
                         'xiaohongshu',url)
    task = core.DownloadTask(parsed, parsed.options[0], str(tmp))
    task.status, task.progress, task.filepath = core.DONE, 1., str(album)
    win.settings.notify_done = win.settings.notify_sound = win.settings.open_dir_when_done = False
    win.manager.tasks.append(task)
    win._go('tasks')
    win._on_task_updated(task)
    card = win.task_views[task.id]
    QTest.qWait(90)
    QTest.mouseClick(card, Qt.LeftButton, pos=card.rect().center())
    wait(lambda: win._viewer and win._viewer.canvas.isVisible(), 'finished card')
    win.nav_step(-1)
    assert not win._viewer
    wait(lambda: win.history.lookup(parsed.info), 'persist')
    win._show_downloads()
    wait(lambda: any(r.isVisible() for r in win.findChildren(gui.HistoryRow)), 'history rows')
    entry = next(r for r in win.findChildren(gui.HistoryRow) if r.h['title']==parsed.title)
    QTest.mouseClick(entry, Qt.LeftButton, pos=entry.rect().center())
    wait(lambda: win._viewer and win._viewer.canvas.isVisible(), 'history card')
    win._viewer.close_panel()
    metrics['entry_points'] = ['library','task','history']
    # Long single-line JSON should never be laid out as a multi-megabyte paragraph.
    textfile = tmp / 'long.json'
    textfile.write_text('x' * (4 << 20) + 'y', encoding='utf8')
    win._open_recent({'filepath':str(textfile)})
    v = win._viewer
    wait(lambda: v.text.isVisible() and v.text.bar.isVisible(), 'paged text')
    assert len(v.text.body.toPlainText()) == v.text.CHARS
    v.text.forward.click()
    assert v.text.page == 1
    v.text.render(1000)
    assert '仅预览' in v.text.body.toPlainText()
    v.close_panel()
    win._open_recent({'filepath':str(video)})
    v = win._viewer
    v.hide()
    wait(lambda: v._player and v.player.path, 'hidden player')
    QTest.qWait(300)
    assert not v.player.engine.isPlaying()
    v.dispose()
    win._open_recent({'filepath':str(article)})
    wait(lambda: win._viewer.reader is not None, 'scroll reader')
    reader = win._viewer.reader
    calls = []
    reader.scan.timeout.connect(lambda: calls.append(True))
    for _ in range(16):
        reader.schedule_scan()
        QTest.qWait(10)
    assert calls
    metrics['scheduled_scans'] = len(calls)
    win._viewer.close_panel()
    for i in range(12):
        win._open_recent({'filepath':str(album if i%2 else article)})
        QTest.qWait(8)
        win._viewer.close_panel()
        QTest.qWait(10)
    QTest.qWait(400)
    timer.stop()
    assert win._viewer is None
    ms = sorted(d for _,d in delays)
    metrics['timer_ms'] = [round(ms[int(len(ms)*.95)],1),round(max(ms),1)]
    (OUT/'metrics.json').write_text(json.dumps(metrics, indent=2),'utf8')
    print(metrics, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--article',type=Path)
    args = parser.parse_args()
    Path(DATA).mkdir(parents=True,exist_ok=True)
    Settings(check_app_update=False,check_core_update=False,hotkey='').save()
    app = gui.setup_app([])
    errors = []
    def hook(*args):
        errors.append(args)
        sys.__excepthook__(*args)
    sys.excepthook = hook
    with patch.object(gui.MainWindow,'_setup_tray'), patch.object(gui.MainWindow,'_check_bili'), \
            patch.object(gui.MainWindow,'_apply_hotkey'), patch.object(gui.ThumbLoader,'request'):
        win = gui.MainWindow()
        win.pan.start = lambda *_: None
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.tray = None
        win.resize(1200,820)
        win.show()
        theme.apply(app,'light')
        try:
            run(win,args.article)
            assert not errors, errors[:1]
        finally:
            if getattr(win,'_viewer',None):
                win._viewer.close_panel()
            win.hide()
            QTest.qWait(100)
            win._io.shutdown(wait=True)
            win.history.conn.close()
