"""Regression coverage for shared records, desktop readers, exports and update routing."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from app import APP_VERSION, GITHUB_URL, PRODUCT, app_update
from app.history import History, PAN
from app.library_query import by_uri, page
from app.local_media import catalog, clip_args, export_copy, MAX_TEXT, read_text


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.history = History(':memory:')
        self.addCleanup(self.history.conn.close)

    def record(self, key, filename='shared.mp4', platform='B站', **kwargs):
        return self.history.add_record(str(key), '作品', platform, '作者', '', '', filename, 123, **kwargs)

    def test_paging_and_caption_identity(self):
        with patch('app.history.time.time', return_value=30):
            ids = [self.record(i, caption=f'画面{i} ' + '片段' * 8192) for i in range(53)]
        first = page(self.history, desktop=True)
        second = page(self.history, offset=48, desktop=True)
        self.assertEqual(first['total'], 53)
        self.assertEqual(len(first['rows']), 48)
        self.assertEqual([r['id'] for r in first['rows'] + second['rows']], ids[::-1])
        self.assertNotIn('caption', first['rows'][0])
        self.assertTrue(by_uri(self.history, 'shared.mp4', ids[2])[0]['caption'].startswith('画面2 '))
        self.assertFalse(by_uri(self.history, 'other.mp4', ids[2]))

    def test_filter_is_local_and_literal(self):
        self.record('a', 'pic.JPEG', '豆包', caption='原始_%')
        self.record('b', '连拍', '小红书', count=2, caption='原始123')
        self.record('c', 'zip', '百度网盘', kind=PAN)
        self.record('d', 'index.html', '微信公众号')
        self.record('e', 'song.FLAC')
        self.record('f', '字幕.SRT')
        with patch('os.stat', side_effect=AssertionError('should not query disks')):
            all_items = page(self.history, desktop=True)
            one = page(self.history, '_%', '豆包', 'AI 生图', desktop=True)
        self.assertEqual(all_items['total'], 5)
        self.assertEqual(set(all_items['types']), {'图文', 'AI 生图', '文章', '文本', '音频'})
        self.assertEqual(one['total'], 1)
        self.assertEqual(one['rows'][0]['filepath'], 'pic.JPEG')
        self.assertEqual(page(self.history, '_%', desktop=True)['total'], 1)


class MaterialTest(unittest.TestCase):
    def test_http_failure_closes_body_and_preserves_status_for_retry(self):
        from app.core import ydl_opener
        from app.fastdl import _http_code
        from yt_dlp.networking.exceptions import HTTPError
        response = Mock(status=503, reason='Unavailable')
        err = HTTPError(response)
        ydl = Mock()
        ydl.urlopen.side_effect = err
        with self.assertRaises(HTTPError) as failed:
            ydl_opener(ydl)('https://example.invalid/sample', {})
        response.close.assert_called_once_with()
        self.assertIs(failed.exception, err)
        self.assertEqual(_http_code(err), 503)

    def setUp(self):
        store = tempfile.TemporaryDirectory()
        self.addCleanup(store.cleanup)
        self.root = Path(store.name).resolve()
        self.folder = self.root / '离线目录'
        self.folder.mkdir()

    def test_pairs_and_natural_order(self):
        for name in ('10.jpg', '2.png', '2.mp4', '2_clean.png', 'metadata.json', '11.txt'):
            (self.folder / name).touch()
        items = catalog(self.folder).items
        self.assertEqual([i.path.name for i in items], ['2.png', '10.jpg', '11.txt'])
        self.assertEqual(items[0].live.name, '2.mp4')
        self.assertEqual(items[0].clean.name, '2_clean.png')

    def test_article_is_local_and_keeps_order(self):
        (self.root / 'outside.jpg').touch()
        (self.folder / 'a b.mp4').touch()
        index = self.folder / 'index.html'
        index.write_text('<main><p>甲</p><script>无效</script><img src="%2e%2e/outside.jpg">'
                         '<video><source src="https://example.invalid/b.mp4"><source src="a%20b.mp4"></video>'
                         '<img src="file:///outside.jpg"><p>乙</p></main>', encoding='utf8')
        doc = catalog(index)
        self.assertEqual(doc.source, index)
        self.assertEqual([i.kind for i in doc.items], ['文字', '文字', '视频', '文字', '文字'])
        self.assertEqual(doc.items[2].path, self.folder / 'a b.mp4')
        self.assertNotIn('无效', doc.caption)
        self.assertEqual(doc.caption.count('缺少'), 2)
        self.assertEqual(catalog(self.folder).source, self.folder)

    def test_index_exports_only_declared_archive_files(self):
        index = self.folder / 'index.html'
        index.write_text('<main><video src="article-assets/v.mp4"></video></main>', encoding='utf8')
        (self.folder / 'article.md').write_text('视频', encoding='utf8')
        media = self.folder / 'article-assets'
        (media / 'original').mkdir(parents=True)
        files = ['v.mp4', 'original/v.ts', 'original/v.aac', 'extra.mp3']
        for name in files:
            (media / name).write_bytes(name.encode('ascii'))
        (self.folder / 'private.txt').write_text('unrelated', encoding='utf8')
        asset = dict(type='video', status='saved', path='article-assets/v.mp4',
                     original='article-assets/original/v.ts', original_audio='article-assets/original/v.aac')
        manifest = self.folder / 'manifest.json'
        manifest.write_text(json.dumps(dict(version=1, assets=[asset])), encoding='utf8')
        doc = catalog(index)
        self.assertEqual(doc.source, self.folder)
        self.assertEqual(catalog(self.folder).members, doc.members)
        out = self.root / 'destination'
        out.mkdir()
        dest = export_copy(doc.source, out, members=doc.members)
        self.assertEqual(catalog(dest).items[0].path, dest / 'article-assets/v.mp4')
        self.assertFalse((dest / 'private.txt').exists())
        self.assertFalse((dest / 'article-assets/extra.mp3').exists())
        self.assertEqual(len(doc.members), 6)
        for name in doc.members:
            self.assertEqual((dest / name).read_bytes(), (self.folder / name).read_bytes())
        asset['path'] = 'article-assets/../private.txt'
        manifest.write_text(json.dumps(dict(version=1, assets=[asset])), encoding='utf8')
        self.assertEqual(catalog(index).source, index)

    def test_failed_bundle_export_never_publishes_partial_files(self):
        (self.folder / 'index.html').touch()
        out = self.root / 'target'
        out.mkdir()
        for missing in ('missing.mp4', '../private.txt'):
            with self.assertRaises((OSError, ValueError)):
                export_copy(self.folder, out, members=(Path('index.html'), Path(missing)))
            self.assertFalse(list(out.iterdir()))

    def test_export_preserves_original_and_cleans_failed_copy(self):
        (self.folder / '正文.txt').write_bytes(b'abc')
        target = self.root / 'output'
        target.mkdir()
        with self.assertRaises(ValueError):
            export_copy(self.folder, self.folder)
        with patch('app.local_media.shutil.copytree', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                export_copy(self.folder, target)
        self.assertFalse(list(target.iterdir()))
        dest = export_copy(self.folder, target)
        self.assertEqual((dest / '正文.txt').read_bytes(), b'abc')
        with self.assertRaises(FileExistsError):
            export_copy(self.folder, target)
        self.assertTrue(self.folder.exists())

    def test_size_missing_and_unknown(self):
        note = self.folder / 'x.md'
        note.write_bytes(b'x' * (MAX_TEXT + 7))
        self.assertIn('仅预览', read_text(note))
        note.rename(self.folder / 'index.html')
        with self.assertRaises(ValueError):
            catalog(self.folder)
        with self.assertRaises(FileNotFoundError):
            catalog(note)
        unknown = self.folder / 'raw.unknown'
        unknown.write_bytes(b'1234')
        self.assertIn('4 字节', catalog(unknown).items[0].text)

    def test_cut_maps_real_video(self):
        with self.assertRaises(ValueError):
            clip_args('source', 'dest', 5000, 1000)
        args = clip_args('source', 'dest', 1250, 3250)
        self.assertEqual(args[args.index('-t') + 1], '2.000')
        self.assertIn('0:V:0', args)
        self.assertIn('0:a:0', clip_args('source', 'dest', 100, 4500, True))


class ReleaseTest(unittest.TestCase):
    def test_dual_update_preview(self):
        tag = 'v' + APP_VERSION
        body = (Path(__file__).resolve().parents[1] / '发布说明' / (APP_VERSION + '.md')).read_text('utf8')
        assets = []
        for suffix in ('android-debug.apk', 'windows.zip', 'windows-setup.exe', 'android.apk'):
            name = f'{PRODUCT}-{APP_VERSION}-{suffix}'
            assets.append(dict(name=name, digest='sha256:' + hashlib.sha256(name.encode()).hexdigest(),
                               browser_download_url=f'{GITHUB_URL}/releases/download/{tag}/{name}'))
        release = dict(tag_name=tag, html_url=f'{GITHUB_URL}/releases/tag/{tag}', body=body, assets=assets)
        for platform, expected in (('windows', 'windows-setup.exe'), ('android', 'android.apk')):
            groups = app_update.parse_notes(body, platform)
            self.assertEqual([g['title'] for g in groups], list(app_update.GROUPS))
            picked = app_update.parse_release(release, platform, current='0.0.0')
            self.assertEqual(picked['name'], f'{PRODUCT}-{APP_VERSION}-{expected}')
            self.assertFalse(app_update.parse_release(release, platform, current=APP_VERSION))
        release['assets'] = assets[:1]
        self.assertFalse(app_update.parse_release(release, 'android', current='0.0.0'))
