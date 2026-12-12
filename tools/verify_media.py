"""对有权下载的分享链接做端到端检测。临时目录隔离，不记录临时链接或账号信息。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def check(url, out):
    from app import core
    from app.config import Settings, ffmpeg_dir
    settings = Settings(connections=4, max_concurrent=1, embed_cover=False, burn_danmaku=False)
    started = time.monotonic()
    result = {}
    videos = []
    parser = core.Parser(lambda: settings, lambda *_: None)
    def failed(_, message, raw):
        result['error'] = message.split('：')[0][:60]

    try:
        parser._run(url, lambda _, video: videos.append(video), failed, None, False)
    finally:
        parser.pool.shutdown()
    if not videos:
        return result
    video = videos[0]
    result.update(platform=video.platform, plugin=video.info.get('material_source'), choices=len(video.options),
                  videos=[o.tag for o in video.options if o.kind == 'video'])
    if not video.options:
        return dict(result, error='没有可下载的格式')
    task = core.DownloadTask(video, video.options[0], str(out))
    task.save_subs = task.save_danmaku = False
    finished = threading.Event()
    manager = core.DownloadManager(lambda: settings,
        lambda t: finished.set() if not t.active else None, lambda *_: None)
    manager.add(task)
    if not finished.wait(180):
        manager.cancel(task)
        finished.wait(30)
    result['status'] = task.status
    result['selected'] = task.option.label
    if task.status != core.DONE:
        result['failure'] = core.friendly_error(task.error)[0].split('：')[0][:60]
        return result
    path = Path(task.filepath)
    files = [path] if path.is_file() else list(path.rglob('*'))
    saved = []
    for file in files:
        if not file.is_file():
            continue
        with file.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()[:16]
        record = dict(ext=file.suffix, size=file.stat().st_size, sha256_16=digest)
        if file.suffix in ('.mp4', '.m4a', '.mp3', '.webm') and ffmpeg_dir():
            cmd = [str(Path(ffmpeg_dir()) / 'ffmpeg.exe'), '-v', 'error', '-xerror', '-i', str(file)]
            if video.platform == 'B站':
                cmd += ['-map', '0:v:0', '-map', '0:a:0']
            record['decode'] = subprocess.run(cmd + ['-f', 'null', '-'], capture_output=True, timeout=150).returncode
        if file.name == 'manifest.json':
            record['complete'] = json.loads(file.read_text(encoding='utf-8')).get('complete')
        saved.append(record)
    return dict(result, files=saved, seconds=round(time.monotonic() - started, 2))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('urls', nargs='+')
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as base:
        os.environ['APPDATA'] = base
        for i, url in enumerate(args.urls):
            try:
                print(json.dumps(check(url, Path(base) / str(i)), ensure_ascii=False), flush=True)
            except Exception as exc:
                print(type(exc).__name__, flush=True)
