"""Smoke check the local Debug APK or a verified production APK supplied by --apk.

Use CPython 3.13 on the build machine. Only the two packaged Python archives
are added to a clean interpreter. No user profile, key store or device is used.
Offline unless --video-url or --online-from is provided. Only use trusted builds.
"""
import argparse
import hashlib
import json
import marshal
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
APK = ROOT / 'android/app/build/outputs/apk/debug/app-debug.apk'
PROBE = r"""
import json
import os
import sys
import zipfile
from importlib.metadata import version
sys.path[:0] = ['app.imy', 'requirements-common.imy']
import android_bridge as bridge
import local_reader
from app.history import History
from app import _bundled, APP_VERSION
from ms_vendor.platform_adapters import build_default_registry
from ms_vendor.platform_adapters import wechat_video
from yt_dlp.version import __version__
assert tuple(map(int, __version__.split('.'))) == tuple(map(int, _bundled.YTDLP.split('.')))
assert version('yt-dlp-ejs') == _bundled.YTDLP_EJS
registry = build_default_registry()
ids = ['douyin','bilibili','xiaohongshu','doubao','wechat','channels']
assert [registry.get(p).platform_id for p in ids] == ids
bridge._history = History(':memory:')
bridge._history.add_record('test', 'A', '小红书', '', '', '图文', 'content://media/photo', 0, count=3, caption='caption')
row, = json.loads(bridge.library_page('caption'))['rows']
assert row['label'] == '图文' and 'caption' not in row
assert json.loads(bridge.library_item(row['filepath']))[0]['caption'] == 'caption'
# A parse from the same work opens its exact download, even with duplicate display titles.
parse_id = bridge.parse_add('video', 'test', 'A', '小红书', '', '', '')
bridge._history.add_record('other', 'A', '小红书', '', '', '图文', 'content://media/other', 0)
saved, = json.loads(bridge.saved_for_parse(parse_id))
assert saved['id'] == row['id'] and saved['filepath'] == row['filepath'] and 'caption' not in saved
bridge._history.conn.close()
with zipfile.ZipFile('sample.zip', 'w') as book:
    book.writestr('index.html', '<main><video><source src="v.mp4"></video></main>')
    book.writestr('v.mp4', b'check offset')
with open('sample.zip', 'rb') as book:
    video, = json.loads(local_reader.catalog(book.fileno()))['rows']
    book.seek(video['offset'])
    assert book.read(video['size']) == b'check offset'
result = dict(version=APP_VERSION, python=sys.version.split()[0], core=__version__,
              ejs=_bundled.YTDLP_EJS, adapters=ids, history='ok', saved_for_parse='ok', zip_slice='ok')
args = json.load(sys.stdin)
if args.get('online_from'):
    old = json.loads(bridge.app_check(args['online_from']))
    here = json.loads(bridge.app_check(APP_VERSION))
    assert old['ok'] and old['version'] == APP_VERSION, old.get('error', 'wrong version')
    assert old['name'].endswith('-android.apk') and old['digest'] and old['sections']
    assert here['ok'] and not here['version'], here.get('error', 'unexpected update')
    result['online'] = dict(previous=args['online_from'], name=old['name'], digest=old['digest'],
                            same_version_suppressed=True)
if args['urls']:
    import runpy
    from pathlib import Path
    # Reuse the same FFmpeg check as the source-tree tests. The standalone
    # script adds the source tree to sys.path. Remove it before loading core.
    paths = sys.path[:]
    check = runpy.run_path(args['probe'])['check']
    sys.path[:] = paths
    bridge.init(os.getcwd(), os.getcwd())
    assert bridge.__file__.startswith('app.imy') and bridge._core.__file__.startswith('app.imy')
    result['videos'] = []
    for i, url in enumerate(args['urls']):
        try:
            item = check(bridge, url, Path.cwd() / str(i), args['ffmpeg'])
        except Exception as exc:
            item = {'status': type(exc).__name__}
        result['videos'].append(item)
    bridge._history.conn.close()
heavy = {'PySide6', 'PyQt6', 'PyQt5', 'cv2', 'torch', 'numpy', 'PIL', 'playwright', 'tensorflow', 'onnxruntime'}
assert not (heavy & {name.partition('.')[0] for name in sys.modules})
result['desktop_imports'] = 0
print(json.dumps(result))
"""


def compare_code(archive):
    """Catch a stale app.imy, including edits which preserve source length."""
    checked = 0
    for name in archive.namelist():
        if not name.endswith('.pyc') or name == 'app/_bundled.pyc':
            continue
        parent = ROOT if '/' in name else ROOT / 'android/app/src/main/python'
        source = (parent / name[:-1]).read_bytes()
        pyc = archive.read(name)
        code = marshal.loads(pyc[16:])
        if compile(source, code.co_filename, 'exec', dont_inherit=True) != code:
            raise SystemExit('Rebuild app: ' + name + ' differs from the current source.')
        checked += 1
    return checked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apk', type=Path, default=APK)
    parser.add_argument('--online-from', help='Check the live Release from this older version and from the APK version')
    parser.add_argument('--video-url', action='append', default=[])
    parser.add_argument('--ffmpeg', type=Path, default=ROOT / 'ffmpeg/ffmpeg.exe')
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 13):
        raise SystemExit("Run with the Android build's CPython 3.13 interpreter.")
    with TemporaryDirectory() as folder, ZipFile(args.apk) as apk:
        required = ('AndroidManifest.xml', 'classes.dex', 'lib/arm64-v8a/libpanengine.so',
                    'lib/arm64-v8a/libpython3.13.so')
        for name in required:
            assert apk.getinfo(name).file_size, name
        # AAPT shortens production resource paths. Verify actual font content.
        fonts = {hashlib.sha256(apk.read(n)).digest() for n in apk.namelist()
                 if n.startswith('res/') and n.endswith('.ttf')}
        reference = ROOT / 'android/app/src/main/res/font'
        assert (reference / 'vdsans_regular.ttf').is_file()
        for path in reference.glob('*.ttf'):
            assert hashlib.sha256(path.read_bytes()).digest() in fonts, path.name
        for part in ('app.imy', 'requirements-common.imy'):
            (Path(folder) / part).write_bytes(apk.read('assets/chaquopy/' + part))
        deny = {'PySide6', 'PyQt6', 'PyQt5', 'cv2', 'torch', 'numpy', 'PIL', 'playwright', 'tensorflow', 'onnxruntime',
                'extension', 'keys', 'app/gui', 'app/viewer', 'app/extension_host', 'app/widgets',
                'app/desktop_jobs', 'app/drag_files', 'app/quick_receive', 'app/local_media',
                'app/local_covers', 'app/reader', 'app/library', 'app/playback'}
        for part in apk.namelist():
            if not part.startswith('assets/chaquopy/') or not part.endswith('.imy'):
                continue
            if not part.split('/')[-1].startswith(('app.', 'requirements-')):
                continue
            from io import BytesIO
            with ZipFile(BytesIO(apk.read(part))) as archive:
                for entry in archive.namelist():
                    module = entry.split('.')[0]
                    assert not any(module == name or module.startswith(name + '/') for name in deny), entry
        with ZipFile(Path(folder) / 'app.imy') as archive:
            count = compare_code(archive)
        env = dict(os.environ)
        for var in ('APPDATA', 'LOCALAPPDATA', 'USERPROFILE', 'HOME'):
            env[var] = folder
        data = dict(online_from=args.online_from, urls=args.video_url, probe=str(ROOT / 'tools/verify_phone_streams.py'),
                    ffmpeg=str(args.ffmpeg.resolve()))
        out = subprocess.check_output([sys.executable, '-I', '-S', '-c', PROBE], cwd=folder, env=env,
                                      input=json.dumps(data).encode('ascii'), timeout=60 + 420 * len(args.video_url))
        report = json.loads(out)
        report['code_matches'] = count
    with args.apk.open('rb') as file:
        report.update(sha256=hashlib.file_digest(file, 'sha256').hexdigest(), bytes=args.apk.stat().st_size)
    print(json.dumps(report, indent=2))
    if any(item['status'] != 'ok' for item in report.get('videos', [])):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
