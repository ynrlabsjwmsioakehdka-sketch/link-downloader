"""插件、原生解析、网页回退、恢复与双端导出的契约。"""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from app import core, fastdl, task_store
from app.config import Settings
from app.material_studio import router
from app.material_studio.bridge import PLATFORM_NAMES, build_video
from app.material_studio.download import Transfer, _refresh_links
from ms_vendor.platform_adapters.wechat import WechatAdapter


PAGE = 'https://mp.weixin.qq.com/s/sample'
DIRECT = 'https://example.org/asset.mp4'
BODY = '<h1 id="activity-name">纯文字</h1><div id="js_content"><p>这一段有中文与 &amp; 符号。</p></div>'


def text_article():
    parsed = WechatAdapter()._parse_html(BODY, source_url=PAGE, final_url=PAGE)
    return build_video(parsed, 'wechat', PAGE)


def android():
    path = Path(__file__).resolve().parents[1] / 'android/app/src/main/python/android_bridge.py'
    spec = importlib.util.spec_from_file_location('phone', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._core = core
    return module


class Routing(TestCase):
    def setUp(self):
        self.settings = Settings()
        self.logs = Mock()
        self.parser = core.Parser(lambda: self.settings, self.logs)
        self.addCleanup(self.parser.pool.shutdown)
        self.good, self.bad = Mock(), Mock()

    def test_fallthrough_all_six_then_sniff(self):
        native = Mock()
        native.__enter__ = Mock(return_value=native)
        native.__exit__ = Mock(return_value=False)
        native.extract_info.side_effect = ValueError('Unsupported URL')
        adapter = Mock()
        adapter.parse.side_effect = ValueError('无可用素材')
        with patch('app.core.new_ydl', return_value=native), patch('app.bilibili.is_logged_in', return_value=False):
            for name in PLATFORM_NAMES:
                with self.subTest(platform=name), patch.object(router, 'detect_platform', return_value=(name, adapter)):
                    self.parser._run(PAGE, self.good, self.bad, None)
                    self.assertTrue(self.bad.call_args.args[1].startswith('暂不支持'))
        self.assertEqual(native.extract_info.call_count, 6)
        self.assertEqual(adapter.parse.call_count, 6)
        self.good.assert_not_called()
        self.assertFalse(router.should_sniff('登录已过期', 'login', True))

    def test_signed_in_bili_keeps_native(self):
        adapter = Mock()
        with patch('app.bilibili.is_logged_in', return_value=True), \
                patch.object(router, 'detect_platform', return_value=('bilibili', adapter)):
            self.assertIsNone(router.attempt(PAGE, self.settings).video)
        adapter.parse.assert_not_called()

    def test_wechat_user_verification_retains_prompt(self):
        with patch.object(router, 'attempt', return_value=router.Attempt('wechat', error='需要验证')), \
                patch('app.core.new_ydl') as native:
            self.parser._run(PAGE, self.good, self.bad, None)
        self.assertIn('验证', self.bad.call_args.args[1])
        native.assert_not_called()

    def test_sniffed_does_not_recurse(self):
        with patch.object(router, 'attempt') as attempt, patch('app.core.new_ydl', side_effect=ValueError('Unsupported URL')):
            self.parser._run(DIRECT, self.good, self.bad, None, extra={'page': PAGE})
        attempt.assert_not_called()

    def test_native_single_stream_and_headers(self):
        parsed = {'title': '现场', 'assets': [{'type': 'video', 'url': DIRECT, 'http_headers': {'Origin': 'https://example.org'}}],
                  '_request_headers': {'Referer': PAGE, 'Cookie': 'private', 'Authorization': 'private'}}
        video = build_video(parsed, 'doubao', PAGE)
        self.assertNotIn('material_platform', video.info)
        self.assertTrue(video.options[0].streams)
        headers = video.info['formats'][0]['http_headers']
        self.assertEqual((headers['Referer'], headers['Origin']), (PAGE, 'https://example.org'))
        self.assertNotIn('private', json.dumps(video.info))

    def test_text_snapshot_and_restore(self):
        video = text_article()
        self.assertTrue(core.is_gallery(video.info))
        video.info['material_parsed']['_request_headers'] = {'Cookie': 'private'}
        with tempfile.TemporaryDirectory() as root, patch.object(task_store, 'PATH', str(Path(root) / 'tasks.json')):
            original = core.DownloadTask(video, video.options[0], root)
            original.material_id = 'a' * 32
            task_store.save([original])
            saved = Path(task_store.PATH).read_text('utf-8')
            self.assertNotIn('private', saved)
            self.assertNotIn('markdown', saved)
            task = task_store.load()[0]
            self.assertEqual(task.material_id, original.material_id)
            manager = core.DownloadManager(lambda: self.settings, Mock(), self.logs)
            with patch('app.material_studio.download.parse_material', return_value=(video, None)):
                manager._download(task)
            self.assertEqual(task.status, core.DONE, task.error)
            self.assertTrue((Path(task.filepath) / 'index.html').exists())
            self.assertGreater(task.total, 0)
            self.assertFalse((Path(root) / '.wanxiang').exists())

    def test_refresh_only_stable_same_item(self):
        def bundle(suffix):
            return build_video({'work_id': 7, 'assets': [{'type': 'image', 'url': DIRECT + suffix}]}, 'douyin', PAGE)
        refresh = _refresh_links(bundle('?old').info, self.settings)
        with patch('app.material_studio.download.parse_material', return_value=(bundle('?new'), None)) as parse:
            self.assertEqual(refresh(DIRECT + '?old')[0], DIRECT + '?new')
            self.assertIsNone(refresh(DIRECT + '?different'))
            parse.assert_called_once()

    def test_phone_parses_and_archives_text(self):
        phone = android()
        cb = Mock()
        cb.is_cancelled.return_value = False
        with patch.object(WechatAdapter, 'parse', return_value=text_article().info['material_parsed']), \
                tempfile.TemporaryDirectory() as root:
            parsed = json.loads(phone.parse(PAGE))
            self.assertTrue(parsed['article'])
            self.assertEqual(parsed['platform'], '微信公众号')
            data = json.loads(phone.download(parsed['key'], 0, root, cb))
            self.assertFalse(data['gallery'], data)
            with ZipFile(data['files'][0]) as z:
                self.assertIsNone(z.testzip())
                self.assertTrue({'index.html', 'manifest.json', 'article.md'}.issubset(z.namelist()))
                self.assertTrue(json.loads(z.read('manifest.json'))['complete'])


class TransferTests(TestCase):
    def test_range_retry_same_url_and_headers(self):
        payload = bytes(range(256)) * 16384
        seen = []
        lock = threading.Lock()

        class Serve(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                with lock:
                    seen.append(dict(self.headers))
                    first = len(seen) == 1
                if first:
                    self.send_error(503)
                    return
                start, end = map(int, self.headers['Range'].split('=')[1].split('-'))
                self.send_response(206)
                self.send_header('Content-Range', f'bytes {start}-{end}/{len(payload)}')
                self.send_header('Content-Length', str(end - start + 1))
                self.end_headers()
                self.wfile.write(payload[start:end + 1])

        server = ThreadingHTTPServer(('127.0.0.1', 0), Serve)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        link = f'http://127.0.0.1:{server.server_port}/sample.mp4'
        with tempfile.TemporaryDirectory() as root, patch('app.core.folder_cookies', return_value=[]), \
                patch.dict(os.environ, {'NO_PROXY': '127.0.0.1'}), \
                Transfer(Settings(connections=3), Path(root) / 'parts', lambda: False, Mock(), Mock()) as ctx:
            with ThreadPoolExecutor(2) as pool:
                jobs = [pool.submit(ctx.transfer, link, Path(root) / name, {'Referer': PAGE, 'Cookie': 'no'})
                        for name in ('cover', 'body')]
                for job in jobs:
                    self.assertEqual(job.result().read_bytes(), payload)
            self.assertFalse(ctx._transfers)
            self.assertEqual(ctx._done, 2 * len(payload))
            self.assertGreaterEqual(len(seen), 9)
            self.assertTrue(all(h.get('Referer') == PAGE and 'Cookie' not in h for h in seen))
            self.assertGreater(len({h['Range'] for h in seen}), 3)

    def test_cancel_before_request(self):
        with tempfile.TemporaryDirectory() as root, Transfer(Settings(), root, lambda: True, Mock(), Mock()) as ctx:
            with self.assertRaises(fastdl.Cancelled):
                ctx.transfer(DIRECT, Path(root) / 'cancel', {})
            self.assertFalse(list(Path(root).iterdir()))
