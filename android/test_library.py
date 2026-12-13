"""CPU-only tests of the actual Android Python bridge and SQLite history."""
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from android.app.src.main.python import android_bridge as bridge
from app import GITHUB_URL, PRODUCT, app_update
from app.history import History


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.history = History(':memory:')
        self.addCleanup(self.history.conn.close)
        self.enterContext(patch.object(bridge, '_history', self.history))

    def put(self, n, *, tag='1080P', platform='B站', count=0, caption=''):
        self.history.add_record(f'key{n}', f'作品 {n}', platform, '作者', '', tag, f'content://media/{n}',
                                128, count=count, caption=caption)

    def test_page_past_500_and_exact_lookup(self):
        for i in range(603):
            self.put(i, caption='c' * 4096 + ('_50% 手记' if i == 0 else ''))
        # A clock tick can cover several concurrent downloads.
        self.history.conn.execute("UPDATE downloads SET ts=1")
        result = json.loads(bridge.library_page())
        self.assertEqual(result['total'], 603)
        self.assertEqual(len(result['rows']), 48)
        self.assertNotIn('caption', result['rows'][0])
        self.assertLess(len(json.dumps(result)), 32768)
        keys = [r['id'] for offset in range(0, 603, 48)
                for r in json.loads(bridge.library_page(offset=offset))['rows']]
        self.assertEqual(keys, list(range(603, 0, -1)))
        match = json.loads(bridge.library_page('_50%', 'B站', '视频'))
        self.assertEqual(match['total'], 1)
        name = match['rows'][0]['filepath']
        self.assertEqual(name, 'content://media/0')
        self.assertTrue(json.loads(bridge.library_item(name))[0]['caption'].endswith('_50% 手记'))
        self.assertEqual(json.loads(bridge.library_item('content://media/no-such-item')), [])
        self.assertEqual(len(json.loads(bridge.history_list(limit=40))), 40)

    def test_history_and_parses_page_past_500(self):
        for i in range(603):
            self.put(i)
            bridge.parse_add('video', f'key{i}', f'作品 {i}', 'B站', '', f'https://example.org/{i}', '')
        self.history.conn.execute("UPDATE downloads SET ts=1")
        self.history.conn.execute("UPDATE parses SET ts=1")
        for query in bridge.history_list, bridge.parse_list:
            with self.subTest(query=query.__name__):
                rows = [r for offset in range(0, 603, 48)
                        for r in json.loads(query(limit=49, offset=offset))[:48]]
                self.assertEqual([row['id'] for row in rows], list(range(603, 0, -1)))
                self.assertEqual(json.loads(query(offset=603)), [])
                self.assertTrue(all('caption' not in row for row in rows))

    def test_open_parse_prefers_exact_saved_work_not_title_or_latest_page(self):
        url = 'https://example.org/catalog'
        parse_id = bridge.parse_add('video', 'p:exact', '同名', '小红书', '', url, '')
        def save(key, tag, suffix):
            return self.history.add_record(key, '同名', '小红书', '作者', url, tag, 'content://media/' + suffix,
                                           123, caption='完整笔记文案' * 50)
        older = save('p:exact', '图文', 'album')
        newer = save('p:exact', '1080P', 'movie')
        self.history.rename(older, '本地新标题')
        save('p:other', '实况', 'other')
        for i in range(501):
            self.put(i)
        self.history.conn.execute('UPDATE downloads SET ts=1')
        rows = json.loads(bridge.saved_for_parse(parse_id))
        self.assertEqual([r['id'] for r in rows], [newer, older])
        self.assertEqual([r['title'] for r in rows], ['本地新标题', '本地新标题'])
        self.assertEqual([r['filepath'] for r in rows], ['content://media/movie', 'content://media/album'])
        self.assertTrue(all('caption' not in r for r in rows))
        self.assertIn('完整笔记文案', json.loads(bridge.library_item(rows[1]['filepath']))[0]['caption'])
        bridge.history_delete(newer)
        self.assertEqual([r['id'] for r in json.loads(bridge.saved_for_parse(parse_id))], [older])
        bridge.parse_delete(parse_id)
        self.assertEqual(json.loads(bridge.saved_for_parse(parse_id)), [])

    def test_open_parse_ignores_missing_empty_and_pan_keys(self):
        for kind, key in [('video', ''), ('pan', 'pan:123'), ('video', 'list:123')]:
            with self.subTest(kind=kind, key=key):
                parse_id = bridge.parse_add(kind, key, '标题', '测试', '', '', '')
                if key != 'list:123':
                    self.history.add_record(key, '标题', '测试', '', '', '同名', 'content://media/1', 20)
                self.assertEqual(json.loads(bridge.saved_for_parse(parse_id)), [])

    def test_extracts_real_cover_ignoring_invalid_candidates(self):
        self.assertEqual(bridge._cover_url(dict(thumbnail='file:///test', thumbnails=[
            None, {'url': '//example.org/a?x=1&amp;y=3'}, {}])), 'https://example.org/a?x=1&y=3')
        self.assertEqual(bridge._cover_url(dict(images=[{'src': 'http://example.org/image.jpg'}])),
                         'https://example.org/image.jpg')
        self.assertEqual(bridge._cover_url(dict(thumbnail={'url': '/local'}, poster='content://local')), '')

    def test_types_and_album_index_cleanup(self):
        self.put(0, tag='离线图文', platform='微信公众号')
        self.put(1, tag='全部素材', platform='豆包', count=3)
        self.put(2, tag='图文', platform='小红书', count=2)
        self.put(3, tag='FLAC 无损')
        self.put(4)
        self.assertEqual(set(json.loads(bridge.library_page())['types']), {'视频', '文章', '图文', 'AI 生图', '音频'})
        self.assertEqual(json.loads(bridge.library_page(label='图文'))['rows'][0]['platform'], '小红书')
        self.assertEqual(json.loads(bridge.library_page(label='文章', platform='豆包'))['rows'], [])
        old = json.loads(bridge.history_clear())
        self.assertIn('content://media/1', old)
        self.assertEqual(json.loads(bridge.library_page())['total'], 0)

    def test_trim_does_not_evict_queued_or_recent_entries(self):
        original = {str(i): ('item', i) for i in range(500)}
        with patch.object(bridge, '_infos', original.copy()), patch.object(bridge, '_cols', original.copy()):
            bridge.trim_cache(json.dumps(['0', '1', '87']))
            for table in bridge._infos, bridge._cols:
                self.assertEqual(len(table), 33)
                self.assertEqual(table['0'], original['0'])
                self.assertIn('499', table)


class AppUpdateTests(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.payload = b"APK" * 200_000
        name = f"{PRODUCT}-2.13.0-android.apk"
        tag = "v2.13.0"
        data = {"tag_name": tag, "html_url": f"{GITHUB_URL}/releases/tag/{tag}", "assets": [{
            "name": name, "size": len(self.payload), "digest": "sha256:" + hashlib.sha256(self.payload).hexdigest(),
            "browser_download_url": f"{GITHUB_URL}/releases/download/{tag}/{name}",
        }]}
        self.enterContext(patch.object(app_update, "APP_VERSION", "2.12.1"))
        self.release = app_update.parse_release(data, "android", current="2.12.1")
        self.opener = self.enterContext(patch.object(app_update, "_opener"))
        self.progress_log = []
        self.cancel_after_callback = False

    def progress(self, percent):
        self.progress_log.append(percent)

    def cancelled(self):
        return self.cancel_after_callback and bool(self.progress_log)

    def prepare(self, payload, **fields):
        response = io.BytesIO(payload)
        response.headers = {"Content-Length": str(len(payload))}
        response.status = 200
        self.opener.return_value.open.return_value = response
        return json.loads(bridge.prepare_app_update(json.dumps(self.release | fields), self.folder, self))

    def test_verified_apk_cache_and_progress(self):
        result = self.prepare(self.payload)
        self.assertTrue(result["ok"], result)
        self.assertEqual(Path(result["path"]).read_bytes(), self.payload)
        self.assertTrue(0 < self.progress_log[0] < 100)
        self.assertEqual(self.progress_log[-1], 100)
        self.assertEqual(self.prepare(b""), result)
        self.opener.return_value.open.assert_called_once()

    def test_cancel_and_integrity_errors_leave_no_partial_apk(self):
        self.assertFalse(self.prepare(self.payload, page="https://example.org")["ok"])
        self.opener.assert_not_called()
        for bad in (self.payload[:-1], self.payload[::-1]):
            self.assertFalse(self.prepare(bad)["ok"])
            self.assertEqual(list(Path(self.folder).iterdir()), [])
        self.progress_log.clear()
        self.cancel_after_callback = True
        self.assertEqual(self.prepare(self.payload), {"ok": False, "error": "已取消"})
        self.assertTrue(0 < self.progress_log[-1] < 100)
        self.assertEqual(list(Path(self.folder).iterdir()), [])


if __name__ == '__main__':
    unittest.main()
