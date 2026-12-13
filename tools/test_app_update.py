"""app_update 的单元测试：用伪造的 GitHub 发布信息检查版本比较、安装包选择和发布说明的分组。

运行：.venv\\Scripts\\python.exe tools\\test_app_update.py
"""
import hashlib
import http.server
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app_update  # noqa: E402

NOTES = '''一段开头的话。

## 更新内容

### 修复
- 修了 **一个** 问题
- [安卓版] 只有手机上才有的修复
### 新功能
- 自动准备 YouTube 组件（`deno.exe`）
- [电脑版] 内置浏览器登录
  这是上一条的续行
- 【安卓版】网页登录
### 改进
* 滚动更顺了

## 下载
- WanxiangDownloader-9.9.9-windows-setup.exe
'''


def release(body=NOTES, version='9.9.9', digest='sha256:' + 'ab' * 32):
    def asset(name, size):
        return {'name': name, 'size': size, 'browser_download_url': f'{app_update.GITHUB_URL}/releases/download/v{version}/{name}', 'digest': digest}
    return {'tag_name': f'v{version}', 'html_url': f'{app_update.GITHUB_URL}/releases/tag/v{version}', 'published_at': '2026-11-10T08:00:00Z', 'body': body,
            'assets': [asset(f'WanxiangDownloader-{version}-windows.zip', 200), asset(f'WanxiangDownloader-{version}-windows-setup.exe', 100),
                       asset('WanxiangDownloader-2.1.1-android.apk', 50), asset('notes.txt', 1)]}


class ParseRelease(unittest.TestCase):
    def test_newer_windows_prefers_setup(self):
        rel = app_update.parse_release(release(), 'windows', '2.4.1')
        self.assertEqual(rel['version'], '9.9.9')
        self.assertTrue(rel['download'].endswith('-windows-setup.exe'))
        self.assertEqual((rel['size'], rel['digest'], rel['published']), (100, 'ab' * 32, '2026-11-10T08:00:00Z'))

    def test_not_newer(self):
        self.assertIsNone(app_update.parse_release(release(), 'windows', '9.9.9'))
        self.assertIsNone(app_update.parse_release(release(), 'windows', '10.0'))
        self.assertIsNone(app_update.parse_release(release(), 'android', '2.1.1'))     # 这次发布里安卓版没变

    def test_each_platform_has_own_version(self):
        self.assertEqual(app_update.parse_release(release(), 'android', '2.0.0')['version'], '2.1.1')

    def test_version_compare_is_numeric(self):
        self.assertIsNotNone(app_update.parse_release(release(version='2.10.0'), 'windows', '2.9.0'))
        self.assertIsNone(app_update.parse_release(release(version='2.5.0'), 'windows', '2.5.0'))

    def test_owner_and_channel(self):
        for change in (dict(draft=True), dict(prerelease=True), dict(html_url='https://example.invalid'),
                       dict(tag_name='v9.9.9-beta'), dict(tag_name='../outside')):
            self.assertIsNone(app_update.parse_release(dict(release(), **change), 'windows'))
        data = release()
        for a in data['assets']:
            a['browser_download_url'] = a['browser_download_url'].replace(app_update.REPO, 'someone/else')
        self.assertIsNone(app_update.parse_release(data, 'windows'))
        self.assertIsNone(app_update.parse_release(data, 'android'))

    def test_no_digest(self):
        self.assertEqual(app_update.parse_release(release(digest=None), 'windows', '1.0')['digest'], '')
        self.assertIsNone(app_update.parse_release(release(digest=None), 'android', '1.0.0'))

    def test_desktop_only_message_never_offers_test_apk(self):
        import json
        data = release()
        apk = data['assets'][2]
        with patch.object(app_update, '_opener') as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.geturl.return_value = app_update._API
            for suffix in ('android-debug.apk', 'android-unsigned.apk', 'android-test.apk'):
                apk['name'] = 'WanxiangDownloader-9.9.9-' + suffix
                apk['browser_download_url'] = f"{app_update.GITHUB_URL}/releases/download/v9.9.9/{apk['name']}"
                response.read.return_value = json.dumps(data).encode('utf-8')
                self.assertIsNone(app_update.check('android', current='1.0.0'))
                status = app_update.check('android', current='1.0.0', explain=True)
                self.assertEqual(status['version'], '')
                self.assertIn('Android 正式包', status['message'])
                self.assertNotIn('download', status)
            response.read.return_value = json.dumps(release()).encode('utf-8')
            self.assertIsNone(app_update.check('android', current='2.1.1', explain=True))
            self.assertEqual(app_update.check('android', current='1.0.0', explain=True)['version'], '2.1.1')


class ParseNotes(unittest.TestCase):
    def test_groups_in_fixed_order_and_platform_filter(self):
        got = app_update.parse_notes(NOTES, 'windows')
        self.assertEqual([g['title'] for g in got], ['新功能', '改进', '修复'])
        self.assertEqual(got[0]['items'], ['自动准备 YouTube 组件（`deno.exe`）', '内置浏览器登录 这是上一条的续行'])
        self.assertEqual(got[1]['items'], ['滚动更顺了'])
        self.assertEqual(got[2]['items'], ['修了 **一个** 问题'])

    def test_android_sees_its_own(self):
        got = app_update.parse_notes(NOTES, 'android')
        self.assertEqual(got[0]['items'], ['自动准备 YouTube 组件（`deno.exe`）', '网页登录'])
        self.assertEqual(got[2]['items'], ['修了 **一个** 问题', '只有手机上才有的修复'])

    def test_download_section_is_not_included(self):
        text = str(app_update.parse_notes(NOTES, 'windows'))
        self.assertNotIn('setup.exe', text)
        self.assertNotIn('开头的话', text)

    def test_fallback_plain_list(self):
        got = app_update.parse_notes('## 更新内容\n- 第一条\n- 第二条\n\n## 别的\n- 不要', 'windows')
        self.assertEqual(got, [{'title': '', 'items': ['第一条', '第二条']}])

    def test_fallback_without_heading(self):
        got = app_update.parse_notes('修了几个问题\n- 甲\n- 乙', 'android')
        self.assertEqual(got, [{'title': '', 'items': ['修了几个问题', '甲', '乙']}])

    def test_empty(self):
        self.assertEqual(app_update.parse_notes('', 'windows'), [])
        self.assertEqual(app_update.parse_notes(None, 'windows'), [])

    def test_group_only_for_other_platform_is_dropped(self):
        got = app_update.parse_notes('## 更新内容\n### 新功能\n- [安卓版] 手机的\n### 修复\n- 通用的', 'windows')
        self.assertEqual(got, [{'title': '修复', 'items': ['通用的']}])


class DownloadInstaller(unittest.TestCase):
    """应用内更新：校验通过才留下文件；校验不通过、没有校验值都不留文件（也就不会被运行）。"""

    @classmethod
    def setUpClass(cls):
        cls.payload = b'MZ fake installer ' * 1000

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Length', str(len(cls.payload)))
                self.end_headers()
                self.wfile.write(cls.payload)

            def log_message(self, *a):
                pass
        cls.srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f'http://127.0.0.1:{cls.srv.server_port}/WanxiangDownloader-9.9.9-windows-setup.exe'

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        # 仅替换 HTTP 传输，源校验与真实下载走同一路径。
        op = app_update._opener()
        mocked = patch.object(app_update, '_opener')
        mocked.start().return_value.open.side_effect = lambda req, timeout: op.open(self.url, timeout=timeout)
        self.addCleanup(mocked.stop)

    def rel(self, digest):
        return dict(app_update.parse_release(release(), 'windows'), digest=digest, size=len(self.payload))

    def phone(self):
        data = release(digest='sha256:' + hashlib.sha256(self.payload).hexdigest())
        name = app_update.PRODUCT + '-9.9.9-android.apk'
        data['assets'][2].update(name=name, size=len(self.payload),
            browser_download_url=f'{app_update.GITHUB_URL}/releases/download/v9.9.9/{name}')
        return app_update.parse_release(data, 'android')

    def test_phone_explicit_platform_digest_and_reuse(self):
        rel = self.phone()
        self.assertFalse(app_update.valid_installer(rel))
        self.assertTrue(app_update.valid_installer(rel, 'android'))
        with tempfile.TemporaryDirectory() as folder:
            path = app_update.download_installer(rel, folder, platform='android')
            self.assertEqual(os.path.basename(path), rel['name'])
            with patch.object(app_update, '_opener', side_effect=AssertionError):
                self.assertEqual(path, app_update.download_installer(rel, folder, platform='android'))

    def test_phone_rejects_wrong_package_or_missing_size(self):
        rel = self.phone()
        self.assertFalse(app_update.valid_installer(self.rel('a' * 64), 'android'))
        for override in (dict(name='other.apk'), dict(tag='v9.9.8'), dict(download=self.url),
                         dict(size=0), dict(size=2**32), dict(digest=''), dict(version='0.0.1')):
            with self.subTest(override=override), tempfile.TemporaryDirectory() as folder:
                with patch.object(app_update, '_opener', side_effect=AssertionError):
                    with self.assertRaises(RuntimeError):
                        app_update.download_installer(dict(rel, **override), folder, platform='android')
                self.assertEqual(os.listdir(folder), [])

    def test_phone_rejects_incorrect_size_hash_and_cancellation(self):
        rel = self.phone()
        for override in (dict(size=rel['size'] - 1), dict(size=rel['size'] + 1), dict(digest='0' * 64)):
            with self.subTest(override=override), tempfile.TemporaryDirectory() as folder:
                with self.assertRaises(RuntimeError):
                    app_update.download_installer(dict(rel, **override), folder, platform='android')
                self.assertEqual(os.listdir(folder), [])
        with tempfile.TemporaryDirectory() as folder:
            seen = []
            with self.assertRaises(InterruptedError):
                app_update.download_installer(rel, folder, seen.append, lambda: bool(seen), platform='android')
            self.assertEqual(os.listdir(folder), [])

    def test_foreign_url_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError):
                app_update.download_installer(dict(self.rel('f' * 64), download=self.url), d)
            self.assertEqual(os.listdir(d), [])

    def test_good_digest(self):
        with tempfile.TemporaryDirectory() as d:
            seen = []
            path = app_update.download_installer(self.rel(hashlib.sha256(self.payload).hexdigest()), d, seen.append)
            self.assertTrue(os.path.isfile(path))
            with open(path, 'rb') as f:
                self.assertEqual(f.read(), self.payload)
            self.assertEqual(seen[-1], 1.0)

    def test_bad_digest_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError):
                app_update.download_installer(self.rel('00' * 32), d)
            self.assertEqual(os.listdir(d), [])

    def test_missing_digest_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError):
                app_update.download_installer(self.rel(''), d)
            self.assertEqual(os.listdir(d), [])

    def test_reuses_verified_file(self):
        """下载完选了「稍后安装」：下次点「下载并安装」直接用已经下好、校验对得上的文件。"""
        with tempfile.TemporaryDirectory() as d:
            rel = self.rel(hashlib.sha256(self.payload).hexdigest())
            path = app_update.download_installer(rel, d)
            with patch.object(app_update, '_opener', side_effect=AssertionError('发起了冗余请求')):
                again = app_update.download_installer(rel, d)
            self.assertEqual(again, path)

    def test_stale_file_is_replaced(self):
        with tempfile.TemporaryDirectory() as d:
            rel = self.rel(hashlib.sha256(self.payload).hexdigest())
            with open(os.path.join(d, rel['name']), 'wb') as f:
                f.write(b'half downloaded or tampered')
            path = app_update.download_installer(rel, d)
            with open(path, 'rb') as f:
                self.assertEqual(f.read(), self.payload)

    def test_cancel_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(InterruptedError):
                app_update.download_installer(self.rel(hashlib.sha256(self.payload).hexdigest()), d, cancelled=lambda: True)
            self.assertEqual(os.listdir(d), [])

    def test_portable_requires_zip_from_same_release(self):
        rel = app_update.parse_release(release(), 'windows', portable=True)
        rel.update(digest=hashlib.sha256(self.payload).hexdigest(), size=len(self.payload))
        self.assertTrue(rel['name'].endswith('-windows.zip'))
        self.assertFalse(app_update.valid_installer(rel))
        self.assertTrue(app_update.valid_installer(rel, portable=True))
        self.assertFalse(app_update.valid_installer(dict(rel, page=''), portable=True))
        with tempfile.TemporaryDirectory() as folder:
            path = app_update.download_installer(rel, folder, portable=True)
            self.assertEqual(os.path.basename(path), rel['name'])
            seen = []
            with self.assertRaises(InterruptedError):
                app_update.download_installer(rel, folder, seen.append, lambda: bool(seen), portable=True)
            self.assertEqual(os.listdir(folder), [rel['name']])

    def test_late_cancel_and_size(self):
        rel = self.rel(hashlib.sha256(self.payload).hexdigest())
        with tempfile.TemporaryDirectory() as folder:
            seen = []
            with self.assertRaises(InterruptedError):
                app_update.download_installer(rel, folder, seen.append, lambda: bool(seen))
            self.assertEqual(os.listdir(folder), [])
            for size in (0, -1, len(self.payload) - 1, len(self.payload) + 1, 2**32):
                with self.assertRaises(RuntimeError):
                    app_update.download_installer(dict(rel, size=size), folder)
                self.assertEqual(os.listdir(folder), [])

    def test_redirect_only_to_github_asset_hosts(self):
        req = app_update.urllib.request.Request(self.rel('a' * 64)['download'])
        handler = app_update._ReleaseRedirect()
        for url in ('http://github.com/file', 'https://example.invalid/file',
                    'https://release-assets.githubusercontent.com.example.invalid/file'):
            with self.assertRaises(RuntimeError):
                handler.redirect_request(req, None, 302, '', {}, url)
        asset = 'https://release-assets.githubusercontent.com/file'
        self.assertEqual(handler.redirect_request(req, None, 302, '', {}, asset).full_url, asset)

    def test_only_setup_exe(self):
        with tempfile.TemporaryDirectory() as d:
            rel = dict(self.rel(hashlib.sha256(self.payload).hexdigest()), name='WanxiangDownloader-9.9.9-windows.zip')
            with self.assertRaises(RuntimeError):
                app_update.download_installer(rel, d)


if __name__ == '__main__':
    unittest.main(verbosity=1)
