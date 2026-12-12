"""离线回归。所有缓存写入临时目录，不触及用户数据。"""
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

with tempfile.TemporaryDirectory() as data, patch.dict(os.environ, APPDATA=data):
    from app import APP_ID, APP_NAME, GITHUB_URL, PRODUCT, app_update, core_update as cu, runtime_update as rt


class ReleaseContract(unittest.TestCase):
    def test_identity(self):
        installer = (ROOT / 'installer.iss').read_text('utf-8-sig')
        self.assertIn(f'AppUpdatesURL={GITHUB_URL}/releases', installer)
        self.assertIn(f'#define AppUserModelID "{APP_ID}"', installer)
        self.assertIn(f'#define AppExe "{PRODUCT}.exe"', installer)
        self.assertIn(f'#define AppName "{APP_NAME}"', installer)
        self.assertIn(f'name={PRODUCT!r}', (ROOT / 'build.spec').read_text('utf-8'))
        self.assertEqual(app_update._API, 'https://api.github.com/repos/ynrlabsjwmsioakehdka-sketch/link-downloader/releases/latest')
        self.assertEqual(rt._API, 'https://api.github.com/repos/denoland/deno/releases/latest')

    def test_gradle_pins(self):
        gradle = (ROOT / 'android/app/build.gradle.kts').read_text('utf-8')
        requirements = (ROOT / 'requirements.txt').read_text('utf-8')
        for package, variable in (('yt-dlp[', 'ytDlpVersion'), ('yt-dlp-ejs', 'ytDlpEjsVersion')):
            version = next(line.split('==')[1] for line in requirements.splitlines() if line.startswith(package))
            self.assertIn(f'val {variable} = "{version}"', gradle)
        self.assertIn('versionName = brandValue("APP_VERSION")', gradle)

    def test_reject_redirect(self):
        with patch.object(app_update, '_opener') as op:
            op().open().__enter__().geturl.return_value = 'https://example.org/releases/latest'
            with self.assertRaises(RuntimeError):
                app_update.check('windows')


class Override(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.active = self.folder / 'core'
        self.pending = self.folder / 'core.next'
        self.previous = self.folder / 'core.previous'
        p = patch.multiple(cu, OVERRIDE_DIR=str(self.active), PENDING_DIR=str(self.pending),
                           RESET_MARK=str(self.folder / 'core.reset'), bundled_version=lambda: '2026.12.06',
                           _verify_result=None, _startup_notice='')
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(cu._remove_finder)
        modules = patch.dict(sys.modules)
        modules.start()
        self.addCleanup(modules.stop)
        for package in cu._PACKAGES:
            sys.modules.pop(package, None)

    def make(self, root, version='2027.1.1'):
        for name in ('yt_dlp', 'yt_dlp_ejs'):
            pkg = root / name
            pkg.mkdir(parents=True)
            (pkg / '__init__.py').write_text('TEST = True', encoding='utf-8')
        (root / 'yt_dlp/version.py').write_text(f'__version__ = {version!r}', encoding='utf-8')
        cu._write_manifest(root, {'yt-dlp': version, 'yt-dlp-ejs': '1.0.0'})

    def test_activate_then_reset_on_next_launch(self):
        self.make(self.pending)
        self.assertTrue(cu.install_override())
        self.assertTrue(cu.verify_override())
        self.assertEqual(cu.override_version(), '2027.1.1')
        cu.reset_frozen()
        self.assertTrue(self.active.is_dir())
        cu._remove_finder()
        self.assertFalse(cu.install_override())
        self.assertFalse(self.active.exists())

    def test_corrupt_pending_keeps_good_local_version(self):
        self.make(self.active)
        self.make(self.pending, '2027.1.5')
        (self.pending / 'yt_dlp_ejs/__init__.py').write_text('changed', encoding='utf-8')
        self.assertTrue(cu.install_override())
        self.assertEqual(cu.override_version(), '2027.1.1')
        self.assertFalse(self.pending.exists())

    def test_failed_promotion_preserves_active_and_pending_for_retry(self):
        self.make(self.active)
        self.make(self.pending, '2027.1.2')
        replace = os.replace

        def locked(src, dst):
            if Path(src) == self.pending:
                raise PermissionError('temporary file lock')
            replace(src, dst)

        with patch.object(cu.os, 'replace', side_effect=locked):
            self.assertTrue(cu.install_override())
            self.assertEqual(cu.current_version(), '2027.1.1')
            self.assertEqual(cu.pending_version(), '2027.1.2')
            self.assertFalse(self.previous.exists())
        cu._remove_finder()
        self.assertTrue(cu.install_override())
        self.assertEqual(cu.current_version(), '2027.1.2')
        self.assertFalse(self.pending.exists())
        self.assertFalse(self.previous.exists())

    def test_locked_active_is_not_deleted(self):
        self.make(self.active)
        self.make(self.pending, '2027.1.2')
        with patch.object(cu.os, 'replace', side_effect=PermissionError('locked')):
            self.assertTrue(cu.install_override())
        self.assertEqual(cu.current_version(), '2027.1.1')
        self.assertEqual(cu.pending_version(), '2027.1.2')

    def test_rollback_itself_blocked_then_recovers(self):
        self.make(self.active)
        self.make(self.pending, '2027.1.2')
        replace = os.replace

        def locked(src, dst):
            if Path(dst) == self.active:
                raise PermissionError('temporarily locked destination')
            replace(src, dst)

        with patch.object(cu.os, 'replace', side_effect=locked):
            self.assertFalse(cu.install_override())
            self.assertFalse(cu.verify_override())
            self.assertEqual(cu._validate(self.previous)[0], '2027.1.1')
            self.assertEqual(cu.pending_version(), '2027.1.2')
        self.assertTrue(cu.install_override())
        self.assertEqual(cu.current_version(), '2027.1.2')
        self.assertFalse(self.previous.exists())

    def test_recover_after_crash_before_pending_rename(self):
        self.make(self.previous)
        self.make(self.pending, '2027.1.2')
        (self.pending / 'yt_dlp_ejs/__init__.py').unlink()
        self.assertTrue(cu.install_override())
        self.assertEqual(cu.current_version(), '2027.1.1')
        self.assertFalse(self.previous.exists())

    def test_recover_after_crash_before_backup_cleanup(self):
        self.make(self.previous)
        self.make(self.active, '2027.1.2')
        self.assertTrue(cu.install_override())
        self.assertEqual(cu.current_version(), '2027.1.2')
        self.assertFalse(self.previous.exists())

    def test_recover_corrupt_active_from_valid_backup(self):
        self.make(self.previous)
        self.make(self.active, '2027.1.2')
        (self.active / 'versions.json').write_text('{}', 'utf-8')
        self.assertTrue(cu.install_override())
        self.assertEqual(cu.current_version(), '2027.1.1')

    def test_pending_backup_recovers_and_reset_clears_all(self):
        pending_backup = self.folder / 'core.next.previous'
        self.make(pending_backup)
        self.assertTrue(cu.install_override())
        self.assertEqual(cu.current_version(), '2027.1.1')
        cu._remove_finder()
        self.make(pending_backup)
        self.make(self.previous)
        cu.reset_frozen()
        self.assertFalse(cu.install_override())
        self.assertFalse(list(self.folder.iterdir()))

    def test_manifest_required(self):
        self.make(self.active)
        (self.active / 'versions.json').write_text('{}', encoding='utf-8')
        self.assertFalse(cu.install_override())
        self.assertFalse(cu.verify_override())

    def test_old_removed(self):
        self.make(self.active, '2026.12.6')
        self.assertFalse(cu.install_override())
        self.assertFalse(self.active.exists())

    def test_file_rechecked_when_loaded(self):
        self.make(self.pending)
        self.assertTrue(cu.install_override())
        spec = sys.meta_path[0].find_spec('yt_dlp')
        (self.active / 'yt_dlp/__init__.py').write_text('changed', encoding='utf-8')
        with self.assertRaises(ImportError):
            spec.loader.get_code('yt_dlp')

    def test_update_lock(self):
        with cu._update_lock:
            for fn in (cu.reset_frozen, cu.update_frozen):
                with self.assertRaises(RuntimeError):
                    fn()

    def test_dependency_conflict(self):
        self.assertTrue(cu.dep_conflicts(['requests>=3.0'], lambda name: '2.34.2'))
        self.assertFalse(cu.dep_conflicts(['requests<3'], lambda name: '2.34.2'))
        with self.assertRaises(cu.NeedsNewApp):
            cu._release_of({'info': {'version': '2099.1.1', 'requires_python': '>=99'}, 'urls': []})

    def test_missing_ejs(self):
        with patch.object(cu, '_pypi_release', return_value=('2027.1.1', [], 'wheel', 'digest')), \
             patch.object(cu, 'current_version', return_value='2026.12.6'):
            with self.assertRaises(cu.NeedsNewApp):
                cu.update_frozen()

    def test_package_source_and_paths(self):
        with self.assertRaises(RuntimeError):
            cu._download('https://example.org/fake.whl', 'a' * 64, self.folder / 'test')
        for name in ('yt_dlp/../file', 'yt_dlp/test.pyd'):
            wheel = io.BytesIO()
            with zipfile.ZipFile(wheel, 'w') as z:
                z.writestr('yt_dlp/__init__.py', '')
                z.writestr(name, '')
            with self.assertRaises(ValueError):
                cu._extract(wheel, 'yt_dlp', self.folder)

    def test_deno_first_install_no_reentrant_lock(self):
        result = []
        with patch.object(rt, 'deno_path', side_effect=[None, None, 'deno.exe']), \
             patch.object(rt, 'latest', return_value=('1.0', 'url', 'hash', 1)), \
             patch.object(rt, '_install') as install, patch.object(rt, '_install_lock', threading.Lock()):
            thread = threading.Thread(target=lambda: result.append(rt.ensure()), daemon=True)
            thread.start()
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(result, ['deno.exe'])
            install.assert_called_once()

    def test_deno_integrity(self):
        exe = self.folder / 'deno.exe'
        exe.write_bytes(b'test')
        with patch.multiple(rt, DENO=str(exe), RUNTIME_DIR=str(self.folder),
                            META=str(self.folder / 'runtime.json'), _verified=None):
            rt._save_meta({'deno': {'sha256': hashlib.sha256(b'test').hexdigest()}})
            self.assertEqual(rt.deno_path(), str(exe))
            exe.write_bytes(b'corrupt')
            self.assertIsNone(rt.deno_path())
            self.assertFalse(exe.exists())


if __name__ == '__main__':
    unittest.main()
