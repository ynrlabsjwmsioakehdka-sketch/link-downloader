"""Non-interactive public preview boundaries. No user profile or network."""
import json
import unittest
from unittest.mock import patch

from app.material_studio import router
from ms_vendor.platform_adapters.base import ParseRejected
from ms_vendor.platform_adapters.channels import ChannelsAdapter
from ms_vendor.platform_adapters.douyin import DouyinAdapter


class PublicBoundary(unittest.TestCase):
    NOTE = 'https://www.douyin.com/note/1234567890123456789'
    CHANNEL = 'https://weixin.qq.com/sph/sample'

    def note(self, body, *, images=False, status=200):
        adapter = DouyinAdapter()
        work_id = self.NOTE.rsplit('/', 1)[1]
        entry = {'itemId': work_id}
        if images:
            entry['videoInfoRes'] = {'item_list': [None, {'aweme_id': work_id,
                'images': [{'url_list': ['https://cdn.example/photo.webp']}]}]}
        state = json.dumps({'loaderData': {'note_(id)/page': entry}})
        with patch.object(adapter.parser.session, 'get') as get, \
                patch.object(router, 'detect_platform', return_value=('douyin', adapter)):
            page = get.return_value.__enter__.return_value
            page.status_code = status
            page.text = body + '<script>window._ROUTER_DATA = ' + state + ';</script>'
            return router.attempt(self.NOTE, None)

    def test_note_visible_app_prompt_blocks_icon_fallback(self):
        result = self.note('<div>抱歉出错了</div><span>请尝试在抖音内观看</span><img src="icon.png">')
        self.assertTrue(result.stop_fallback)
        self.assertIn('未取得图集', result.error)
        self.assertIsNone(result.video)

    def test_script_translations_do_not_mask_success_or_transient_error(self):
        body = '<script>let msg="请尝试在抖音内观看";</script>'
        self.assertFalse(self.note(body).stop_fallback)
        self.assertTrue(self.note(body, status=403).stop_fallback)
        result = self.note('<p>请尝试在抖音内观看</p>', images=True)
        self.assertIsNotNone(result.video)
        self.assertEqual(result.video.options[0].kind, 'gallery')

    def test_preview_rejects_deceptive_or_missing_cover_media(self):
        cover = 'https://cdn.example/cover'
        for payload in [None, {'errCode': 1}, {'data': {}},
                        {'data': {'feedInfo': {'coverUrl': cover, 'videoUrl': cover}}},
                        {'data': {'feedInfo': {'videoUrl': 'https://cdn.example/pic.JPG?x=1'}}}]:
            with self.subTest(payload=payload), self.assertRaises(ParseRejected):
                ChannelsAdapter().parse_profile(payload, self.CHANNEL)

    def test_preview_codec_fallback_rejects_only_invalid_field(self):
        a, b = 'https://cdn.example/avc', 'https://cdn.example/hevc'
        feed = {'h264VideoInfo': {'videoUrl': 'https://[broken', 'originVideoUrl': a},
                'h265VideoInfo': {'videoUrl': b}}
        def choose():
            return ChannelsAdapter().parse_profile({'data': {'feedInfo': feed}}, self.CHANNEL)['assets'][0]['url']
        self.assertEqual(choose(), a)
        feed['coverUrl'] = a
        self.assertEqual(choose(), b)

    def test_rejection_is_terminal_on_both_entry_points(self):
        for status in (401, 403, 429):
            with self.subTest(status=status), patch('ms_vendor.platform_adapters.channels.metadata_session') as session:
                response = session.return_value.__enter__.return_value.post.return_value.__enter__.return_value
                response.status_code = status
                for mobile in (False, True):
                    result = router.attempt(self.CHANNEL, None, mobile=mobile)
                    self.assertTrue(result.stop_fallback)
                    self.assertIsNone(result.video)
                response.json.assert_not_called()
