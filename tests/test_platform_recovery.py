"""原生与平台适配器选档、移动笔记模板及防止队列错位的离线回归。"""
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, Mock, patch

import requests

from app import core
from app.config import Settings
from app.history import History
from app.material_studio import router
from ms_vendor.platform_adapters.bilibili import BilibiliAdapter
from ms_vendor.platform_adapters.channels import ChannelsAdapter
from ms_vendor.platform_adapters.xiaohongshu import XiaohongshuAdapter


BILI = 'https://www.bilibili.com/video/BV1xx411c7mD/'
SHORT = 'https://xhslink.com/o/MixedCase'
NOTE_ID = 'abcdef012345678901234567'
NOTE = 'https://www.xiaohongshu.com/discovery/item/' + NOTE_ID


def android():
    path = Path(__file__).resolve().parents[1] / 'android/app/src/main/python/android_bridge.py'
    spec = importlib.util.spec_from_file_location('phone_recovery', path)
    phone = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(phone)
    phone._core = core
    return phone


def media_info(resolution, *, cid='101', codec='avc1'):
    return {'id': 'BV1xx411c7mD', 'extractor_key': 'BiliBili', 'cid': cid,
            'title': '测试视频', 'description': '测试视频内容', 'webpage_url': BILI,
            'formats': [{'format_id': 'v' + str(resolution), 'url': 'https://example.org/test.mp4',
                         'height': resolution, 'vcodec': codec, 'acodec': 'none', 'ext': 'mp4'},
                        {'format_id': 'a', 'url': 'https://example.org/a.m4a', 'ext': 'm4a',
                         'vcodec': 'none', 'acodec': 'mp4a.40.2'}]}


def extractor(data):
    ydl = MagicMock()
    ydl.__enter__.return_value = ydl
    if isinstance(data, Exception):
        ydl.extract_info.side_effect = data
    else:
        ydl.extract_info.return_value = data
    ydl.sanitize_info.side_effect = lambda raw: raw
    return ydl


class BiliPriority(unittest.TestCase):
    def test_dash_without_audio_does_not_outrank_complete_stream(self):
        native = media_info(1080)
        native['formats'] = [dict(native['formats'][0], url='https://example.org/video.m4s', acodec=None)]
        result, _ = self.desktop(native, media_info(720))
        self.assertEqual(result.options[0].res, 720)
        self.assertEqual(len(result.options[0].streams), 2)
        # 原作者确实只上传无声作品时，保留手动下载选项并标注。
        opts = router.bili_options(native, core.build_options(native))
        self.assertIn('无音轨', opts[0].label)

    def test_cid_from_danmaku_rejects_replaced_part(self):
        native = media_info(480)
        native.pop('cid')
        native['subtitles'] = {'danmaku': [{'url': 'https://comment.bilibili.com/101.xml'}]}
        self.assertTrue(router.same_bili_part(native, media_info(1080)))
        self.assertFalse(router.same_bili_part(native, media_info(1080, cid='102')))
        video, alt = self.desktop(native, media_info(1080, cid='102'))
        alt.assert_called_once()
        self.assertEqual(video.options[0].res, 480)

    def test_phone_filters_unsupported_mux_and_decoder(self):
        phone = android()
        for codec in ('flac', 'ec-3', 'opus'):
            self.assertFalse(phone._is_aac({'acodec': codec, 'ext': 'm4a'}))
        self.assertTrue(phone._is_aac({'acodec': 'aac', 'ext': 'mp4'}))
        caps = Mock()
        caps.canDecode.return_value = False
        phone.set_media_caps(caps)
        data = {'formats': [{'url': 'https://example.org/' + codec, 'vcodec': codec,
                             'width': 1920, 'height': 1080, 'acodec': 'aac'}
                            for codec in ('av01', 'vp9', 'hevc', 'avc1')]}
        self.assertEqual(phone._phone_formats(data)['formats'], data['formats'][-1:])
        self.assertEqual(caps.canDecode.call_count, 3)
        caps.container_for.assert_not_called()

    def test_audio_only_never_pretends_to_be_a_bili_video(self):
        info = media_info(480)
        info['formats'] = info['formats'][1:]
        phone = android()
        with patch('app.core.new_ydl', return_value=extractor(info)), \
                patch.object(BilibiliAdapter, 'parse', side_effect=ValueError('没有视频')):
            self.assertIn('视频轨道', json.loads(phone.parse(BILI, False))['error'])
            parser = core.Parser(Settings, Mock())
            self.addCleanup(parser.pool.shutdown)
            ok, bad = Mock(), Mock()
            parser._run(BILI, ok, bad, None, probe=False)
            ok.assert_not_called()
            self.assertIn('视频轨道', bad.call_args.args[1])

    def test_dash_backup_only_and_unusual_audio_layout(self):
        play = {'dash': {'video': [None, {'id': '80', 'backup_url': 'https://example.org/video.m4s',
                                          'frameRate': '30000/1001', 'height': '1080', 'size': 'N/A'}],
                         'audio': {'baseUrl': 'https://example.org/music.m4s'},
                         'flac': {'audio': {'baseUrl': 'https://example.org/music2.m4s'}}},
                'support_formats': [None, {'quality': '80', 'new_description': '1080P 高清'}]}
        tracks = BilibiliAdapter._formats(play, {})
        self.assertEqual(tracks[-1]['format'], '1080P 高清')
        self.assertIsNone(tracks[-1]['filesize'])
        self.assertEqual(tracks[-1]['url'], 'https://example.org/video.m4s')
        self.assertEqual(tracks[1]['acodec'], 'flac')

    def desktop(self, native, alt):
        parser = core.Parser(Settings, Mock())
        self.addCleanup(parser.pool.shutdown)
        ok, bad = Mock(), Mock()
        ydl = extractor(native)
        with patch('app.core.new_ydl', return_value=ydl), patch.object(
                BilibiliAdapter, 'parse', return_value={'_native_info': alt}) as parse:
            parser._run(BILI, ok, bad, None, probe=False)
        bad.assert_not_called()
        ok.assert_called_once()
        ydl.extract_info.assert_called_once()
        return ok.call_args.args[1], parse

    def test_desktop_native_1080_first(self):
        video, alt = self.desktop(media_info(1080), media_info(480))
        self.assertEqual(video.options[0].res, 1080)
        self.assertEqual(len(video.options[0].streams), 2)
        alt.assert_not_called()

    def test_desktop_low_quality_compares_and_preserves_subs(self):
        native = dict(media_info(480), subtitles={'zh': [{'ext': 'srt'}]})
        video, alt = self.desktop(native, media_info(1080))
        self.assertEqual(video.options[0].res, 1080)
        self.assertIn('zh', video.info['subtitles'])
        self.assertEqual(video.info['material_source'], 'bilibili')
        alt.assert_called_once()
        for other in (media_info(360), media_info(480), media_info(1080, cid='102')):
            video, _ = self.desktop(native, other)
            self.assertNotIn('material_source', video.info)

    def test_desktop_native_down_uses_backup(self):
        video, alt = self.desktop(ValueError('Unsupported URL'), media_info(720))
        alt.assert_called_once()
        self.assertEqual(video.options[0].res, 720)

    def test_login_not_replaced_by_public_result(self):
        result = router.attempt(BILI, Settings())
        with patch.object(BilibiliAdapter, 'parse') as alt:
            for msg in ('请先登录', '服务器拒绝访问', '地区限制', '请求过于频繁', '登录已过期'):
                self.assertIsNone(router.better_bili(result, BILI, Settings(), error=msg))
            alt.assert_not_called()

    def test_phone_filters_before_comparison_and_stores_once(self):
        phone = android()
        phone._history = Mock()
        for native, backup, expected, calls in (
                (media_info(1080), media_info(480), 1080, 1),
                (media_info(480), media_info(1080), 1080, 2),
                (media_info(480), media_info(1080, codec='av01'), 480, 2),
                (ValueError('Unsupported URL'), media_info(720), 720, 1)):
            phone._history.reset_mock()
            with patch('app.core.new_ydl', return_value=extractor(native)), patch.object(
                    BilibiliAdapter, 'parse', return_value={'_native_info': backup}), patch.object(
                    phone, '_phone_options', wraps=phone._phone_options) as prepare:
                row = json.loads(phone.parse(BILI, False))
                self.assertEqual(row['options'][0]['res'], expected)
                self.assertEqual(prepare.call_count, calls)
                phone._history.add_parse.assert_called_once()

    def test_phone_keeps_old_queue_indices_and_groups_history(self):
        phone = android()
        phone._history = History(':memory:')
        self.addCleanup(phone._history.conn.close)
        entries = [phone._video_result(media_info(res), BILI, Settings(), core._Logger(), False)
                   for res in (480, 1080, 480)]
        low, high, again = (x['key'] for x in entries)
        self.assertNotEqual(low, high)
        self.assertEqual(low, again)
        self.assertEqual(phone._infos[low][1][0].res, 480)
        self.assertEqual(phone._infos[high][1][0].res, 1080)
        for key in (low, high):
            phone.history_add(key, 0, 'content://demo/' + key, 5)
        self.assertEqual(len(json.loads(phone.library_list('测试视频内容'))), 2)
        self.assertEqual(len(phone._history.lookup(media_info(480))), 2)
        self.assertIn('error', json.loads(phone.download(low, 99, 'unused', Mock())))


class NativeProbe(unittest.TestCase):
    def test_probe_never_buffers_a_full_video_if_range_is_ignored(self):
        from app.extractors import DouyinShareIE
        ie = DouyinShareIE(MagicMock())
        response = MagicMock(headers={})
        response.read.return_value = b''
        with patch.object(ie, '_RATIOS', ('default',)), patch.object(ie, '_request_webpage', return_value=response):
            ie._extract_formats('1', {'play_addr': {'uri': 'example'}})
        response.read.assert_called_once_with(65536)
        response.close.assert_called_once()


class XhsMobile(unittest.TestCase):
    def test_mobile_clipboard_keeps_case_and_full_query(self):
        text = r'分享 xhslink.cn/o/MiX' + '\u200b' + r'edCase 和 https:\/\/m.xiaohongshu.com/note/abc?xsec\_token=A_b=\&x=1'
        self.assertEqual(json.loads(android().extract_urls(text)), [
            'https://xhslink.cn/o/MiXedCase', 'https://m.xiaohongshu.com/note/abc?xsec_token=A_b=&x=1'])
        self.assertEqual(core.extract_urls('https://example.org/path/xhslink.com/o/foo'),
                         ['https://example.org/path/xhslink.com/o/foo'])

    def test_redirect_and_duplicate_mobile_streams(self):
        adapter = XiaohongshuAdapter()
        redirect = r'<script>window.location.replace("https:\u002F\u002Fm.xiaohongshu.com\/note\/abc?x=1\u0026y=2")</script>'
        self.assertEqual(adapter._short_link_target(redirect), 'https://m.xiaohongshu.com/note/abc?x=1&y=2')
        first = {'master_url': '//example.org/main.mp4', 'backup_urls': [None, '//example.org/alt.mp4'],
                 'width': 1080, 'height': 1920, 'audio_codec': 'aac', 'video_codec': 'h264'}
        second = dict(first, backup_urls='//example.org/backup.mp4')
        video = {'media': json.dumps({'stream': {'h264': first}}),
                 'media_v2': {'video': {'stream': {'h264': [second]}, 'opaque1': 'invalid'}}}
        payload = self.html(video=video, user=None, imageList=[None])
        parsed = adapter.parse_html(payload, SHORT, NOTE)
        self.assertEqual(parsed['quality'], '1080p')
        fmt, = parsed['_native_info']['formats']
        self.assertEqual(fmt['acodec'], 'aac')
        self.assertEqual(fmt['url_candidates'], ['https://example.org/main.mp4', 'https://example.org/alt.mp4',
                                                  'https://example.org/backup.mp4'])

    def test_live_photo_mobile_aliases_keep_still_and_motion_together(self):
        payload = self.html(type='normal', video=None, imageList=[
            {'url': '//example.org/cover.webp', 'livePhoto': True, 'infoList': [None],
             'stream': {'h264': {'backup_urls': ['//example.org/live.mp4']}}}])
        parsed = XiaohongshuAdapter().parse_html(payload, SHORT, NOTE)
        self.assertEqual([(a['type'], a['index']) for a in parsed['assets']], [('image', 1), ('live', 1)])
        self.assertEqual(parsed['assets'][1]['url'], 'https://example.org/live.mp4')
        self.assertEqual(parsed['cover'], 'https://example.org/cover.webp')

    def test_wrong_note_or_channel_without_video_never_sniffs_recommendations(self):
        phone = android()
        channel_url = 'https://weixin.qq.com/sph/abc'
        def cover_only(*_):
            return ChannelsAdapter().parse_profile({'data': {'feedInfo': {'coverUrl': 'https://example.org/img'}}},
                                                   channel_url)
        with patch.object(XiaohongshuAdapter, '_fetch_page', return_value=(self.html(noteId='wrong'), NOTE)), \
                patch.object(ChannelsAdapter, 'parse', side_effect=cover_only), \
                patch('app.core.new_ydl') as fallback, patch.object(phone, '_sniff_page') as sniff:
            self.assertIn('推荐', json.loads(phone.parse(SHORT))['error'])
            self.assertIn('封面', json.loads(phone.parse(channel_url))['error'])
            fallback.assert_not_called()
            sniff.assert_not_called()

    def test_native_fallback_does_not_take_first_recommendation(self):
        from app.extractors import XiaoHongShuNoteIE
        from yt_dlp.utils import ExtractorError
        ie = XiaoHongShuNoteIE(MagicMock())
        other = {'noteId': 'wrong', 'title': '其他作品', 'imageList': [{'url': 'https://example.org/p.jpg'}]}
        with patch.object(ie, '_download_webpage', return_value='<html></html>'), \
                patch.object(ie, '_search_json', return_value={'note': {'noteDetailMap': {'x': {'note': other}}}}), \
                self.assertRaises(ExtractorError):
            ie._real_extract(NOTE)

    @staticmethod
    def html(note=None, **overrides):
        note = note or {'noteId': NOTE_ID, 'type': 'video', 'title': '手机页', 'desc': '文案 #城市',
                        'user': {'nickName': '作者'}, 'imageList': [{'url': '//example.org/cover.webp'}],
                        'tagList': [{'name': '城市'}, {'name': '工艺'}],
                        'video': {'media': {'stream': {'h264': [None, {'width': 1080, 'height': 520,
                                    'fps': '60.0', 'backupUrls': ['//example.org/video.mp4']}]}}}}
        data = {'noteData': {'data': {'noteData': dict(note, **overrides)}}}
        return '<script>window.__INITIAL_STATE__=' + json.dumps(data) + ';</script>'

    def test_mobile_metadata_stream_and_caption(self):
        adapter = XiaohongshuAdapter()
        with patch.object(adapter, '_fetch_page', return_value=(self.html(), NOTE)):
            result = adapter.parse(SHORT, {'mobile': True})
        info = result['_native_info']
        self.assertIn('Android', info['http_headers']['User-Agent'])
        self.assertEqual(info['uploader'], '作者')
        self.assertEqual(info['description'], '文案 #城市\n#工艺')
        self.assertEqual(info['tags'], ['城市', '工艺'])
        self.assertEqual(info['thumbnail'], 'https://example.org/cover.webp')
        self.assertEqual(info['formats'][0]['fps'], 60)
        self.assertEqual(info['formats'][0]['url'], 'https://example.org/video.mp4')

    def test_short_link_alias_only_on_recoverable_failure(self):
        adapter = XiaohongshuAdapter()
        with patch.object(adapter, '_fetch_page', side_effect=[requests.ConnectionError(), (self.html(), NOTE)]) as fetch:
            self.assertEqual(adapter.parse(SHORT)['work_id'], NOTE_ID)
            self.assertEqual(fetch.call_args_list[1].args[0], SHORT.replace('.com', '.cn'))
        with patch.object(adapter, '_fetch_page', side_effect=ValueError('需要登录小红书')) as fetch:
            with self.assertRaisesRegex(ValueError, '需要登录小红书'):
                adapter.parse(SHORT)
            fetch.assert_called_once()

    def test_wrong_page_and_cover_only_rejected(self):
        adapter = XiaohongshuAdapter()
        with self.assertRaises(ValueError):
            adapter.parse_html(self.html(noteId='wrong'), SHORT, NOTE)
        with self.assertRaises(ValueError):
            adapter.parse_html(self.html(video=None), SHORT, NOTE)
        with self.assertRaises(ValueError):
            adapter.parse_html('<script>let recommendation={"masterUrl":"https://example.org/a.mp4"}</script>',
                               SHORT, NOTE)

    def test_page_video_only_if_target_matches(self):
        adapter = XiaohongshuAdapter()
        html = self.html(video={}) + f'<meta property="og:url" content="{NOTE}">' \
               '<meta content="//example.org/asset?id=1&amp;quality=2" property="og:video">'
        asset = adapter.parse_html(html, SHORT, NOTE)['assets'][0]
        self.assertEqual(asset['url'], 'https://example.org/asset?id=1&quality=2')
        with self.assertRaises(ValueError):
            adapter.parse_html(html.replace(NOTE, NOTE + 'wrong'), SHORT, NOTE)

    def test_phone_selects_mobile_and_records_correct_platform(self):
        phone = android()
        phone._history = History(':memory:')
        self.addCleanup(phone._history.conn.close)
        with patch.object(XiaohongshuAdapter, '_fetch_page', return_value=(self.html(), NOTE)), \
                patch('app.core.new_ydl') as fallback:
            row = json.loads(phone.parse(SHORT))
            fallback.assert_not_called()
        info, _ = phone._infos[row['key']]
        self.assertIn('Android', info['http_headers']['User-Agent'])
        self.assertEqual(row['caption'], '文案 #城市\n#工艺')
        phone.history_add(row['key'], 0, 'content://demo/1', 100)
        record, = json.loads(phone.library_list('工艺'))
        self.assertEqual(record['platform'], '小红书')
        self.assertEqual(record['caption'], row['caption'])
