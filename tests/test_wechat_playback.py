"""Regression tests for article playback. Set WX_TEST_HLS=1 to exercise the actual codecs."""
from contextlib import ExitStack
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch

from app.config import Settings
from app.material_studio.bridge import build_video
from app.material_studio.download import Transfer, download_bundle
from ms_vendor.platform_adapters.wechat import WechatAdapter
from ms_vendor.platform_adapters.wechat_media import _tencent_sources
from ms_vendor.platform_adapters.wechat_video import VideoError, prepare_playback_copy, prepare_video
from tools.repair_wechat_archive import repair


def _parse(body):
    url = "https://mp.weixin.qq.com/s/playback"
    doc = '<div id="js_content">' + body + '</div>'
    parsed = WechatAdapter()._parse_html(doc, source_url=url, final_url=url)
    return build_video(parsed, "wechat", url)


class PlaybackTests(unittest.TestCase):
    def test_select_quality_by_metadata_and_bind_by_id(self):
        result = _parse("""
            <mpvideo data-mpvid="wxv_second"></mpvideo>
            <mpvideo data-mpvid="wxv_first"></mpvideo>
            <script>var items=[
            {video_id:'wxv_first',mp_video_trans_info:[
             {width:'480'*1,height:'424'*1,url:'https://mpvideo.qpic.cn/a.f10104.mp4'},
             {width:'938'*1,height:'832'*1,url:'https://mpvideo.qpic.cn/a.f10002.mp4'}]},
            {video_id:'wxv_second',mp_video_trans_info:[
             {height:'720',url:'https://mpvideo.qpic.cn/b.f10004.mp4',width:'1280'}]}
            ]</script>""")
        assets = result.info["material_parsed"]["assets"]
        self.assertEqual([x["url"].split('/')[-1] for x in assets], ["b.f10004.mp4", "a.f10002.mp4"])
        self.assertEqual(assets[1]["alternatives"], ["https://mpvideo.qpic.cn/a.f10104.mp4"])

    def test_rendered_player_does_not_override_higher_quality(self):
        result = _parse("""
            <video src="https://mpvideo.qpic.cn/a.f10104.mp4" data-audio-url="https://example.org/music.m4a">
            <source type="audio/mp4" src="https://example.org/music.mp4"></video>
            <script>var v=[{height:424,url:"https://mpvideo.qpic.cn/a.f10104.mp4"},
                           {height:832,url:"https://mpvideo.qpic.cn/a.f10002.mp4"}]</script>""")
        asset, = result.info["material_parsed"]["assets"]
        self.assertTrue(asset["url"].endswith("a.f10002.mp4"))
        self.assertEqual(asset["alternatives"], ["https://mpvideo.qpic.cn/a.f10104.mp4"])

    def test_android_muxer_contract(self):
        device = Mock()
        device.check_video.return_value = True
        with patch("ms_vendor.platform_adapters.wechat_video._DEVICE", device):
            video = Path("a.ts")
            playable, _ = prepare_video(video, ".ts")
            device.remux.assert_called_once_with(str(video), str(playable))
            out, _ = prepare_video(Path("b.mp4"), ".mp4", audio=Path("voice.m4a"))
            device.merge.assert_called_once_with("b.mp4", "voice.m4a", str(out))
            device.check_video.return_value = False
            with self.assertRaises(VideoError):
                prepare_video(Path("only-audio.mp4"), ".mp4")


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@unittest.skipUnless(os.getenv("WX_TEST_HLS") == "1", "needs local FFmpeg (WX_TEST_HLS=1)")
class MediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from imageio_ffmpeg import get_ffmpeg_exe
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        root = cls.root = Path(stack.enter_context(TemporaryDirectory()))
        cls.ffmpeg = get_ffmpeg_exe()
        cls.run_ff("-f", "lavfi", "-i", "testsrc2=size=256x144:r=24:d=2",
                   "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                   "-c:v", "libx264", "-threads", "2", "-g", "24", "-c:a", "aac", "av.mp4")
        cls.run_ff("-i", "av.mp4", "-c:a", "copy", "-vn", "a.mp4")
        cls.run_ff("-i", "av.mp4", "-c:v", "copy", "-an", "v.mp4")
        cls.run_ff("-i", "av.mp4", "-c:v", "libx265", "-x265-params", "pools=1:frame-threads=1",
                   "-tag:v", "hvc1", "-c:a", "copy", "hevc.mp4")
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), partial(_Quiet, directory=root)))
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        cls.base = f"http://127.0.0.1:{server.server_port}/"
        stack.enter_context(patch.dict(os.environ, {"NO_PROXY": "127.0.0.1"}))

    @classmethod
    def run_ff(cls, *args):
        return subprocess.run([cls.ffmpeg, "-hide_banner", "-loglevel", "error", "-xerror", *args],
                              capture_output=True, check=True, timeout=30, cwd=cls.root).stdout

    def save(self, markup):
        video = _parse(markup)
        with Transfer(Settings(connections=3), self.root / 'parts', lambda: False, Mock(), Mock()) as ctx:
            out = download_bundle(video.info, video.options[0], self.root / "out", ctx)
        info = json.loads((out / "manifest.json").read_text("utf8"))
        return out, info

    def verify(self, file):
        from ms_vendor.platform_adapters.wechat_video import _probe
        avc, audio = _probe(file, None)
        self.assertTrue(avc)
        self.assertIn("Audio: aac", audio)
        self.run_ff("-i", str(file), "-map", "0:V:0", "-map", "0:a:0", "-f", "null", "-")
        frames = self.run_ff("-i", str(file), "-vf", "fps=3,scale=32:-2", "-an", "-f", "framemd5", "-")
        self.assertGreater(len({x.split(b",")[-1] for x in frames.splitlines() if x.startswith(b"0,")}), 2)

    def test_reject_audio_only_and_fallback_without_reencoding(self):
        _, info = self.save(f'<video src="{self.base}a.mp4"></video>')
        self.assertFalse(info["complete"])
        self.assertIn("缺少视频轨", str(info["missing"]))
        out, info = self.save(f'<video src="{self.base}a.mp4"><source src="{self.base}av.mp4"></video>')
        record, = info["assets"]
        self.assertEqual(record["status"], "fallback")
        self.assertEqual(record["playback"], "direct")
        self.assertEqual((out / record["path"]).read_bytes(), (self.root / 'av.mp4').read_bytes())

    def test_audio_with_attached_artwork_and_failed_mirror_is_not_video(self):
        self.run_ff("-i", "av.mp4", "-map", "0:a:0", "-map", "0:v:0", "-c:a", "copy",
                    "-c:v", "mjpeg", "-frames:v", "1", "-disposition:v:0", "attached_pic", "art.mp4")
        _, info = self.save(f'<video src="{self.base}art.mp4">'
                            f'<source src="{self.base}missing.mp4?temporary=private"></video>')
        self.assertFalse(info["complete"])
        self.assertIn("缺少视频轨", str(info["missing"]))
        self.assertNotIn("temporary", str(info))
        self.assertNotIn("path", info["assets"][0])

    def test_hevc_copy_and_old_archive_repair(self):
        out, info = self.save(f'<video src="{self.base}hevc.mp4"></video>')
        self.assertTrue(info["complete"], info["missing"])
        record, = info["assets"]
        self.assertEqual(record["playback"], "avc")
        movie = out / record["path"]
        self.verify(movie)
        raw = (self.root / "hevc.mp4").read_bytes()
        self.assertEqual((out / record["original"]).read_bytes(), raw)
        movie.write_bytes(raw)
        fixed = repair(out)
        self.verify(fixed / record["path"])
        self.assertEqual(movie.read_bytes(), raw)
        with self.assertRaises(FileExistsError):
            repair(out)

    def test_viewer_cache_never_writes_to_original_folder(self):
        source = self.root / "hevc.mp4"
        original = source.read_bytes()
        with TemporaryDirectory() as tmp:
            cache = Path(tmp) / "兼容缓存"
            target = cache / "片段.mp4"
            self.assertEqual(prepare_playback_copy(source, target), target)
            self.verify(target)
            self.assertEqual(source.read_bytes(), original)
            self.assertFalse(source.with_name("hevc.mp4.play.mp4").exists())
            with self.assertRaises(FileExistsError):
                prepare_playback_copy(source, target)
            with self.assertRaises(FileExistsError):
                prepare_playback_copy(source, source)
            with self.assertRaisesRegex(VideoError, "缺少视频轨"):
                prepare_playback_copy(self.root / "a.mp4", cache / "broken.mp4")
            self.assertEqual(list(cache.iterdir()), [target])
            direct = prepare_playback_copy(self.root / "av.mp4", cache / "direct.mp4")
            self.assertEqual(direct.read_bytes(), (self.root / "av.mp4").read_bytes())

    def test_cancelled_viewer_conversion_does_not_publish(self):
        task = Mock()
        task.check_cancelled.side_effect = [None, None, InterruptedError("closing")]
        with TemporaryDirectory() as tmp:
            with self.assertRaises(InterruptedError):
                prepare_playback_copy(self.root / "hevc.mp4", Path(tmp) / "copy.mp4", task)
            self.assertFalse(list(Path(tmp).iterdir()))

    def test_tencent_split_audio_and_video(self):
        formats = [
            {"url": self.base + "v.mp4", "protocol": "http", "vcodec": "avc1", "acodec": "none", "height": 144},
            {"url": self.base + "a.mp4", "protocol": "http", "vcodec": "none", "acodec": "mp4a"},
        ]
        sources = _tencent_sources(formats, "https://v.qq.com/")
        with patch("ms_vendor.platform_adapters.wechat_media._tencent", return_value=(list(sources), "", sources)):
            out, info = self.save('<iframe src="https://v.qq.com/iframe/player.html?vid=v1234567890"></iframe>')
        self.assertTrue(info["complete"], info["missing"])
        record, = info["assets"]
        self.assertEqual(record["playback"], "mux")
        self.verify(out / record["path"])

    def test_dash_manifest(self):
        self.run_ff("-i", "av.mp4", "-map", "0:v", "-map", "0:a", "-c", "copy", "-f", "dash",
                    "-seg_duration", "1", "media.mpd")
        out, info = self.save(f'<video src="{self.base}media.mpd"></video>')
        self.assertTrue(info["complete"], info["missing"])
        self.verify(out / info["assets"][0]["path"])

    def test_split_hls(self):
        for prefix in ("a", "v"):
            self.run_ff("-i", prefix + ".mp4", "-c", "copy", "-f", "hls", "-hls_time", "1", prefix + ".m3u8")
        playlist = self.root / "master.m3u8"
        playlist.write_text('#EXTM3U\n#EXT-X-VERSION:3\n'
                            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="audio",DEFAULT=YES,URI="a.m3u8"\n'
                            '#EXT-X-STREAM-INF:BANDWIDTH=440000,RESOLUTION=256x144,CODECS="avc1.64001e,mp4a.40.2",AUDIO="a"\n'
                            'v.m3u8\n', encoding="utf8")
        out, info = self.save(f'<video src="{self.base}master.m3u8"></video>')
        self.assertTrue(info["complete"], info["missing"])
        self.verify(out / info["assets"][0]["path"])


if __name__ == "__main__":
    unittest.main()
