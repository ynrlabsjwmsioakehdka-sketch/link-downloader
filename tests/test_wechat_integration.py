"""Local HLS and optional live media checks. All outputs go to a temporary directory."""
from __future__ import annotations

from contextlib import ExitStack
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from app.config import Settings
from app.material_studio.bridge import build_video
from app.material_studio.download import Transfer, download_bundle
from ms_vendor.platform_adapters.wechat import WechatAdapter


def _video(doc):
    url = "https://mp.weixin.qq.com/s/demo"
    parsed = WechatAdapter()._parse_html(doc, source_url=url, final_url=url)
    return build_video(parsed, "wechat", url)


def _save(video, root):
    with Transfer(Settings(connections=4), root / "tmp", lambda: False,
                  lambda *_: None, lambda *_: None) as ctx:
        folder = download_bundle(video.info, video.options[0], root, ctx)
    return folder, json.loads((folder / "manifest.json").read_text(encoding="utf8"))


class _Phone:
    @staticmethod
    def on_progress(*_):
        pass

    @staticmethod
    def on_bundle_progress(done, total, speed, stage, permille):
        assert isinstance(permille, int) and 0 <= permille <= 1000

    @staticmethod
    def is_cancelled():
        return False


class _SilentServer(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class IntegrationTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv("WX_TEST_HLS") == "1", "local FFmpeg test (WX_TEST_HLS=1)")
    def test_local_hls_and_android_zip(self):
        from imageio_ffmpeg import get_ffmpeg_exe
        from app import core
        bridge_dir = Path(__file__).resolve().parents[1] / "android/app/src/main/python"
        with patch.object(sys, "path", [str(bridge_dir)] + sys.path):
            import android_bridge as android
        with TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run([
                get_ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi", "-i",
                "color=c=blue:size=256x144:r=15:d=3", "-c:v", "libx264", "-g", "15",
                "-f", "hls", "-hls_time", "1", "-hls_list_size", "0",
                "-hls_segment_filename", str(root / "movie%d.ts"), str(root / "movie.m3u8"),
            ], check=True, timeout=30)
            with ExitStack() as stack:
                server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), partial(_SilentServer, directory=temp)))
                Thread(target=server.serve_forever, daemon=True).start()
                stack.callback(server.shutdown)
                url = f"http://127.0.0.1:{server.server_port}/movie.m3u8"
                video = _video(f'<div id="js_content"><p>HLS</p><video src="{url}"></video></div>')
                folder, manifest = _save(video, root)
                self.assertTrue(manifest["complete"], manifest["missing"])
                path = manifest["assets"][0]["path"]
                subprocess.run([get_ffmpeg_exe(), "-loglevel", "error", "-i", str(folder / path),
                                "-f", "null", "-"], check=True, timeout=20)
                with patch.object(android, "_core", core), patch.dict(android._infos, clear=True):
                    result = android._video_result(video.info, video.url, android._settings(),
                                                   core._Logger(), True, video)
                    self.assertEqual(result["options"][0]["kind"], "gallery")
                    payload = json.loads(android.download(result["key"], 0, str(root / "phone"), _Phone()))
                self.assertNotIn("error", payload)
                with ZipFile(payload["files"][0]) as archive:
                    self.assertIsNone(archive.testzip())
                    self.assertEqual(set(archive.namelist()), {path, "article.md", "index.html", "manifest.json"})

    @unittest.skipUnless(os.getenv("WX_TEST_HLS") == "1", "local FFmpeg test (WX_TEST_HLS=1)")
    def test_channels_native_queue_real_mp4(self):
        """Simulate only the feed metadata. Parse, transfer and decode a local video."""
        from imageio_ffmpeg import get_ffmpeg_exe
        from tools.verify_media import check
        from ms_vendor.platform_adapters.channels import ORIGIN
        seen = []

        class Player(_SilentServer):
            def do_GET(self):
                seen.append((self.headers.get("Referer"), self.headers.get("Origin")))
                super().do_GET()

        with TemporaryDirectory() as temp, ExitStack() as stack:
            root = Path(temp)
            src = root / "video.mp4"
            subprocess.run([get_ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=320x180:r=24:d=2", "-c:v", "libx264", str(src)],
                           check=True, timeout=30)
            server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), partial(Player, directory=temp)))
            Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            link = f"http://127.0.0.1:{server.server_port}/video.mp4"
            feed = {"data": {"feedInfo": {"description": "本地视频号测试", "h264VideoInfo": {"videoUrl": link}}}}
            with patch("ms_vendor.platform_adapters.channels.metadata_session") as factory, \
                    patch("app.core.folder_cookies", return_value=[]), \
                    patch.dict(os.environ, {"NO_PROXY": "127.0.0.1"}):
                post = factory.return_value.__enter__.return_value.post
                post.return_value.__enter__.return_value.json.return_value = feed
                result = check("https://weixin.qq.com/sph/LocalFixture", root / "out")
                self.assertEqual(post.call_args.kwargs["json"]["shortUri"], "LocalFixture")
            self.assertEqual(result.get("plugin"), "channels", result)
            self.assertEqual(result.get("status"), "done", result)
            self.assertTrue(seen)
            self.assertEqual(set(seen), {(ORIGIN + "/", ORIGIN)})
            path, = (root / "out").rglob("*.mp4")
            self.assertEqual(path.read_bytes(), src.read_bytes())
            subprocess.run([get_ffmpeg_exe(), "-loglevel", "error", "-xerror", "-i", str(path),
                            "-f", "null", "-"], check=True, timeout=30)

    @unittest.skipUnless(os.getenv("WX_TEST_PUBLIC") == "1", "public media test (WX_TEST_PUBLIC=1)")
    def test_public_tencent_voice_and_image(self):
        # Public player examples, not a live WeChat article. See docs/公众号实测.md.
        video = _video("""
            <div id="js_content"><h2>公开播放器样例</h2>
            <iframe src="https://v.qq.com/iframe/player.html?vid=v326875u4ek"></iframe>
            <mpvoice voice_encode_fileid="MzA4NTQ1MzEyNV8yNjYzNDgzNjEw"></mpvoice>
            <img data-src="https://mmbiz.qpic.cn/mmbiz_jpg/eT5ZCQJOKRbVsoxic240ep0U4tO0nZXNSskEhVuibFVQmTjByCrwGOgqWKuMuTzNmOZqjIujteZYK4uBUELeW3DA/0?wx_fmt=jpeg">
            </div>""")
        with TemporaryDirectory() as temp:
            folder, manifest = _save(video, Path(temp))
            self.assertTrue(manifest["complete"], manifest["missing"])
            self.assertTrue({"video", "audio", "image"} <= {a["type"] for a in manifest["assets"]})
            for item in manifest["assets"]:
                self.assertGreater((folder / item["path"]).stat().st_size, 1024)
                print(item["path"], item["bytes"])


if __name__ == "__main__":
    unittest.main()
