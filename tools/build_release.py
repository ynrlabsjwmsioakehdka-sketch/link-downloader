"""Local and CI release builds. No uploads, tag creation or repository writes."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

from check_release import APP_NAME, APP_VERSION, PRODUCT, ROOT, artifacts, check_android, release_notes, sha256
from make_portable_zip import find_personal

OUT = ROOT / 'dist' / 'installer'


def run(*cmd, cwd=ROOT, **kwargs):
    subprocess.run(list(map(str, cmd)), cwd=cwd, check=True, **kwargs)


def smoke_windows():
    """Require the packaged player to paint actual frames without development dependencies."""
    folder = ROOT / 'dist' / APP_NAME
    exe = folder / (PRODUCT + '.exe')
    ffmpeg = folder / '_internal' / 'ffmpeg' / 'ffmpeg.exe'
    if not exe.is_file() or not ffmpeg.is_file():
        raise SystemExit('缺少冻结程序或 FFmpeg，请保留构建输出目录')
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        env = {**os.environ, 'APPDATA': tmp, 'PYTHONPATH': '', 'PATH': str(Path(os.environ['SystemRoot']) / 'System32')}
        # The Go helper may need the packaged MinGW threading DLL even on machines without Go.
        run(folder / '_internal' / 'pan-engine.exe', '-h', env=env, cwd=tmp, timeout=30,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for codec in ('libx264', 'libx265'):
            sample = Path(tmp) / f'{codec}.mp4'
            run(ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=d=3:s=320x180:r=24',
                '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3', '-c:a', 'aac', '-c:v', codec,
                '-threads', '2', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', sample, cwd=tmp, env=env, timeout=60)
            run(exe, '--check-playback', sample, env=env, cwd=tmp, timeout=115)
            print('Frozen playback passed', codec)


def build_windows_engine():
    """Keep WinGet MinGW's manifest in the link, even when its install path contains spaces."""
    flags = '-s -w'
    gcc = shutil.which('gcc')
    with tempfile.TemporaryDirectory(prefix='wx-link-') as work:
        if gcc and ' ' in gcc and not os.environ.get('CC'):
            obj = Path(subprocess.check_output([gcc, '-print-file-name=default-manifest.o'], text=True).strip())
            if obj.is_absolute() and obj.is_file() and ' ' in str(obj):
                # GCC expands this particular file without quotes in its linker specs.
                # A short -B prefix is scoped to the final link, leaving compiler caches intact.
                import ctypes
                short = ctypes.create_unicode_buffer(32768)
                count = ctypes.windll.kernel32.GetShortPathNameW(work, short, len(short))
                if 0 < count < len(short) and ' ' not in short.value and os.path.samefile(short.value, work):
                    shutil.copyfile(obj, Path(work) / obj.name)
                    flags += ' -extldflags=-B' + Path(short.value).as_posix() + '/'
        run('go', 'build', '-tags', 'nowebtorrent,purego_utp', '-trimpath', '-ldflags', flags,
            '-o', 'bin/pan-engine.exe', './cmd/pan-engine', cwd=ROOT / 'pan')


def windows(verify_only):
    if sys.platform != 'win32':
        raise SystemExit('Windows 构建和实际播放检查要求 Windows x64')
    if not verify_only:
        folder = ROOT / 'dist' / APP_NAME
        if folder.resolve() != folder or find_personal(folder):
            raise SystemExit('程序目录含用户文件或重定向，请保留原件并从干净源码目录构建')
        iscc = shutil.which('iscc') or next((p for p in (
            Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs' / 'Inno Setup 6' / 'ISCC.exe',
            Path(os.environ.get('ProgramFiles(x86)', '')) / 'Inno Setup 6' / 'ISCC.exe',
        ) if p.is_file()), None)
        if not iscc:
            raise SystemExit('正式构建需要 Inno Setup 6')
        run(sys.executable, '-m', 'pip', 'check')
        build_windows_engine()
        run(sys.executable, 'tools/prepare_ffmpeg.py')
        run(sys.executable, '-m', 'PyInstaller', 'build.spec', '--noconfirm', '--clean')
        if find_personal(folder):
            raise SystemExit('发现个人数据，停止生成发布文件')
        run(iscc, '/Q', f'/DAppVersion={APP_VERSION}', 'installer.iss')
        run(sys.executable, 'tools/make_portable_zip.py')
    run(sys.executable, 'tools/check_release.py', '--platform', 'windows')
    with ZipFile(artifacts(OUT, 'windows')[1]) as archive:
        with archive.open(f'{APP_NAME}/{PRODUCT}.exe') as source:
            packed = hashlib.file_digest(source, 'sha256').hexdigest()
    if packed != sha256(ROOT / 'dist' / APP_NAME / (PRODUCT + '.exe')):
        raise SystemExit('本机待测程序与免安装版内容不一致')
    smoke_windows()


def android(args):
    sdk = os.getenv('ANDROID_HOME') or os.getenv('ANDROID_SDK_ROOT')
    if not sdk and os.name == 'nt':
        sdk = str(Path(os.environ['LOCALAPPDATA']) / 'Android/Sdk')
    if not sdk:
        raise SystemExit('请配置 ANDROID_HOME')
    if not args.verify_only:
        if not args.unsigned and not os.getenv('ANDROID_CERT_SHA256'):
            raise SystemExit('正式构建前请配置 ANDROID_CERT_SHA256')
        if args.unsigned and (os.getenv('WANXIANG_ANDROID_KEYSTORE_PROPERTIES')
                              or (ROOT / '签名密钥/keystore.properties').exists()):
            raise SystemExit('无签名构建须在未配置本地密钥的干净目录运行')
        if not any((Path(sdk) / 'ndk').glob('*/source.properties')):
            raise SystemExit('正式构建需要安装 Android NDK')
        wrapper = ['gradlew.bat'] if os.name == 'nt' else ['bash', './gradlew']
        if os.name == 'nt':
            wrapper = [str(ROOT / 'android' / wrapper[0])]
        task = ':app:assembleRelease' if args.unsigned else ':app:exportReleaseApk'
        run(*wrapper, task, '--no-daemon', '--max-workers=2', cwd=ROOT / 'android',
            env={**os.environ, 'ANDROID_HOME': sdk, 'CHAQUOPY_BUILD_PYTHON': sys.executable})
    build_tools = args.build_tools or Path(sdk) / 'build-tools' / '36.0.0'
    if args.unsigned:
        apk = ROOT / 'android/app/build/outputs/apk/release/app-release-unsigned.apk'
        if not apk.is_file() or apk.stat().st_size == 0:
            raise SystemExit('缺少无签名 APK')
        check_android(apk, build_tools, unsigned=True)
        print('Unsigned Android build, not for distribution:', sha256(apk))
        return
    apk = artifacts(OUT, 'android')[0]
    if not apk.is_file():
        raise SystemExit('缺少正式签名 APK')
    run(sys.executable, 'tools/check_release.py', '--platform', 'android', '--build-tools', build_tools)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('platform', choices=['windows', 'android', 'extension'])
    parser.add_argument('--verify-only', action='store_true')
    parser.add_argument('--build-tools', type=Path)
    parser.add_argument('--unsigned', action='store_true', help='Build APK for the isolated signing job only')
    args = parser.parse_args()
    if args.unsigned and args.platform != 'android':
        parser.error('--unsigned 只可用于 Android 编译和独立验包')
    release_notes()
    if args.platform == 'windows':
        windows(args.verify_only)
    elif args.platform == 'android':
        android(args)
    else:
        run(sys.executable, 'tools/check_release.py', '--platform', 'extension',
            *([] if args.verify_only else ['--package-extension']))
