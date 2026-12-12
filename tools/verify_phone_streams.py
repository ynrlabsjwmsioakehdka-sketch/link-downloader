"""在隔离目录运行 Android Python 桥，按首选视频下载并用桌面 FFmpeg 严格解码。

脚本不能替代设备上的 MediaMuxer、存储和播放器验收。只输出画质与文件摘要。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'android/app/src/main/python')]


class Progress:
    def __init__(self):
        self.events = 0

    def is_cancelled(self):
        return False

    def on_progress(self, done, total, speed, stage):
        self.events += 1


def digest(path):
    with path.open('rb') as stream:
        return {'size': path.stat().st_size, 'sha256_16': hashlib.file_digest(stream, 'sha256').hexdigest()[:16]}


def check(phone, text, output, ffmpeg):
    started = time.monotonic()
    urls = json.loads(phone.extract_urls(text))
    if len(urls) != 1:
        raise ValueError('需要单个视频链接')
    row = json.loads(phone.parse(urls[0], False))
    if row.get('error'):
        return {'status': 'parse_failed', 'error': row['error'].split('：')[0].split('http')[0][:64]}
    result = {'platform': row['platform'], 'videos': [o['tag'] for o in row['options'] if o['kind'] == 'video']}
    if not row['options'] or row['options'][0]['kind'] != 'video':
        return dict(result, status='no_video')
    info, opts = phone._infos[row['key']]
    result['engine'] = info.get('material_source') or 'native'
    result['parse_s'] = round(time.monotonic() - started, 2)
    progress = Progress()
    outcome = json.loads(phone.download(row['key'], 0, str(output), progress, False))
    if outcome.get('error'):
        return dict(result, status='download_failed')
    files = [Path(p) for p in outcome['files']]
    result.update(tracks=[digest(p) for p in files], selected=opts[outcome['index']].label,
                  progress_events=progress.events, download_s=round(time.monotonic() - started - result['parse_s'], 2))
    path = files[0]
    if len(files) == 2:
        path = output / ('joined.' + outcome['ext'])
        subprocess.run([ffmpeg, '-v', 'error', '-i', files[0], '-i', files[1], '-map', '0:v:0',
                        '-map', '1:a:0', '-c', 'copy', path], check=True, capture_output=True, timeout=180)
        result['joined'] = digest(path)
    process = subprocess.run([ffmpeg, '-hide_banner', '-nostats', '-xerror', '-i', path,
                              '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-'],
                             capture_output=True, timeout=180)
    details = process.stderr.decode(errors='replace').splitlines()
    result['streams'] = [s.strip()[:180] for s in details if 'Stream #' in s and
                         ('Audio:' in s or 'Video:' in s)][:2]
    result['decode'] = process.returncode
    result['status'] = 'ok' if process.returncode == 0 else 'decode_failed'
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('urls', nargs='+')
    cli.add_argument('--ffmpeg', default=str(ROOT / 'ffmpeg' / 'ffmpeg.exe'))
    args = cli.parse_args()
    ok = True
    with tempfile.TemporaryDirectory() as base:
        for name in ('HOME', 'APPDATA', 'LOCALAPPDATA', 'USERPROFILE'):
            os.environ[name] = base
        import android_bridge as phone
        phone.init(base, base)
        try:
            for index, url in enumerate(args.urls):
                try:
                    report = check(phone, url, Path(base) / str(index), args.ffmpeg)
                except Exception as exc:
                    report = {'status': type(exc).__name__}
                ok &= report['status'] == 'ok'
                print(json.dumps(report, ensure_ascii=False), flush=True)
        finally:
            phone._history.conn.close()
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
