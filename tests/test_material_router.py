"""Router Hook 的单测：重点是「优先平台失败要静默回退、强制平台失败要报错」这条契约。

不联网、不起界面：把 detect_platform / parse_material 换成假的，只验路由决策。

    python -m unittest tests.test_material_router -v
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from app.material_studio import router  # noqa: E402
from app.material_studio import bridge  # noqa: E402


class FakeVideo:
    def __init__(self, platform='抖音'):
        self.platform = platform


class FakeAdapter:
    def __init__(self, fail=False):
        self.fail = fail
        self.parsed = []

    def parse(self, share_text, options=None):
        self.parsed.append(share_text)
        if self.fail:
            raise RuntimeError('接口 403')
        return {'success': True, 'platform': 'x'}


class FakeParser:
    def __init__(self):
        self.logs = []

    def get_settings(self):
        return {}

    def log(self, level, message):
        self.logs.append((level, message))


class RouterContractTest(unittest.TestCase):
    def setUp(self):
        self.results, self.errors = [], []
        self._saved = (router.detect_platform, router.parse_material)

    def tearDown(self):
        router.detect_platform, router.parse_material = self._saved

    def patch(self, platform, adapter, forced_fail=None):
        def fake_detect(text):
            return (platform, adapter) if adapter else None

        def fake_parse(text, url=None, settings=None):
            if forced_fail:
                raise bridge.MaterialParseError(forced_fail)
            return FakeVideo(), adapter

        router.detect_platform = fake_detect
        router.parse_material = fake_parse

    def handle(self, url='https://v.douyin.com/abc/', extra=None):
        return router.try_handle(
            FakeParser(), url,
            on_result=lambda u, v: self.results.append(v),
            on_error=lambda u, msg, raw: self.errors.append((msg, raw)),
            extra=extra,
        )

    def test_preferred_success_marks_handled(self):
        self.patch('douyin', FakeAdapter())
        self.assertTrue(self.handle())
        self.assertEqual(len(self.results), 1)

    def test_preferred_failure_falls_back_silently(self):
        self.patch('douyin', FakeAdapter(), forced_fail='403')
        parser = FakeParser()
        handled = router.try_handle(parser, 'https://v.douyin.com/abc/',
                                    on_result=lambda *a: None,
                                    on_error=lambda *a: self.errors.append(a))
        self.assertFalse(handled, '抖音失败必须交还原版解析')
        self.assertEqual(self.errors, [], '回退时不能弹错误')
        self.assertTrue(parser.logs, '至少要写一条日志说明为什么回退')

    def test_forced_platform_reports_error(self):
        self.patch('doubao', FakeAdapter(), forced_fail='解析失败')
        self.assertTrue(self.handle('https://www.doubao.com/thread/x'))
        self.assertTrue(self.errors, '豆包没有原版兜底，必须报错')

    def test_unknown_platform_ignored(self):
        self.patch(None, None)
        self.assertFalse(self.handle('https://example.com/video/1'))
        self.assertEqual(self.results, [])

    def test_sniffed_extra_is_ignored(self):
        adapter = FakeAdapter()
        self.patch('douyin', adapter)
        self.assertFalse(self.handle(extra={'url': 'https://x/1.mp4'}))
        self.assertEqual(adapter.parsed, [], '嗅探结果不能进自研解析')


if __name__ == '__main__':
    unittest.main()
