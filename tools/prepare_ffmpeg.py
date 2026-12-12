"""源码版准备 Windows FFmpeg。不联网，不覆盖已有工具。"""
from pathlib import Path
import os
import shutil
import tempfile


def prepare(root):
    target = Path(root) / 'ffmpeg' / 'ffmpeg.exe'
    if target.is_file():
        return target
    import imageio_ffmpeg
    bundled = Path(imageio_ffmpeg.__file__).parent / 'binaries'
    source = next(bundled.glob('ffmpeg-win-x86_64-*.exe'), None)
    if source is None:
        raise RuntimeError('未找到 imageio-ffmpeg 的 Windows x64 组件，请安装 requirements-material.txt')
    target.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
        temp = Path(f.name)
    try:
        shutil.copyfile(source, temp)
        if not target.exists():
            os.rename(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return target


if __name__ == '__main__':
    print(prepare(Path(__file__).resolve().parents[1]))
