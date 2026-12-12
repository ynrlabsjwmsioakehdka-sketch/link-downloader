"""Offline platform contract tests. No account, network or Qt display required."""

from concurrent.futures import ThreadPoolExecutor
from html import escape
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import patch

from ms_vendor.core import media
from ms_vendor.douyin_parser import DouyinParser
from ms_vendor.platform_adapters import build_default_registry
from ms_vendor.platform_adapters.bilibili import BilibiliAdapter
from ms_vendor.platform_adapters.channels import ChannelsAdapter
from ms_vendor.platform_adapters.doubao import DoubaoAdapter
from ms_vendor.platform_adapters.xiaohongshu import XiaohongshuAdapter

PNG = bytes.fromhex('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489'
                    '0000000d49444154789c6360f8cff01f00040101ff71eb47e50000000049454e44ae426082')
MP4 = b'\x00\x00\x00\x20ftypisom' + b'\x00' * 140000
SAMPLE = 'https://www.douyin.com/note/1234567890123456789'
CDN = 'https://cdn.example/'
ITEM = {'aweme_id': '1234567890123456789', 'desc': '作品标题',
        'images': [{'url_list': [CDN + 'one', CDN + 'two'], 'download_url_list': [CDN + 'marked'],
                    'video': {'play_addr': {'url_list': [CDN + 'live']}}}],
        'music': {'play_url': {'url_list': [CDN + 'audio']}}}


class Task:
    def __init__(self, data):
        self.data = data
        self.files, self.calls, self.warnings = [], [], []
        self.cancelled = False

    def transfer(self, url, path, headers):
        self.calls.append((url, headers))
        data = self.data[url]
        if isinstance(data, Exception):
            raise data
        path.write_bytes(data)
        return path

    def check_cancelled(self):
        if self.cancelled:
            raise InterruptedError('cancelled')

    def add_warning(self, warning):
        self.warnings.append(warning)

    def update(self, **fields):
        self.check_cancelled()

    def add_file(self, path):
        self.files.append(path)


def album():
    parsed = DouyinParser().result_from_item(ITEM, SAMPLE)
    parsed['assets'] = parsed['assets'][:1]
    return parsed


class VendorTests(unittest.TestCase):
    def test_lazy_registry(self):
        script = """import sys
from ms_vendor.platform_adapters import build_default_registry
r = build_default_registry()
assert r.detect('https://v.douyin.com/a/').platform_id == 'douyin'
assert not {'numpy','cv2','PIL','ms_vendor.platform_adapters.wechat','playwright','yt_dlp'} & set(sys.modules)
"""
        subprocess.run([sys.executable, '-c', script], check=True, timeout=30)

    def test_detection_separate_sessions_and_no_capture(self):
        registry = build_default_registry()
        for key, text in [('douyin', f'快来看看！{SAMPLE} 分享'),
                          ('bilibili', 'https://b23.tv/Abc'),
                          ('doubao', 'https://www.doubao.com/thread/x'),
                          ('wechat', 'https://mp.weixin.qq.com/s/abc'),
                          ('xiaohongshu', '分享 https://xhslink.cn/o/a'),
                          ('channels', 'https://weixin.qq.com/sph/abc')]:
            self.assertEqual(registry.detect(text).platform_id, key)
        self.assertIsNot(registry.get('doubao').session, registry.get('doubao').session)
        for text in ('https://fakexhslink.cn/o/test', 'https://weixin.qq.com.evil.invalid/sph/abc',
                     'capture://' + 'f' * 20, 'https://www.douyin.com/user/abc'):
            self.assertIsNone(registry.detect(text))

    def test_rendered_article_response_scope(self):
        from ms_vendor.core.browser import _wechat_video
        url = 'https://mp.weixin.qq.com/s/example'
        response = SimpleNamespace(status=206, url='https://mpvideo.qpic.cn/path/movie.mp4?x=1',
                                   headers={'content-type': 'video/mp4; charset=utf-8'})
        self.assertEqual(_wechat_video(url, response), response.url)
        self.assertIsNone(_wechat_video('https://www.example.com/', response))
        response.status = 403
        self.assertIsNone(_wechat_video(url, response))
        response.status = 200
        response.url = 'https://mpvideo.qpic.cn.example.com/movie.mp4'
        self.assertIsNone(_wechat_video(url, response))

    def test_douyin_router_match_and_mixed_resources(self):
        parser = DouyinParser()
        data = {'loaderData': {'first': None, 'note': {'videoInfoRes': {'item_list': [
            {'aweme_id': '99999999999'}, ITEM]}}}}
        html = '<script>window._ROUTER_DATA = ' + json.dumps(data) + '; next();</script>'
        match = parser._extract_first_item(parser._extract_router_data(html), ITEM['aweme_id'])
        self.assertEqual(match, ITEM)
        parsed = parser.result_from_item(match, SAMPLE)
        self.assertEqual([item['type'] for item in parsed['assets']], ['image', 'live', 'audio'])
        with self.assertRaises(ValueError):
            parser.result_from_item(match, SAMPLE + '1')
        task = Task({CDN + 'one': PNG, CDN + 'live': MP4, CDN + 'audio': b'ID3' + bytes(20)})
        with TemporaryDirectory() as tmp:
            out = media.download_assets(parsed, tmp, {}, task)
            self.assertEqual({p.name for p in out.iterdir()},
                             {'01.png', '01.mp4', '背景音乐.mp3', 'metadata.json'})
            self.assertNotIn('cdn.example', (out / 'metadata.json').read_text(encoding='utf8'))

    def test_validate_and_try_all_originals_before_pixel_processing(self):
        task = Task({CDN + 'one': b'<html>login</html>', CDN + 'two': PNG, CDN + 'marked': PNG})
        parsed = album()
        parsed['assets'][0]['http_headers'] = {'Origin': 'https://www.douyin.com', 'Cookie': 'private'}
        with TemporaryDirectory() as tmp, patch.object(media, '_repair') as repair:
            folder = media.download_assets(parsed, tmp, {}, task)
            repair.assert_not_called()
            self.assertEqual((folder / '01.png').read_bytes(), PNG)
            self.assertEqual([u for u, _ in task.calls], [CDN + 'one', CDN + 'two'])
            headers = task.calls[0][1]
            self.assertNotIn('Cookie', headers)
            self.assertIn('Origin', headers)
            self.assertEqual(headers['Referer'], 'https://www.iesdouyin.com/')

    def test_only_marked_douyin_and_worker_isolation(self):
        data = {CDN + 'one': ConnectionError(), CDN + 'two': PNG[:5], CDN + 'marked': PNG}
        parsed = album()
        threads = []

        def repair(path, stage):
            threads.append(threading.get_ident())
            stage.write_bytes(PNG)
            return True

        with TemporaryDirectory() as tmp, patch.object(media, '_repair', side_effect=repair):
            with ThreadPoolExecutor(max_workers=4) as pool:
                dirs = list(pool.map(lambda _: media.download_assets(parsed, tmp, {}, Task(data)), range(4)))
            self.assertEqual(len(set(dirs)), 4)
            self.assertEqual(len(threads), 4)
            self.assertEqual(len(set(threads)), 1)
            self.assertNotEqual(threads[0], threading.get_ident())
            for folder in dirs:
                self.assertEqual((folder / '01.png').read_bytes(), PNG)
                self.assertEqual((folder / '01_clean.png').read_bytes(), PNG)
            media.download_assets(parsed, tmp, {'remove_watermark': False}, Task(data))
            media.download_assets(dict(parsed, platform='xiaohongshu'), tmp, {}, Task(data))
            self.assertEqual(len(threads), 4)

    def test_repair_error_preserves_fallback(self):
        data = {CDN + 'marked': PNG}
        task = Task(data)
        with TemporaryDirectory() as tmp, patch.object(media, '_repair', side_effect=ImportError()):
            folder = media.download_assets(album(), tmp, {}, task)
            self.assertTrue(task.warnings)
            self.assertEqual((folder / '01.png').read_bytes(), PNG)
            self.assertFalse((folder / '01_clean.png').exists())

    def test_cancel_during_repair_cannot_publish(self):
        task = Task({CDN + 'marked': PNG})
        started = threading.Event()
        finish = threading.Event()

        def blocked(path, stage):
            started.set()
            finish.wait(4)
            stage.write_bytes(PNG)
            return True

        with TemporaryDirectory() as tmp, patch.object(media, '_repair', side_effect=blocked):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(media.download_assets, album(), tmp, {}, task)
                self.assertTrue(started.wait(2))
                task.cancelled = True
                with self.assertRaises(InterruptedError):
                    future.result(timeout=2)
                finish.set()
            media._repair_pool.submit(lambda: None).result(timeout=3)
            self.assertFalse(list(Path(tmp).rglob('*_clean.png')))
            self.assertFalse(list(Path(tmp).rglob('*.part')))

    def test_xhs_retry_stops_and_recommendations_are_ignored(self):
        adapter = XiaohongshuAdapter()
        page = 'https://www.xiaohongshu.com/explore/abcdef012345678901234567'
        html = '<script>window.__INITIAL_STATE__={"note":{"noteDetailMap":{"other":{"note":' \
               '{"noteId":"wrong","imageList":[{"url":"https://example.com/other"}]}}}}};</script>'
        with patch.object(adapter, '_fetch_page', return_value=(html, page)) as fetch:
            with self.assertRaises(ValueError):
                adapter.parse(page)
            self.assertLessEqual(fetch.call_count, 5)
            self.assertEqual(len({c.args[0] for c in fetch.call_args_list}), fetch.call_count)

    def test_xhs_real_original_live_and_signed_fallback(self):
        adapter = XiaohongshuAdapter()
        img = 'https://sns-webpic-qc.xhscdn.com/20261212/abcdef/photo!nd_prv'
        html = f'<meta property="og:image" content="{img.replace("prv", "dft")}?a=1&amp;b=2">'
        note = {'noteId': 'abc', 'type': 'normal', 'imageList': [
            {'urlDefault': img, 'livePhoto': True, 'stream': {'h264': [{'masterUrl': CDN + 'live'}]}}]}
        parsed = adapter.parse_note(note, 'https://www.xiaohongshu.com/explore/abc', page_html=html)
        first, second = parsed['assets']
        self.assertEqual(first['url'], 'https://sns-img-bd.xhscdn.com/photo')
        self.assertIn('?a=1&b=2', first['fallback_urls'][0])
        self.assertEqual(second['type'], 'live')
        self.assertEqual(second['index'], first['index'])

    def test_xhs_v2_and_native_quality(self):
        video = {'mediaV2': json.dumps({'stream': {'h264': [
            {'height': 720, 'master_url': CDN + 'a', 'backup_urls': [CDN + 'backup']},
            {'height': 1080, 'master_url': CDN + 'b'}]}})}
        note = {'noteId': 'abc', 'video': video, 'title': 'undefined'}
        state = {'note': {'noteDetailMap': {'abc': {'note': note}}}}
        html = '<script>x=0;window.__INITIAL_STATE__=' + json.dumps(state)[:-1] + ',"x":undefined};x=1;</script>'
        parsed = XiaohongshuAdapter().parse_html(html, 'https://www.xiaohongshu.com/explore/abc')
        self.assertEqual(parsed['title'], 'undefined')
        self.assertEqual(parsed['assets'][0]['url'], CDN + 'b')
        self.assertEqual([fmt['height'] for fmt in parsed['_native_info']['formats']], [1080, 720])

    def test_bili_pages_tracks_and_audio(self):
        adapter = BilibiliAdapter()
        view = {'title': '合集', 'bvid': 'BV1xx411c7mD',
                'pages': [{'page': 1, 'cid': 123}, {'page': 2, 'cid': 456, 'part': '第二集'}]}
        dash = {'video': [{'baseUrl': CDN + 'a', 'backupUrl': [CDN + 'a2'],
                           'width': 1920, 'height': 1080, 'frameRate': '60000/1001', 'id': 116}],
                'audio': [{'base_url': CDN + 'b', 'codecs': 'mp4a.40.2', 'id': 30280}]}
        with patch.object(adapter, '_data', side_effect=[view, {'dash': dash}]):
            parsed = adapter.parse('https://www.bilibili.com/video/BV1xx411c7mD/?p=2')
        self.assertEqual(parsed['_collection']['current'], 1)
        info = parsed['_native_info']
        self.assertEqual(info['cid'], '456')
        self.assertTrue(info['subtitles']['danmaku'][0]['url'].endswith('/456.xml'))
        self.assertAlmostEqual(info['formats'][1]['fps'], 59.94, places=2)
        self.assertEqual(info['formats'][1]['url_candidates'], [CDN + 'a2'])
        with self.assertRaises(ValueError):
            adapter._formats({'dash': {'video': dash['video']}}, {})

    def test_doubao_mixed_independent_failures(self):
        adapter = DoubaoAdapter()
        source = {'image_ori_raw': {'url': CDN + 'original'}, 'vid': 'video'}
        with patch.object(adapter, '_request_thread_share', return_value={'nested': json.dumps(source)}), \
                patch.object(adapter, '_get_video_info', side_effect=ValueError('expired')):
            parsed = adapter.parse('https://www.doubao.com/thread/wExample')
        self.assertEqual(parsed['assets'][0]['url'], CDN + 'original')
        self.assertTrue(parsed['warnings'])
        self.assertEqual(parsed['_request_headers']['Origin'], 'https://www.doubao.com')
        serialized = escape(json.dumps(source))
        script = f'<script data-fn-args="{serialized}" data-fn-name="mergeLoaderData"></script>'
        self.assertEqual(len(adapter._extract_images(script * 2)), 1)

    def test_channels_cover_only_and_h265(self):
        adapter = ChannelsAdapter()
        url = 'https://weixin.qq.com/sph/abc'
        feed = {'coverUrl': CDN + 'cover', 'h264VideoInfo': {'width': 1080}}
        with self.assertRaisesRegex(ValueError, '封面'):
            adapter.parse_profile({'data': {'feedInfo': feed}}, url)
        feed['h265VideoInfo'] = {'videoUrl': CDN + 'video'}
        parsed = adapter.parse_profile({'data': {'feedInfo': feed}}, url)
        task = Task({CDN + 'video': MP4})
        with TemporaryDirectory() as tmp:
            target = adapter.download(parsed, tmp, {}, task)
            self.assertEqual(target.read_bytes(), MP4)
            self.assertEqual(task.calls[0][1]['Origin'], 'https://channels.weixin.qq.com')

    def test_partial_failure_persists_manifest_but_does_not_report_success(self):
        parsed = DouyinParser().result_from_item(ITEM, SAMPLE)
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, '2/3'):
                media.download_assets(parsed, tmp, {}, Task({CDN + 'one': PNG}))
            manifest, = Path(tmp).rglob('metadata.json')
            self.assertEqual(json.loads(manifest.read_text(encoding='utf8'))['failed_files'],
                             ['01.mp4', '背景音乐.mp3'])


if __name__ == '__main__':
    unittest.main()
