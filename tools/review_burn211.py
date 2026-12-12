"""Check the optional Bilibili overlay encoder independent of download timings."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import danmaku
from app.local_media import ffmpeg


def verify(path):
    binary = ffmpeg()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        clip = root / 'source.mp4'
        subtitle = root / 'source.ass'
        output = root / 'burned.mp4'
        subprocess.run([binary, '-v', 'error', '-nostdin', '-i', str(path), '-t', '4',
                        '-map', '0:V:0', '-map', '0:a:0', '-c', 'copy', clip], check=True, timeout=60)
        xml = root / 'source.xml'
        xml.write_text('<i><d p="0.1,1,25,16777215,1,0,1,1">弹幕版播放验证</d></i>', 'utf8')
        danmaku.convert_file(xml, subtitle)
        assert '弹幕版播放验证' in subtitle.read_text('utf-8-sig')
        t = monotonic()
        progress = []
        danmaku.burn(binary, str(clip), str(subtitle), str(output), duration=4, on_progress=progress.append)
        wall = monotonic()-t
        proc = subprocess.run([binary, '-hide_banner', '-nostdin', '-xerror', '-threads', '2', '-i', output,
                               '-map', '0:V:0', '-map', '0:a:0', '-f', 'null', '-'], check=True,
                              timeout=80, stderr=subprocess.PIPE, encoding='utf8', errors='replace')
        assert '60 fps' in proc.stderr and progress and progress[-1] > .8
        print('ASS + 60 fps + audio verified', output.stat().st_size, 'bytes, render', round(wall, 2), 's')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    args = parser.parse_args()
    verify(args.video.resolve(strict=True))
