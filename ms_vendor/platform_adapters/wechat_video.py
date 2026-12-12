"""Validate local article videos and prepare a browser-compatible playback file.

Called only inside download or viewer workers. Android registers its MediaExtractor /
MediaMuxer bridge during startup. Keep this module free from desktop imports.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import threading

_DEVICE = None
_CONVERT = threading.BoundedSemaphore(1)


def set_merger(merger):
    """Register the process-wide Android media bridge, never an Activity."""
    global _DEVICE
    _DEVICE = merger


class VideoError(ValueError):
    """Messages are safe for the offline manifest and contain no URLs or paths."""


def _check(task):
    if hasattr(task, "check_cancelled"):
        task.check_cancelled()


def _stage(task, title):
    if hasattr(task, "update"):
        task.update(current=title)


def _run(args, task, timeout=45):
    import shutil
    import subprocess
    import time
    from tempfile import TemporaryFile
    from app.config import ffmpeg_dir

    binary = str(Path(directory) / "ffmpeg.exe") if (directory := ffmpeg_dir()) else shutil.which("ffmpeg")
    if not binary:
        raise VideoError("找不到 FFmpeg，无法校验视频轨")
    _check(task)
    # A temporary file keeps verbose diagnostics out of logs and avoids pipe backpressure.
    with TemporaryFile() as log:
        deadline = time.monotonic() + timeout
        with subprocess.Popen(
            [binary, "-hide_banner", "-nostdin", "-nostats", "-xerror", "-abort_on", "empty_output", *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        ) as proc:
            try:
                while proc.poll() is None:
                    _check(task)
                    if time.monotonic() > deadline:
                        raise VideoError("处理视频超时")
                    try:
                        proc.wait(timeout=.2)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        _check(task)
        log.seek(0)
        return proc.returncode, log.read(128 * 1024).decode("utf-8", "replace")


def _input(path):
    # Do not let a downloaded file trigger a network protocol or playlist lookup.
    return ["-protocol_whitelist", "file", "-format_whitelist",
            "mov,matroska,webm,mpegts,aac,mp3,avi,mpeg,asf,flv,ogg,flac,wav",
            "-threads", "2", "-i", str(path)]


def _probe(path, task):
    # Uppercase V excludes album art. A valid MP4 header alone can describe an audio-only file.
    code, log = _run([*_input(path), "-map", "0:V:0", "-frames:v", "1", "-f", "null", "-"], task)
    sources = [s for s in log.partition("Stream mapping:")[0].splitlines()
               if re.match(r"\s*Stream #0:\d+", s) and "(attached pic)" not in s]
    video = next((line for line in sources if "Video:" in line), "")
    audio = next((line for line in sources if "Audio:" in line), "")
    if not video:
        raise VideoError("仅有音频，缺少视频轨" if audio else "未找到视频轨")
    if code:
        raise VideoError("视频首帧解码失败")
    compatible = bool(re.search(r"Video: h264\b", video) and re.search(r"\byuv420p\b", video))
    return compatible, audio


def _aac(path, task):
    code, log = _run([*_input(path), "-map", "0:a:0", "-frames:a", "1", "-f", "null", "-"], task)
    if code:
        raise VideoError("音轨解码失败")
    return bool(re.search(r"Stream #0:[^\n]+Audio: aac\b", log.partition("Stream mapping:")[0]))


def _convert(args, output, task):
    while not _CONVERT.acquire(timeout=.2):
        _check(task)
    try:
        code, _ = _run(["-loglevel", "error", *args, "-movflags", "+faststart", "-f", "mp4",
                        "-y", str(output)], task, timeout=3600)
        if code:
            raise VideoError("视频封装失败")
    finally:
        _CONVERT.release()


def prepare_video(path: Path, ext: str, task=None, audio: Path | None = None, *,
                  output: Path | None = None) -> tuple[Path, str]:
    """Return (playable_file, operation), retaining all original inputs during processing."""
    _check(task)
    output = output or path.with_name(path.name + ".play.mp4")
    if output.exists() or output.is_symlink():
        raise FileExistsError("已存在同名播放文件")
    if _DEVICE is not None:
        if audio:
            _stage(task, "正在合并文章音视频")
            _DEVICE.merge(str(path), str(audio), str(output))
        elif ext == ".ts":
            _stage(task, "正在封装文章视频")
            _DEVICE.remux(str(path), str(output))
        else:
            output = path
        _check(task)
        if not _DEVICE.check_video(str(output)):
            raise VideoError("未找到可播放的视频轨")
        return output, "system-mux" if output != path else "direct"

    compatible, sound = _probe(path, task)
    # Require a decodable sample whenever the container advertises an audio
    # track. Do not reject genuinely silent video.
    copy_sound = _aac(audio or path, task) if audio or sound else True
    if compatible and not audio and ext == ".mp4" and copy_sound:
        return path, "direct"

    args = _input(path)
    if audio:
        args += _input(audio)
    args += ["-map", "0:V:0", "-map", "1:a:0" if audio else "0:a:0?"]
    if compatible:
        args += ["-c:v", "copy"]
    else:
        args += ["-c:v", "libx264", "-threads", "2", "-preset", "veryfast",
                 "-crf", "18", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-pix_fmt", "yuv420p"]
    args += ["-c:a", "copy"] if copy_sound else ["-c:a", "aac", "-b:a", "160k"]
    _stage(task, "正在封装文章视频" if compatible else "正在生成兼容播放版")
    _convert(args, output, task)
    playable, out_audio = _probe(output, task)
    if not playable or ((sound or audio) and "Audio: aac" not in out_audio):
        raise VideoError("封装后的音视频轨不完整")
    return output, "mux" if compatible else "avc"


def prepare_playback_copy(source: Path, target: Path, task=None) -> Path:
    """Create an exclusive MP4 for the viewer without writing into an old archive.

    The caller owns the cache lifetime. A successful return always denotes a
    complete, independently deletable file. Cancellation leaves no output.
    """
    _check(task)
    source = Path(source).resolve(strict=True)
    target = Path(target)
    if not source.is_file() or target.suffix.lower() != ".mp4":
        raise VideoError("请选择本地视频和新的 MP4 输出文件")
    if target.exists() or target.is_symlink():
        raise FileExistsError("播放副本已存在，未覆盖")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".wx-play-", dir=target.parent) as scratch:
        staged = Path(scratch) / "video.mp4"
        media, _ = prepare_video(source, source.suffix.lower(), task, output=staged)
        if media == source:
            with source.open("rb") as original, staged.open("xb") as copy:
                while block := original.read(1024 * 1024):
                    _check(task)
                    copy.write(block)
        _check(task)
        # Publish without ever replacing a concurrently created target.
        if os.name == "nt":
            staged.rename(target)
        else:
            os.link(staged, target)
    return target
