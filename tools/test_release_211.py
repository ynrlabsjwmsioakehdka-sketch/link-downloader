"""Release verification without publishing. Optional disposable signer exercise via WX_TEST_SDK."""
import copy
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import APP_VERSION, REPO, GITHUB_URL
from tools import check_release as cr
from tools import release_contract as rc


class Contract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def assembled(self, without_android=False):
        for target in cr.SUFFIXES:
            if target == 'android' and without_android:
                continue
            paths = cr.artifacts(self.root, target)
            for p in paths:
                p.write_bytes(os.urandom(30))
            hashes = {p.name: cr.sha256(p) for p in paths}
            cr.preview(hashes, [target])
            (self.root / cr.manifest_name(target)).write_text(cr.checksum_text(hashes), encoding='utf-8', newline='\n')
        with patch('builtins.print'):
            result = rc.combine(self.root, write=True, without_android=without_android)
        return {
            'tag_name': rc.TAG, 'draft': False, 'prerelease': False, 'body': rc.published_notes(without_android),
            'html_url': f'{GITHUB_URL}/releases/tag/{rc.TAG}',
            'assets': [{'name': name, 'state': 'uploaded', 'size': (self.root / name).stat().st_size,
                        'browser_download_url': f'{GITHUB_URL}/releases/download/{rc.TAG}/{name}',
                        'digest': 'sha256:' + value} for name, value in result.items()]}

    def test_identity_and_notes(self):
        rc.guard(REPO, rc.TAG)
        for tag in (APP_VERSION, rc.TAG + '-rc1', 'v123.0.0', 'v02.11.0'):
            with self.assertRaises(ValueError):
                rc.guard(REPO, tag)
        with self.assertRaises(ValueError):
            rc.guard('other/repo', rc.TAG)

    def test_no_downgrade(self):
        data = {'tag_name': 'v0.0.1', 'html_url': f'{GITHUB_URL}/releases/tag/v0.0.1'}
        rc.check_advance(data)
        for tag in ('v999.0.0', rc.TAG, 'v0.0.1-alpha'):
            with self.assertRaises(ValueError):
                rc.check_advance({'tag_name': tag, 'html_url': f'{GITHUB_URL}/releases/tag/{tag}'})

    def test_per_target_hashes(self):
        self.assembled()
        path = cr.artifacts(self.root, 'windows')[1]
        path.write_bytes(b'changed during upload')
        with self.assertRaises(ValueError):
            rc.combine(self.root)

    def test_public_and_draft(self):
        data = self.assembled()
        with patch('builtins.print'):
            rc.verify_remote(data, self.root, draft=False)
            data['draft'] = True
            rc.verify_remote(data, self.root, draft=True)
        with self.assertRaises(ValueError):
            rc.verify_remote(data, self.root, draft=False)

    def test_upload_corruption_and_extra_assets(self):
        source = self.assembled()
        for field, invalid in (('state', 'starter'), ('digest', 'sha256:' + '0' * 64), ('size', 20),
                               ('browser_download_url', 'https://example.invalid/other')):
            data = copy.deepcopy(source)
            data['assets'][1][field] = invalid
            with self.assertRaises(ValueError):
                rc.verify_remote(data, self.root, draft=False)
        for assets in (source['assets'][:-1], source['assets'] + [source['assets'][0]]):
            with self.assertRaises(ValueError):
                rc.verify_remote({**source, 'assets': assets}, self.root, draft=False)

    def test_unsigned_is_ci_only(self):
        data = self.assembled(without_android=True)
        self.assertEqual(len(data['assets']), 4)
        self.assertNotIn('.apk', (self.root / 'SHA256SUMS').read_text('utf-8'))
        self.assertIn('无签名构建验证', data['body'])
        self.assertIsNone(rc.app_update.parse_release(data, 'android', current='0.0.0'))
        self.assertTrue(rc.app_update.parse_release(data, 'windows', current='0.0.0'))
        with patch('builtins.print'):
            for draft in (True, False):
                rc.verify_remote(dict(data, draft=draft), self.root, draft=draft, without_android=True)
        with self.assertRaises(ValueError):
            rc.combine(self.root)
        with self.assertRaises(ValueError):
            rc.verify_remote(dict(data, body=cr.release_notes()), self.root, draft=False, without_android=True)
        (self.root / 'app-release-unsigned.apk').write_bytes(b'not a release')
        with self.assertRaises(ValueError):
            rc.combine(self.root, without_android=True)

    def test_extension_text_checkout_line_endings(self):
        path = self.root / 'popup.js'
        path.write_bytes(b'one\r\ntwo\r\n')
        self.assertTrue(cr.same_contents(b'one\ntwo\n', path))
        self.assertFalse(cr.same_contents(b'two\none\n', path))
        path = self.root / 'icon.png'
        path.write_bytes(b'one\r\ntwo\r\n')
        self.assertFalse(cr.same_contents(b'one\ntwo\n', path))

    def test_bad_zip_members(self):
        for name in ('../x', 'C:/x', '/x', 'a\\b', 'a//b'):
            with ZipFile(self.root / 'bad.zip', 'w') as z:
                z.writestr(name, b'fixture')
                with self.assertRaises(ValueError):
                    cr.checked_members(z)

    def test_extension_scopes(self):
        source = cr.ROOT / 'extension'
        folder = self.root / 'source'
        shutil.copytree(source, folder)
        archive = self.root / 'extension.zip'
        cr.package_extension(archive, folder)
        with ZipFile(archive) as z:
            self.assertIn('manifest.json', z.namelist())
            self.assertFalse(any(name.startswith('tests/') for name in z.namelist()))
        manifest = folder / 'manifest.json'
        initial = json.loads(manifest.read_text('utf-8'))
        for key, item in [('permissions', 'cookies'), ('host_permissions', '<all_urls>')]:
            data = copy.deepcopy(initial)
            data[key].append(item)
            manifest.write_text(json.dumps(data), 'utf-8')
            with self.assertRaises(ValueError):
                cr.package_extension(archive, folder)
        for key, item in [('key', 'YWJj'), ('content_security_policy', {}),
                          ('permissions', ['storage', 'contextMenus', 'alarms']),
                          ('permissions', ['contextMenus'])]:
            manifest.write_text(json.dumps({**initial, key: item}), 'utf-8')
            with self.assertRaises(ValueError):
                cr.package_extension(archive, folder)
        cr.check_extension(archive, source)

    def test_android_merged_share_filter(self):
        tree = '''      E: activity (line=49)
        A: android:name(0x01010003)="com.videodl.app.MainActivity"
        A: android:exported(0x01010010)=(type 0x12)0xffffffff
        A: android:launchMode(0x0101001d)=(type 0x10)0x2
        E: intent-filter (line=60)
          E: action (line=61)
            A: android:name(0x01010003)="android.intent.action.SEND"
          E: category (line=63)
            A: android:name(0x01010003)="android.intent.category.DEFAULT"
          E: data (line=65)
            A: android:mimeType(0x01010026)="text/plain"
          E: data (line=66)
            A: android:mimeType(0x01010026)="text/html"
          E: data (line=67)
            A: android:mimeType(0x01010026)="text/uri-list"'''
        cr.check_share_filter(tree)
        for old, new in [('0xffffffff', '0x0'), ('0x2', '0x1'), ('SEND', 'VIEW'), ('text/html', '*/*'),
                         ('MainActivity', 'AnotherActivity'), ('          E: data (line=67)',
                          '        E: intent-filter (line=66)\n          E: data (line=67)')]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                cr.check_share_filter(tree.replace(old, new))

    # AAPT --values resources output. Its "spec resource" line has no file path.
    UPDATE_TREE = """    E: uses-permission (line=5)
      A: android:name(0x01010003)="android.permission.REQUEST_INSTALL_PACKAGES"
    E: application (line=38)
      E: provider (line=110)
        A: android:name(0x01010003)="com.videodl.app.UpdateFileProvider"
        A: android:exported(0x01010010)=(type 0x12)0x0
        A: android:authorities(0x01010018)="com.example.app.updates"
        A: android:grantUriPermissions(0x0101001b)=(type 0x12)0xffffffff
        E: meta-data (line=115)
          A: android:name(0x01010003)="android.support.FILE_PROVIDER_PATHS"
          A: android:resource(0x01010025)=@0x7f0e0001
      E: service (line=120)
        A: android:exported(0x01010010)=(type 0x12)0x0"""
    UPDATE_TABLE = """      spec resource 0x7f0e0001 com.example.app:xml/update_paths: flags=0x00000000
      config (default):
        resource 0x7f0e0000 com.example.app:xml/data_extraction_rules: t=0x03 d=0x00000001 (s=0x0008 r=0x00)
          (string8) "res/4j.xml"
        resource 0x7f0e0001 com.example.app:xml/update_paths: t=0x03 d=0x00000002 (s=0x0008 r=0x00)
          (string8) "res/_y.xml"
"""
    UPDATE_DIR = """  E: paths (line=2)
    E: cache-path (line=3)
      A: name="apk" (Raw: "apk")
      A: path="app-updates/ready/" (Raw: "app-updates/ready/")
"""

    def test_android_provider_resolves_packaged_paths(self):
        for member in ('res/_y.xml', 'res/xml/update_paths.xml'):
            table = self.UPDATE_TABLE.replace('res/_y.xml', member)
            with self.subTest(member=member):
                self.assertEqual(cr._update_paths_member(self.UPDATE_TREE, 'com.example.app', table), member)
        for old, new in [('REQUEST_INSTALL_PACKAGES', 'OTHER'), ('.updates', '.files'),
                         ('0x0\n', '0xffffffff\n'), ('0xffffffff', '0x0'),
                         ('@0x7f0e0001', '@0x7f0e0000'), ('FILE_PROVIDER_PATHS', 'OTHER')]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                cr._update_paths_member(self.UPDATE_TREE.replace(old, new), 'com.example.app', self.UPDATE_TABLE)
        for table in (self.UPDATE_TABLE * 2, self.UPDATE_TABLE.replace('com.example.app', 'another.app'),
                      self.UPDATE_TABLE.replace('res/_y.xml', '../other.xml')):
            with self.subTest(table=table), self.assertRaises(ValueError):
                cr._update_paths_member(self.UPDATE_TREE, 'com.example.app', table)

    def test_android_provider_shares_exact_directory_only(self):
        cr._check_update_paths(self.UPDATE_DIR)
        for path in (self.UPDATE_DIR.replace('cache-path', 'files-path'),
                     self.UPDATE_DIR.replace('app-updates/ready/', 'app-updates/'),
                     self.UPDATE_DIR.replace('app-updates/ready/', '.'),
                     self.UPDATE_DIR + '    E: root-path (line=4)\n'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                cr._check_update_paths(path)

    def test_android_provider_requires_xml_and_class_definition(self):
        apk = self.root / 'provider.apk'
        with ZipFile(apk, 'w') as archive:
            archive.writestr('res/xml/update_paths.xml', b'not the packaged resource')
            with patch.object(subprocess, 'check_output', return_value=self.UPDATE_TABLE.encode()):
                with self.assertRaisesRegex(ValueError, '未打入 APK'):
                    cr.check_update_provider(self.UPDATE_TREE, archive, 'com.example.app')
            archive.writestr('res/_y.xml', b'packaged resource')
            # A descriptor in a DEX with zero class_defs must not satisfy the provider check.
            archive.writestr('classes.dex', b'dex\n035\0' + bytes(104) + b'Lcom/videodl/app/UpdateFileProvider;\0')
            with patch.object(subprocess, 'check_output', side_effect=[
                    self.UPDATE_TABLE.encode(), self.UPDATE_DIR.encode()]) as run:
                with self.assertRaisesRegex(ValueError, 'UpdateFileProvider'):
                    cr.check_update_provider(self.UPDATE_TREE, archive, 'com.example.app')
                run.assert_called_with(['aapt', 'dump', 'xmltree', str(apk), 'res/_y.xml'])

    def test_signer_and_fingerprint(self):
        digest = 'a' * 64
        certs = f'Verified using v2 scheme (APK Signature Scheme v2): true\nSigner #1 certificate SHA-256 digest: {digest}\n'
        cr.check_signer(certs, digest)
        for fp in (None, 'a' * 63, 'b' * 64):
            with self.assertRaises(ValueError):
                cr.check_signer(certs, fp)
        for text in (certs + 'Signer #1 certificate DN: CN=Android Debug', certs.replace('true', 'false'),
                     certs + certs.replace('Signer #1', 'Signer #2')):
            with self.assertRaises(ValueError):
                cr.check_signer(text, digest)

    @unittest.skipUnless(os.getenv('WX_TEST_SDK'), 'Provide WX_TEST_SDK to test the real Android signer')
    def test_disposable_v1_v2_apk(self):
        sdk = Path(os.environ['WX_TEST_SDK'])
        tools = sdk / 'build-tools' / '36.0.0'
        signer = tools / ('apksigner.bat' if os.name == 'nt' else 'apksigner')
        resources = sdk / 'platforms' / 'android-37.0' / 'android.jar'
        key = self.root / 'fixture.p12'
        env = {**os.environ, 'WX_FIXTURE_PASS': secrets.token_hex(20)}
        target = self.root / 'signed.apk'
        plain = self.root / 'unsigned.apk'
        manifest = self.root / 'AndroidManifest.xml'
        manifest.write_text('<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
                            'package="invalid.example.fixture"><uses-sdk android:minSdkVersion="29" />'
                            '<application android:hasCode="false" /></manifest>', 'utf-8')
        def run(*args):
            return subprocess.check_output([str(x) for x in args], env=env, stderr=subprocess.STDOUT,
                                           timeout=40, text=True, encoding='utf-8', errors='replace')
        run(tools / ('aapt.exe' if os.name == 'nt' else 'aapt'), 'package', '-M', manifest,
            '-I', resources, '-F', plain)
        run('keytool', '-genkeypair', '-alias', 'fixture', '-dname', 'CN=Disposable local fixture',
            '-validity', '1', '-keystore', key, '-storetype', 'PKCS12', '-keyalg', 'RSA',
            '-storepass:env', 'WX_FIXTURE_PASS', '-keypass:env', 'WX_FIXTURE_PASS')
        run(signer, 'sign', '--ks', key, '--ks-key-alias', 'fixture', '--ks-pass', 'env:WX_FIXTURE_PASS',
            '--key-pass', 'env:WX_FIXTURE_PASS', '--v1-signing-enabled', 'true', '--v2-signing-enabled', 'true',
            '--v4-signing-enabled', 'false', '--out', target, plain)
        cert = self.root / 'cert.der'
        run('keytool', '-exportcert', '-keystore', key, '-alias', 'fixture', '-storepass:env', 'WX_FIXTURE_PASS',
            '-file', cert)
        fp = hashlib.sha256(cert.read_bytes()).hexdigest()
        cr.verify_android_signatures(str(signer), target, fp)


if __name__ == '__main__':
    unittest.main()
