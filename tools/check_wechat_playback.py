"""Offline verification of a local article in Edge/Chrome and FFmpeg. No account or network."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import ffmpeg_dir
from ms_vendor.core.browser import find_edge_executable
from ms_vendor.platform_adapters.wechat_video import _probe


def check(root):
    from playwright.sync_api import sync_playwright
    root = Path(root).resolve(strict=True)
    data = json.loads((root / "manifest.json").read_text("utf8"))
    records = [item for item in data["assets"] if item["type"] == "video" and item.get("path")]
    ffmpeg = str(Path(ffmpeg_dir()) / "ffmpeg.exe") if ffmpeg_dir() else "ffmpeg"
    decoded = {}
    for item in records:
        path = (root / item["path"]).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("素材路径无效")
        compatible, audio = _probe(path, None)
        cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
               "-threads", "2", "-i", str(path), "-map", "0:V:0", "-map", "0:a?", "-f", "null", "-"]
        subprocess.run(cmd, timeout=300, check=True)
        frames = []
        for at in (0, 1, 9):
            cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-xerror",
                   "-ss", str(at), "-protocol_whitelist", "file", "-i", str(path), "-map", "0:V:0",
                   "-frames:v", "1", "-vf", "scale=160:-2", "-f", "rawvideo", "-"]
            frame = subprocess.run(cmd, timeout=30, check=True, capture_output=True).stdout
            if frame:
                frames.append(hashlib.sha256(frame).digest())
        decoded[item["path"]] = dict(h264_420=compatible, sound=bool(audio), aac="Audio: aac" in audio,
                                     distinct=len(set(frames)), size=path.stat().st_size)
    if not decoded:
        raise ValueError("归档没有可测试的视频")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=find_edge_executable(), headless=True)
        page = browser.new_page(offline=True)
        page.goto((root / "index.html").as_uri(), wait_until="domcontentloaded")
        videos = page.locator("main video")
        if set(videos.evaluate_all("nodes => nodes.map(v => v.getAttribute('src'))")) != set(decoded):
            raise ValueError("本地页面与清单不一致")
        ok = True
        for video in videos.all():
            src = video.get_attribute("src")
            info = video.evaluate("""async v => {
                const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
                v.muted = true
                v.preload = "auto"
                v.scrollIntoView({block: "center"})
                let error = ""
                let afterSeek = null
                try {
                    await Promise.race([v.play(), new Promise((_, reject) =>
                        setTimeout(() => reject(new Error('timeout')), 5000))])
                    await wait(600)
                    if (v.duration > 10) {
                        v.currentTime = 9
                        const presented = new Promise(resolve => {
                            const frame = (_, metadata) => {
                                if (metadata.mediaTime >= 8.7) resolve(metadata.mediaTime)
                                else v.requestVideoFrameCallback(frame)
                            }
                            v.requestVideoFrameCallback(frame)
                        })
                        afterSeek = await Promise.race([presented, wait(4000).then(() => false)])
                    } else {
                        await wait(600)
                    }
                } catch (e) {
                    error = e.name
                }
                v.pause()
                return {width:v.videoWidth,height:v.videoHeight, time:v.currentTime,afterSeek,
                    decoded:v.webkitDecodedFrameCount, error:error || v.error?.code || ""}
            }""")
            print(Path(src).name, decoded[src], info, flush=True)
            ok &= bool(info["width"] and info["height"] and info["decoded"] and not info["error"]
                       and info["afterSeek"] is not False)
        browser.close()
        return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("article", type=Path)
    sys.exit(0 if check(parser.parse_args().article.resolve()) else 1)
