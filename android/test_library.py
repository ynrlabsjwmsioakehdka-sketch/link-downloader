"""CPU-only tests of the actual Android Python bridge and SQLite history."""
import json
import unittest
from unittest.mock import patch

from android.app.src.main.python import android_bridge as bridge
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


if __name__ == '__main__':
    unittest.main()
