"""便携版更新的隔离集成测试，不运行下载器，不访问用户配置或网络。"""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from app import APP_NAME, APP_VERSION, PRODUCT, portable_update

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'app' / 'portable_update.ps1'
PROGRAM = PRODUCT + '.exe'
MARKER = '_internal/product-version.txt'
NEW = '99.0.1'


class PortableTarget(unittest.TestCase):
    def test_only_current_portable_copy_and_newer_named_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / '_internal').mkdir()
            (root / MARKER).write_text(APP_VERSION)
            exe = root / PROGRAM
            exe.touch()
            archive = root / f'{PRODUCT}-{NEW}-windows.zip'
            archive.touch()

            def check(package=archive, digest='1' * 64, version=NEW):
                portable_update._check_target(package, root, digest, version)

            with patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', str(exe)):
                check()
                for kwargs in [dict(package=exe), dict(version=APP_VERSION), dict(digest=''), dict(digest='g'*64)]:
                    with self.subTest(kwargs=kwargs), self.assertRaises(RuntimeError):
                        check(**kwargs)
                with patch.object(sys, 'executable', str(root.parent / PROGRAM)), self.assertRaises(RuntimeError):
                    check()
                (root / 'unins000.exe').touch()
                with self.assertRaises(RuntimeError):
                    check()


@unittest.skipUnless(sys.platform == 'win32', 'Windows PowerShell 5.1')
class PortableUpdate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # .NET Framework 随 Windows 提供，编译一个可观测的 x64 替身。
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'sample.cs'
            source.write_text(r"""
using System;
using System.IO;
class Sample {
    static int Main() {
        File.WriteAllText("started.txt", Environment.CurrentDirectory + "|" +
            Environment.GetEnvironmentVariable("PYINSTALLER_RESET_ENVIRONMENT"));
        return File.Exists("fail") ? 42 : 0;
    }
}
""", encoding='utf-8')
            compiler = Path(os.environ['SystemRoot']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
            subprocess.run([compiler, '/nologo', '/platform:x64', '/target:winexe', source],
                           cwd=tmp, check=True, timeout=30)
            cls.program = source.with_suffix('.exe').read_bytes()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "万象 [test] & '"
        (self.root / '_internal/app').mkdir(parents=True)
        (self.root / '_internal/app/portable_update.ps1').write_bytes(SCRIPT.read_bytes())
        (self.root / MARKER).write_text(APP_VERSION)
        (self.root / PROGRAM).write_bytes(b'original')
        (self.root / 'config.json').write_bytes(b'personal file')
        self.previous = self.root / '.wanxiang-previous'
        self.archive = self.base / f'{PRODUCT}-{NEW}-windows.zip'
        self.env = {**os.environ, 'APPDATA': str(self.base), 'PYTHONPATH': str(ROOT),
                    'WX_ROOT': str(self.root), 'WX_ARCHIVE': str(self.archive),
                    'WX_SCRIPT': str(SCRIPT), 'WX_NEW': NEW, 'WX_CURRENT': APP_VERSION}

    def package(self, version=NEW, extra=None):
        with zipfile.ZipFile(self.archive, 'w', zipfile.ZIP_DEFLATED) as z:
            for name, data in {PROGRAM: self.program, MARKER: version,
                               '_internal/PySide6/Qt6Core.dll': b'core',
                               '_internal/base_library.zip': b'base'}.items():
                z.writestr(f'{APP_NAME}/{name}', data)
            if extra:
                z.writestr(extra, b'x')
        self.env['WX_DIGEST'] = hashlib.sha256(self.archive.read_bytes()).hexdigest()

    def helper(self, command='Install-Package', *, success=True):
        script = r"""
. $env:WX_SCRIPT
$Root = $env:WX_ROOT
$Archive = $env:WX_ARCHIVE
$Version = $env:WX_NEW
$CurrentVersion = $env:WX_CURRENT
$Digest = $env:WX_DIGEST
"""
        proc = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script + command],
                              cwd=self.base, env=self.env, capture_output=True, timeout=90)
        self.assertEqual(proc.returncode == 0, success, (proc.stdout, proc.stderr))
        self.assertEqual((self.root / 'config.json').read_bytes(), b'personal file')
        self.assertFalse(list(self.root.glob('.wx-*')))

    def test_wait_then_replace_and_start(self):
        self.package()
        # 模拟打包进程，助手从即将被替换的 _internal 中加载。等待输入期间旧版必须保持原样。
        worker = r"""
import os, sys, subprocess
from pathlib import Path
from app import portable_update, proc_job, PRODUCT
proc_job.install()
class Helper(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        print(self.pid, flush=True)
subprocess.Popen = Helper
root = Path(os.environ['WX_ROOT'])
sys.frozen = True
sys.executable = str(root / (PRODUCT + '.exe'))
portable_update.__file__ = str(root / '_internal/app/portable_update.py')
portable_update.launch(os.environ['WX_ARCHIVE'], str(root), os.environ['WX_DIGEST'], os.environ['WX_NEW'])
print('ready', flush=True)
input()
"""
        with subprocess.Popen([sys.executable, '-c', worker], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              cwd=self.base, env=self.env) as parent:
            import _winapi
            helper_pid = int(parent.stdout.readline())
            handle = _winapi.OpenProcess(0x00100000, False, helper_pid)
            self.addCleanup(_winapi.CloseHandle, handle)
            self.assertEqual(parent.stdout.readline().strip(), b'ready')
            self.assertEqual((self.root / PROGRAM).read_bytes(), b'original')
            self.assertFalse(self.previous.exists())
            parent.communicate(input=b'\n', timeout=10)
            self.assertEqual(parent.returncode, 0)
        started = self.root / 'started.txt'
        # A finished staging directory does not imply that PowerShell has released its cwd.
        self.assertEqual(_winapi.WaitForSingleObject(handle, 60000), _winapi.WAIT_OBJECT_0)
        self.assertEqual(started.read_text(encoding='utf-8-sig'), str(self.root) + '|1')
        self.assertEqual((self.root / PROGRAM).read_bytes(), self.program)
        self.assertEqual((self.previous / PROGRAM).read_bytes(), b'original')
        self.assertEqual((self.root / MARKER).read_text(), NEW)
        self.assertEqual((self.root / 'config.json').read_bytes(), b'personal file')

    def test_failed_start_restores_both_items_and_earlier_backup(self):
        self.package()
        self.helper()
        self.env.update(WX_CURRENT=NEW, WX_NEW='99.0.2')
        self.package(version='99.0.2')
        (self.root / 'fail').touch()
        self.helper(success=False)
        self.assertEqual((self.root / MARKER).read_text(), NEW)
        self.assertEqual((self.previous / PROGRAM).read_bytes(), b'original')
        (self.root / 'fail').unlink()
        self.helper()
        self.assertEqual((self.root / MARKER).read_text(), '99.0.2')
        self.assertEqual((self.previous / MARKER).read_text(), NEW)

    def test_corrupt_or_unexpected_package_never_replaces_files(self):
        self.package()
        self.env['WX_DIGEST'] = '0' * 64
        self.helper(success=False)
        self.package(version='9.9.9')
        self.helper(success=False)
        for extra in ('other/a', f'{APP_NAME}/config.json', f'{APP_NAME}/_internal/../../escaped',
                      f'{APP_NAME}/_internal/a:stream', f'{APP_NAME}/_internal/PRODUCT-VERSION.TXT'):
            with self.subTest(extra=extra):
                self.package(extra=extra)
                self.helper(success=False)
        self.assertEqual((self.root / PROGRAM).read_bytes(), b'original')
        self.assertFalse(self.previous.exists())
        self.assertFalse((self.root / 'started.txt').exists())

    def test_never_remove_unrecognized_or_redirected_backups(self):
        import _winapi
        self.package()
        self.previous.mkdir()
        (self.previous / 'keep.txt').write_text('extra')
        self.helper(success=False)
        self.assertEqual((self.previous / 'keep.txt').read_text(), 'extra')
        other = self.base / 'other'
        self.previous.rename(other)
        _winapi.CreateJunction(str(other), str(self.previous))
        self.helper(success=False)
        self.assertEqual((other / 'keep.txt').read_text(), 'extra')
        self.assertFalse((self.root / 'started.txt').exists())

    def test_real_2120_zip_layout_when_available(self):
        archive = ROOT / 'dist/installer/WanxiangDownloader-2.12.0-windows.zip'
        if not archive.is_file():
            self.skipTest('未保留 2.12.0 发布包')
        with archive.open('rb') as f:
            digest = hashlib.file_digest(f, 'sha256').hexdigest()
        self.env.update(WX_ARCHIVE=str(archive), WX_DIGEST=digest, WX_NEW='2.12.0')
        self.helper(r'Expand-Package $Archive $Digest $Version "$Root\staged"')
        staged = self.root / 'staged'
        with zipfile.ZipFile(archive) as z:
            expected = {e.filename.removeprefix(APP_NAME + '/'): e.file_size for e in z.infolist()}
        actual = {p.relative_to(staged).as_posix(): p.stat().st_size for p in staged.rglob('*') if p.is_file()}
        self.assertEqual(expected, actual)


if __name__ == '__main__':
    unittest.main()
