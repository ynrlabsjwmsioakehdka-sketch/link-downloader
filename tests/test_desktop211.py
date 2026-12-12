import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.history import History
from app.local_media import desktop_kind


class NavigationTest(unittest.TestCase):
    def test_update_limits_are_not_reported_as_current(self):
        import io
        from urllib.error import HTTPError
        from app import app_update
        for platform in ('android', 'windows'):
            body = io.BytesIO(b'limited')
            err = HTTPError(app_update._API, 403, 'Forbidden', {'X-RateLimit-Remaining': '0'}, body)
            with patch.object(app_update, '_opener') as opener:
                opener.return_value.open.side_effect = err
                with self.assertRaisesRegex(RuntimeError, '限额'):
                    app_update.check(platform)
                self.assertTrue(body.closed)

    def test_paged_queries_never_collide(self):
        db = History(':memory:')
        self.addCleanup(db.conn.close)
        with patch('app.history.time.time', return_value=10):
            for i in range(55):
                key = str(i)
                db.add_parse('video', key, key, '微信公众号', '', '')
                db.add_record(key, key, '微信公众号', '', '', '离线图文', 'x.html', 5)
        for query in [db.recent, db.parses]:
            records = [r['id'] for off in (0, 24, 48) for r in query(limit=24, offset=off)]
            self.assertEqual(len(set(records)), 55)
            self.assertEqual(records, sorted(records, reverse=True))
            self.assertEqual(query(offset=99), [])

    def test_recognize_articles_even_with_mp4_named_folder(self):
        self.assertEqual(desktop_kind('收藏.mp4', '微信公众号', '离线图文包', 0), '文章')

    def test_work_links_only(self):
        from app.quick_receive import quick_links
        self.assertFalse(quick_links('https://mp.weixin.qq.com.other.test/s/abcdefghi https://127.0.0.1'))
        self.assertFalse(quick_links('https://www.youtube.com/playlist?list=abc'))
        self.assertEqual(len(quick_links('https://weixin.qq.com/sph/ApY8h3x7Vx '
                                         'https://channels.weixin.qq.com/finder-preview/pages/feed?id=abc')), 2)
        self.assertEqual(quick_links('BV1GJ411x7h7 https://www.bilibili.com/video/BV1GJ411x7h7/?share_source=foo'),
                         ['https://www.bilibili.com/video/BV1GJ411x7h7'])

    def test_merge_text_does_not_reindex_videos(self):
        from app.reader import _paragraph_runs
        from app.local_media import Item
        items = [Item('文字', text=str(i)) for i in range(24)]
        items.insert(15, Item('视频', Path('film.mp4')))
        data = list(_paragraph_runs(items))
        self.assertIn((15, items[15]), data)
        self.assertEqual(len(data), 6)
        self.assertEqual(data[0][1].text, '0\n\n1\n\n2\n\n3\n\n4')

    def test_disk_thumbnail_and_invalidation(self):
        from app.local_covers import thumbnail, _trim
        from PySide6.QtGui import QImage
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'media.jpg'
            folder = Path(d) / 'cache'
            image = QImage(1280, 720, QImage.Format_RGB32)
            image.fill(0xff22aaff)
            self.assertTrue(image.save(str(p)))
            self.assertEqual(thumbnail(p, 192, 1, folder).width(), 192)
            with patch('app.local_covers.picture', side_effect=AssertionError('disk miss')):
                self.assertEqual(thumbnail(p, 192, 1, folder).width(), 192)
            image.fill(0xff553344)
            self.assertTrue(image.save(str(p)))
            os.utime(p, (10000, 10000))
            self.assertLess(thumbnail(p, 192, 1, folder).pixelColor(1, 1).blue(), 140)
            with patch('app.local_covers.MAX_ENTRIES', 1):
                _trim(folder, force=True)
            self.assertEqual(len(list(folder.glob('*.jpg'))), 1)

    def test_drag_copy_uses_file_urls(self):
        from app.drag_files import local_mime
        path = os.path.abspath('作品 1 #.mp4')
        self.assertEqual(Path(local_mime(path).urls()[0].toLocalFile()), Path(path))
        self.assertIsNone(local_mime('https://www.example.com/x'))
        self.assertIsNone(local_mime('relative.mov'))
        self.assertIsNone(local_mime('//network/mount/file.png'))
