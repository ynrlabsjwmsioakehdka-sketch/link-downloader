"""Offline tests. Run with python -m unittest tests.test_wechat_archive."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

from app.material_studio.bridge import build_video
from ms_vendor.platform_adapters.wechat import WechatAdapter

URL = "https://mp.weixin.qq.com/s/demo?scene=3&ticket=secret"
COMPLEX = r"""
<meta property="og:title" content="专题 &amp; 访谈">
<meta property="og:image" content="//mmbiz.qpic.cn/mmbiz_png/cover/640?wx_fmt=png">
<div id="js_content" onload="alert(1)">
<h2>专题</h2><p>正文 <strong>重点</strong></p>
<img class="js_img_placeholder" data-src="//mmbiz.qpic.cn/mmbiz_png/cover/640?wx_fmt=png">
<section hidden><img data-original="https://cdn.test/high.png" src="https://cdn.test/low.png"></section>
<div class="js_video_channel_container">
<iframe data-mpvid="wxv_100" data-cover="//cdn.test/poster.png"
 data-src="https://mp.weixin.qq.com/mp/readtemplate?action=mpvideo&amp;vid=wxv_100"></iframe>
</div>
<mpvideo data-mpvid="wxv_200"></mpvideo>
<iframe src="https://v.qq.com/txp/iframe/player.html?vid=v0000000001"></iframe>
<video poster="//cdn.test/poster.png"><source src="/assets/movie.mp4"></video>
<audio src="//cdn.test/intro.mp3"></audio>
<div class="js_audio_area"><mpvoice voice_encode_fileid="a+b="></mpvoice></div>
<pre><code>print("hello")</code></pre>
<a href="javascript:alert(1)">不执行</a><script>alert(2)</script>
<section style="background-image:url(//cdn.test/a.png)"></section>
</div>
<script>const data = {mp_video_trans_info:[
 {height: 720, url: JsDecode("https://mpvideo.qpic.cn/aaa.f10002.mp4?k=1\x26n=3")},
 {height: 1080, url: JsDecode("https://mpvideo.qpic.cn/aaa.f10004.mp4?k=1\u0026n=3")},
 {url: JsDecode("https:\/\/mpvideo.qpic.cn\/bbb.f10004.mp4?k=2&amp;n=3")}
]};</script>"""


def parse(doc, adapter=None):
    return (adapter or WechatAdapter())._parse_html(doc, source_url=URL, final_url=URL)


class Task:
    def __init__(self):
        self.files = []
        self.warnings = []
        self.requests = []
        self.progress = []

    def add_file(self, path):
        self.files.append(path)

    def add_warning(self, msg):
        self.warnings.append(msg)

    def update(self, **fields):
        self.progress.append(fields.get("percent", 0))

    def transfer(self, url, path, headers):
        self.requests.append((url, headers))
        if "high.png" in url:
            path.write_bytes(b"<html>denied</html>")
        elif ".mp4" in url:
            path.write_bytes(b"\0\0\0\x18ftypmp42binary")
        elif ".mp3" in url or "/voice/" in url:
            path.write_bytes(b"ID3binary")
        else:
            path.write_bytes(b"\x89PNG\r\n\x1a\nbinary")
        return path


class ArticleTests(unittest.TestCase):
    def setUp(self):
        self.adapter = WechatAdapter()
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.task = Task()

    def save(self, parsed):
        return self.adapter.download(parsed, self.root, {}, self.task)

    @patch("ms_vendor.platform_adapters.wechat_media._tencent",
           return_value=(["https://v.test/public.mp4"], "", {}))
    @patch("ms_vendor.platform_adapters.wechat_archive.prepare_video",
           side_effect=lambda path, *_: (path, "direct"))
    def test_complete_portable_article(self, _probe, tencent):
        parsed = parse(COMPLEX)
        tencent.assert_called_once_with("https://v.qq.com/x/page/v0000000001.html", None)
        self.assertFalse(parsed["warnings"])
        self.assertEqual(parsed["asset_count"], 10)
        self.assertEqual(parsed["assets"][0]["roles"], ["cover", "body"])
        self.assertIn("/0?wx_fmt=png", parsed["assets"][0]["url"])
        videos = [x for x in parsed["assets"] if x["type"] == "video"]
        self.assertEqual(videos[0]["url"], "https://mpvideo.qpic.cn/aaa.f10004.mp4?k=1&n=3")
        self.assertEqual(videos[0]["alternatives"], ["https://mpvideo.qpic.cn/aaa.f10002.mp4?k=1&n=3"])
        self.assertEqual(videos[1]["url"], "https://mpvideo.qpic.cn/bbb.f10004.mp4?k=2&n=3")
        self.assertEqual(videos[2]["http_headers"]["Referer"], "https://v.qq.com/x/page/v0000000001.html")
        self.assertEqual(videos[3]["url"], "https://mp.weixin.qq.com/assets/movie.mp4")
        self.assertIn("mediaid=a%2Bb%3D", next(a["url"] for a in parsed["assets"] if "/voice/" in a["url"]))
        out = self.save(json.loads(json.dumps(parsed)))
        self.assertEqual(len(self.task.requests), 11)
        self.assertTrue(all(h.get("Referer") and h.get("User-Agent") for _, h in self.task.requests))
        self.assertEqual(self.task.progress[-1], 100)
        self.assertEqual(len(self.task.files), 13)
        out = out.rename(self.root / "可搬移 中文路径")
        manifest = json.loads((out / "manifest.json").read_text("utf8"))
        self.assertTrue(manifest["complete"])
        self.assertEqual([v["status"] for v in manifest["assets"]].count("fallback"), 1)
        md = (out / "article.md").read_text("utf8")
        self.assertIn("## 专题", md)
        self.assertIn("**重点**", md)
        self.assertIn('print("hello")', md)
        page = (out / "index.html").read_text("utf8")
        soup = BeautifulSoup(page, "html.parser")
        self.assertFalse(soup.select("script, iframe, [onload], [srcset], [style]"))
        self.assertEqual(len(soup.select("video[controls]")), 4)
        self.assertEqual(len(soup.select("audio[controls]")), 2)
        for attr in ("src", "poster"):
            for node in soup.select(f"[{attr}]"):
                self.assertTrue(node[attr].startswith("article-assets/"))
                self.assertTrue((out / node[attr]).is_file())
        for asset in manifest["assets"]:
            self.assertIn(asset["path"], md)
            self.assertIn(asset["path"], page)
        for forbidden in ["__WX_", "ticket=secret", "javascript:", "https://cdn.test"]:
            self.assertNotIn(forbidden, page + md + str(manifest))

    def test_mpvideo_api_uses_resolution_and_deduplication(self):
        self.adapter.session.get = Mock()
        self.adapter.session.get.return_value.json.return_value = {"url_info": [
            {"url": "https://media.test/low.mp4", "height": 240},
            {"url": "https://media.test/high.mp4", "height": "1080"},
        ]}
        parsed = parse("""<div id="js_content">
            <iframe data-src="/mp/readtemplate?action=mpvideo&amp;vid=wxv_99"></iframe>
            <mpvideo vid="wxv_99"></mpvideo></div>""", self.adapter)
        self.adapter.session.get.assert_called_once()
        self.assertIn("action=get_mp_video_play_url&vid=wxv_99", self.adapter.session.get.call_args[0][0])
        self.assertEqual(parsed["asset_count"], 1)
        self.assertEqual(parsed["assets"][0]["url"], "https://media.test/high.mp4")
        self.assertEqual(parsed["_article"]["markdown"].count("__WX_VIDEO_001__"), 2)

    @patch("ms_vendor.platform_adapters.wechat_media._tencent",
           return_value=(["https://v.test/clip.mp4"], "", {}))
    def test_encoded_poster_and_linked_tencent_video(self, tencent):
        doc = """<div id="js_content">
          <video src="/clip.mp4" data-cover="http%3A%2F%2Fmmbiz.qpic.cn%2Fsz_mmbiz_jpg%2Fid%2F640"></video>
          <a href="https://v.qq.com/x/page/v0000000001.html">访谈影片</a></div>"""
        parsed = parse(doc)
        self.assertEqual(parsed["assets"][0]["url"], "https://mmbiz.qpic.cn/sz_mmbiz_jpg/id/0")
        self.assertIn("访谈影片", parsed["_article"]["markdown"])
        self.assertEqual(len([v for v in parsed["assets"] if v["type"] == "video"]), 2)
        tencent.assert_called_once()

    @patch("ms_vendor.platform_adapters.wechat_archive.prepare_video",
           side_effect=lambda path, *_: (path, "direct"))
    def test_media_only_and_text_only(self, _probe):
        for doc, count in [
            ('<div id="js_content"><video src="https://cdn.test/v.mp4"></video></div>', 1),
            ('<script>var video_url="https://mpvideo.qpic.cn/a.f10004.mp4"</script>', 1),
            ('<div id="js_video_page"><video src="/clip.mp4"></video></div>', 1),
            ('<div id="js_content"><qqmusic audiourl="/song.mp3"></qqmusic></div>', 1),
            ('<div id="js_content">纯文字</div>', 0),
        ]:
            with self.subTest(doc=doc):
                parsed = parse(doc)
                video = build_video(parsed, "wechat", URL)
                self.assertTrue(video.info["material_article"])
                self.assertEqual(len(parsed["assets"]), count)
                self.assertTrue((self.save(parsed) / "index.html").is_file())

    def test_denied_and_missing_are_reported(self):
        self.adapter.session.get = Mock(side_effect=TimeoutError)
        parsed = parse("""<div id="js_content"><p>正文</p>
             <img data-src="//cdn.test/high.png"><iframe data-mpvid="wxv_404"></iframe>
             <audio src="//cdn.test/ok.mp3"></audio></div>""", self.adapter)
        out = self.save(parsed)
        manifest = json.loads((out / "manifest.json").read_text("utf8"))
        self.assertFalse(manifest["complete"])
        self.assertEqual(len(manifest["missing"]), 2)
        self.assertEqual(len(self.task.warnings), 2)
        self.assertEqual(len(list((out / "article-assets").iterdir())), 1)
        md = (out / "article.md").read_text("utf8")
        self.assertNotIn("__WX_", md)
        self.assertNotIn("high.png", md)
        self.assertIn("audio-001.mp3", md)

    def test_cancel_never_publishes_partial_bundle(self):
        parsed = parse('<div id="js_content"><img src="//cdn.test/a.png"/></div>')
        self.task.transfer = Mock(side_effect=InterruptedError("cancel"))
        self.task.check_cancelled = Mock(side_effect=[None, InterruptedError("cancel")])
        with self.assertRaises(InterruptedError):
            self.save(parsed)
        self.assertFalse(list(self.root.iterdir()))

    def test_same_title_parallel_archives(self):
        parsed = parse('<div id="js_content">同名文章</div>')
        with ThreadPoolExecutor(max_workers=3) as pool:
            folders = list(pool.map(lambda _: self.save(parsed), range(5)))
        self.assertEqual(len(set(folders)), 5)
        self.assertTrue(all((p / "article.md").is_file() for p in folders))

    def test_rendered_stream_supersedes_stale_signature(self):
        doc = """<div id="js_content"><iframe data-mpvid="wxv_42"></iframe></div>
        <script>var video_url='https://mpvideo.qpic.cn/abc.f10004.mp4?s=stale';</script>"""
        stream = "https://mpvideo.qpic.cn/abc.f10004.mp4?s=fresh"
        page = SimpleNamespace(html=doc, final_url=URL, media_urls=(stream,))
        with patch("ms_vendor.platform_adapters.wechat.render_page_html", return_value=page):
            result = self.adapter.parse(URL, {"source_mode": "browser"})
        self.assertEqual(result["asset_count"], 1)
        self.assertEqual(result["assets"][0]["url"], stream)

    def test_browser_verification_is_explicit(self):
        with self.assertRaisesRegex(ValueError, "验证"):
            parse("环境异常，完成验证后即可继续访问。")
        rendered = SimpleNamespace(html='<div id="js_content">验证后的正文</div>', final_url=URL)
        with patch("ms_vendor.platform_adapters.wechat.render_page_html", return_value=rendered) as render:
            result = self.adapter.parse(URL, {"source_mode": "browser", "proxy": "http://localhost:8899"})
        self.assertIn("验证后的正文", result["_article"]["markdown"])
        render.assert_called_once_with(URL, proxy="http://localhost:8899")

    @patch("ms_vendor.platform_adapters.wechat_archive.prepare_video",
           side_effect=lambda path, *_: (path, "direct"))
    def test_nested_rendered_players_keep_ids_posters_and_article_order(self, _probe):
        doc = """
        <div id="js_content">
            <p>开场</p><div data-mpvid="wxv_B" data-cover="//img.test/b.png">
                <video src="blob:local"></video>
            </div>
            <p>中场</p><mpvideo data-mpvid="wxv_A">
                <video src="https://mpvideo.qpic.cn/a.f99999.mp4"></video>
            </mpvideo>
            <div class="js_audio_area" data-voiceid="music"></div><p>结束</p>
        </div>
        <script>var list=[
            {video_id:"wxv_A",mp_video_trans_info:[{url:"https://mpvideo.qpic.cn/a.f10002.mp4"}]},
            {video_id:"wxv_B",cover_url:"https://img.test/b.png",
             mp_video_trans_info:[{url:"https://mpvideo.qpic.cn/b.f10002.mp4"}]}]
        </script>"""
        parsed = parse(doc)
        self.assertFalse(parsed["warnings"])
        videos = [a for a in parsed["assets"] if a["type"] == "video"]
        self.assertEqual([v["url"].split("/")[-1] for v in videos], ["b.f10002.mp4", "a.f10002.mp4"])
        self.assertEqual(videos[1]["alternatives"], ["https://mpvideo.qpic.cn/a.f99999.mp4"])
        out = self.save(parsed)
        page = BeautifulSoup((out / "index.html").read_text("utf8"), "html.parser")
        self.assertEqual([t.name for t in page.main.select("p,video,audio,img")],
                         ["p", "video", "p", "video", "audio", "p"])
        self.assertEqual(page.video["poster"], "article-assets/img-001.png")
        self.assertEqual(page.video["preload"], "none")

    def test_different_host_and_query_are_distinct_videos(self):
        doc = """
        <div id="js_content">访谈视频</div>
        <script>var data=[
            {video_url:"https://cdn.test/movie.mp4?id=1"},
            {video_url:"https://cdn.test/movie.mp4?id=2"},
            {video_url:"https://other.test/movie.mp4?id=1"}]
        </script>"""
        self.assertEqual(len(parse(doc)["assets"]), 3)

    def test_blob_player_reserves_labelled_source_for_its_own_slot(self):
        doc = """
        <div id="js_content"><video src="blob:unlabelled"></video>
            <p>第二节</p><mpvideo data-mpvid="wxv_named"></mpvideo></div>
        <script>var x={video_id:"wxv_named",
            mp_video_trans_info:[{url:"https://mpvideo.qpic.cn/named.mp4"}]};
            var video_url="https://mpvideo.qpic.cn/anonymous.mp4"</script>"""
        result = parse(doc)
        self.assertEqual([a["url"].split("/")[-1] for a in result["assets"]],
                         ["anonymous.mp4", "named.mp4"])
        self.assertFalse(result["warnings"])
        self.assertIn("第二节", result["_article"]["markdown"])

    def test_unsupported_player_does_not_erase_related_picture_or_caption(self):
        parsed = parse("""<div id="js_content">
            <div class="js_video_channel_container">原文介绍<img src="https://img.test/p.png"></div>
            </div>""")
        self.assertEqual(len(parsed["warnings"]), 1)
        self.assertIn("原文介绍", parsed["_article"]["markdown"])
        self.assertEqual(parsed["assets"][0]["url"], "https://img.test/p.png")


if __name__ == "__main__":
    unittest.main()
