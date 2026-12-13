"""Validate one release target or the entire set using the app’s own update rules."""
from __future__ import annotations

import argparse
import base64
import hashlib
from html.parser import HTMLParser
import json
import os
import struct
from io import BytesIO
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import APP_NAME, APP_VERSION, PRODUCT, GITHUB_URL, app_update  # noqa: E402
from app.extension_host import EXTENSION_ID, PORT  # noqa: E402


def sha256(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def check_windows(exe, archive):
    with exe.open('rb') as f:
        header = f.read(64)
        if len(header) < 64 or header[:2] != b'MZ':
            raise ValueError('Windows 安装包格式错误')
        f.seek(struct.unpack_from('<I', header, 60)[0])
        if f.read(4) != b'PE\0\0':
            raise ValueError('Windows 安装包缺少 PE 标记')
    if sys.platform == 'win32':
        version = subprocess.check_output(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
             '(Get-Item -LiteralPath $env:WX_SETUP_PATH -ErrorAction Stop).VersionInfo.FileVersion'],
            env={**os.environ, 'WX_SETUP_PATH': str(exe.resolve())}, text=True).strip()
        if version not in (APP_VERSION, APP_VERSION + '.0'):
            raise ValueError('Windows 安装包内部版本与工程不一致')
    with ZipFile(archive) as z:
        entries = checked_members(z)
        if any(not member.startswith(APP_NAME + '/') for member in entries):
            raise ValueError('便携包根目录异常')
        if any('/' in n and not n.startswith(f'{APP_NAME}/_internal/')
               and n not in {f'{APP_NAME}/', f'{APP_NAME}/{PRODUCT}.exe'} for n in entries):
            raise ValueError('便携包包含程序目录以外的数据')
        for name in (PRODUCT + '.exe', '_internal/ffmpeg/ffmpeg.exe', '_internal/THIRD_PARTY_NOTICES.md',
                     '_internal/PySide6/Qt6Multimedia.dll', '_internal/PySide6/plugins/multimedia/ffmpegmediaplugin.dll',
                     '_internal/LICENSE', '_internal/ytdlp_version.txt', '_internal/pan-engine.exe'):
            if f'{APP_NAME}/{name}' not in entries or not z.getinfo(f'{APP_NAME}/{name}').file_size:
                raise ValueError(f'便携版缺少 {name}')
        for lib in ('avcodec', 'avformat', 'avutil', 'swresample', 'swscale'):
            if not any(n.startswith(f'{APP_NAME}/_internal/PySide6/{lib}-') and n.endswith('.dll') for n in entries):
                raise ValueError(f'缺少本地播放组件 {lib}')
        marker = f'{APP_NAME}/_internal/product-version.txt'
        if marker not in entries or z.read(marker).decode('utf-8').strip() != APP_VERSION:
            raise ValueError('便携包内部版本与工程不一致')
        prefix = f'{APP_NAME}/_internal/extension/'
        expected = extension_files(ROOT / 'extension')
        actual = {name.removeprefix(prefix) for name in entries
                  if name.startswith(prefix) and not name.endswith('/')}
        if not expected or actual != set(expected):
            raise ValueError('便携包中的浏览器扩展缺失或含未审核的文件')
        for name, source in expected.items():
            if not same_contents(z.read(prefix + name), source):
                raise ValueError('便携版扩展源码不一致 ' + name)
        locked = next(line.split('==')[1] for line in (ROOT / 'requirements.txt').read_text('utf-8').splitlines()
                      if line.startswith('yt-dlp['))
        version = z.read(f'{APP_NAME}/_internal/ytdlp_version.txt').decode('utf-8').strip()
        if app_update._norm(locked) != app_update._norm(version):
            raise ValueError('Windows 内核版本与依赖锁不一致')
        with z.open(f'{APP_NAME}/{PRODUCT}.exe') as program:
            header = program.read(64)
            if header[:2] != b'MZ':
                raise ValueError('便携版缺少 Windows 可执行文件')
            program.seek(struct.unpack_from('<I', header, 60)[0])
            if program.read(6) != b'PE\0\0\x64\x86':
                raise ValueError('便携版必须为 x64')
        if z.testzip():
            raise ValueError('便携版 CRC 校验失败')


def check_share_filter(tree):
    """Check the merged binary manifest, keeping each filter scoped to its activity."""
    def elements(lines, tag):
        for i, line in enumerate(lines):
            stripped = line.lstrip()
            if not stripped.startswith('E: ' + tag + ' '):
                continue
            depth = len(line) - len(stripped)
            end = i + 1
            while end < len(lines) and len(lines[end]) - len(lines[end].lstrip()) > depth:
                end += 1
            yield lines[i+1:end]

    for activity in elements(tree.splitlines(), 'activity'):
        attrs = '\n'.join(line for line in activity if line.lstrip().startswith('A: android:'))
        if not re.search(r'android:name\([^)]*\)="com\.videodl\.app\.MainActivity"', attrs):
            continue
        if not (re.search(r'android:exported\([^)]*\)=\(type 0x12\)0xffffffff\b', attrs)
                and re.search(r'android:launchMode\([^)]*\)=\(type 0x10\)0x2\b', attrs)):
            raise ValueError('APK 的分享入口须为已导出的 singleTask Activity')
        for group in elements(activity, 'intent-filter'):
            block = '\n'.join(group)
            if ('"android.intent.action.SEND"' in block and '"android.intent.category.DEFAULT"' in block
                    and set(re.findall(r'android:mimeType\([^)]*\)="([^"]+)"', block))
                    == {'text/plain', 'text/html', 'text/uri-list'}):
                return
    raise ValueError('APK 合并清单缺少完整的文字分享入口')


def _update_paths_member(tree, application_id, resources):
    """Resolve the provider's own @xml entry. Release AAPT can rename it to e.g. res/4j.xml."""
    if '"android.permission.REQUEST_INSTALL_PACKAGES"' not in tree:
        raise ValueError('缺少用户确认安装所需的声明')
    blocks = re.findall(r'(?ms)^( +)E: provider [^\n]*\n(.*?)(?=^\1\S|\Z)', tree)
    candidates = [body for _, body in blocks if '"com.videodl.app.UpdateFileProvider"' in body]
    if (len(candidates) != 1 or f'"{application_id}.updates"' not in candidates[0]
            or not re.search(r'android:exported\([^)]*\)=\(type 0x12\)0x0\b', candidates[0])
            or not re.search(r'android:grantUriPermissions\([^)]*\)=\(type 0x12\)0xffffffff\b', candidates[0])):
        raise ValueError('更新安装组件未正确限制共享范围')
    metadata = re.findall(r'(?ms)^( +)E: meta-data [^\n]*\n(.*?)(?=^\1\S|\Z)', candidates[0])
    refs = [ref for _, body in metadata if '"android.support.FILE_PROVIDER_PATHS"' in body
            for ref in re.findall(r'android:resource\([^)]*\)=@(0x[0-9a-fA-F]+)\b', body)]
    if len(refs) != 1:
        raise ValueError('更新安装组件缺少唯一的目录资源引用')
    values = re.findall(r'(?m)^ +resource (0x[0-9a-fA-F]+) ' + re.escape(application_id)
                        + r':xml/update_paths:[^\n]*\n +\(string(?:8|16)\) "([^"]+)"', resources)
    if (len(values) != 1 or refs[0] != values[0][0]
            or not re.fullmatch(r'res/(?:xml/)?[A-Za-z0-9_-]+\.xml', values[0][1])):
        raise ValueError('合并清单与更新目录资源不匹配')
    return values[0][1]


def _check_update_paths(paths):
    # Refuse extra roots or a broader path even if the expected cache entry also exists.
    if (re.findall(r'(?m)^ +E: (\S+)', paths) != ['paths', 'cache-path']
            or re.findall(r'(?m)^ +A: path="([^"]*)"', paths) != ['app-updates/ready/']
            or re.findall(r'(?m)^ +A: name="([^"]*)"', paths) != ['apk']):
        raise ValueError('更新安装组件只能共享已验证的安装包目录')


def check_update_provider(tree, archive, application_id, aapt='aapt'):
    """Fail the build if Android would try to create an absent or misconfigured provider."""
    apk = str(archive.filename)
    resources = subprocess.check_output([aapt, 'dump', '--values', 'resources', apk]).decode('utf-8', 'replace')
    member = _update_paths_member(tree, application_id, resources)
    if member not in archive.namelist():
        raise ValueError('更新目录资源未打入 APK')
    paths = subprocess.check_output([aapt, 'dump', 'xmltree', apk, member]).decode('utf-8', 'replace')
    _check_update_paths(paths)
    # DEX class_defs, not just the string pool. A reference alone cannot instantiate the provider.
    name = b'Lcom/videodl/app/UpdateFileProvider;'
    for part in archive.namelist():
        if not re.fullmatch(r'classes[0-9]*\.dex', part):
            continue
        dex = archive.read(part)
        if name not in dex or not dex.startswith(b'dex\n'):
            continue
        def word(offset):
            return struct.unpack_from('<I', dex, offset)[0]
        strings, types, count, definitions = map(word, (60, 68, 96, 100))
        for i in range(count):
            type_id = word(definitions + i * 32)
            string_id = word(types + 4 * type_id)
            start = word(strings + 4 * string_id)
            # ASCII descriptor, length fits a single ULEB128 byte.
            if dex.startswith(bytes([len(name)]) + name + b'\0', start):
                return
    raise ValueError('APK 中没有 UpdateFileProvider 类，无法启动')


def check_android(apk, build_tools=None, fingerprint=None, *, unsigned=False):
    def sdk(name):
        if build_tools:
            paths = [build_tools / (name + suffix) for suffix in ('', '.exe', '.bat')]
            command = next((str(path) for path in paths if path.is_file()), None)
        else:
            command = shutil.which(name)
        if not command:
            raise SystemExit(f'找不到 {name}，请通过 --build-tools 指定 Android SDK build-tools 的版本目录')
        return command

    info = subprocess.check_output([sdk('aapt'), 'dump', 'badging', str(apk)]).decode('utf-8', 'replace')
    if 'application-debuggable' in info:
        raise ValueError('不能发布可调试的 APK')
    if unsigned:
        if apk.name != 'app-release-unsigned.apk' or fingerprint:
            raise ValueError('演练只能使用 Gradle 生成的无签名 Release')
        result = subprocess.run([sdk('apksigner'), 'verify', str(apk)], capture_output=True)
        if result.returncode != 1 or b'DOES NOT VERIFY' not in result.stderr + result.stdout:
            raise ValueError('未确认这是无签名的 APK，禁止作为演练产物')
    else:
        verify_android_signatures(sdk('apksigner'), apk, fingerprint)
    tree = subprocess.check_output(
        [sdk('aapt'), 'dump', 'xmltree', str(apk), 'AndroidManifest.xml']).decode('utf-8', 'replace')
    check_share_filter(tree)
    if not re.search(r"^native-code: 'arm64-v8a'\s*$", info, re.M) or "sdkVersion:'29'" not in info:
        raise ValueError('APK 最低 API 或架构不符')
    if not unsigned:
        print('APK issuer, v1/v2 signatures and API level verified')
    # Chaquopy 将源码与依赖分别打包。Gradle 可跳过未安装的 NDK，正式包必须包含网盘引擎。
    with ZipFile(apk) as outer:
        checked_members(outer)
        check_update_provider(tree, outer, re.search(r"package: name='([^']+)'", info)[1], sdk('aapt'))
        if outer.testzip():
            raise ValueError('APK CRC 校验失败')
        if not outer.getinfo('lib/arm64-v8a/libpanengine.so').file_size:
            raise ValueError('APK 网盘引擎为空')
        with ZipFile(BytesIO(outer.read('assets/chaquopy/app.imy'))) as source:
            files = checked_members(source)
            forbidden = {f'app/{name}.pyc' for name in (
                'viewer', 'playback', 'gui', 'reader', 'library', 'widgets', 'quick_receive',
                'desktop_jobs', 'drag_files', 'extension_host', 'local_media', 'local_covers')}
            if forbidden & files:
                raise ValueError('手机内核包含桌面查看器或 GUI')
            required = ['app/LICENSE', 'app/THIRD_PARTY_NOTICES.md', 'app/_bundled.pyc',
                        'android_bridge.pyc', 'local_reader.pyc', 'app/library_query.pyc',
                        'app/app_update.pyc', 'app/core_update.pyc']
            for folder in ('app/material_studio', 'ms_vendor/platform_adapters', 'ms_vendor/core'):
                required.extend(f'{folder}/{py.stem}.pyc' for py in (ROOT / folder).glob('*.py'))
            missing = sorted(set(required) - files)
            if missing:
                raise ValueError('APK 缺少 ' + ', '.join(missing))
        for member in outer.namelist():
            if member.startswith('assets/chaquopy/requirements-') and member.endswith('.imy'):
                with ZipFile(BytesIO(outer.read(member))) as bundle:
                    heavy = {'PySide6', 'PyQt6', 'PyQt5', 'cv2', 'torch', 'numpy', 'PIL', 'playwright',
                             'tensorflow', 'onnxruntime'}
                    if any(name.split('/')[0].split('.')[0] in heavy for name in bundle.namelist()):
                        raise ValueError('Android APK 包含桌面或重型计算依赖')
        with ZipFile(BytesIO(outer.read('assets/chaquopy/requirements-common.imy'))) as deps:
            for line in (ROOT / 'requirements.txt').read_text('utf-8').splitlines():
                if line.startswith(('yt-dlp[', 'yt-dlp-ejs==')):
                    pkg, version = line.split('==')
                    name = pkg.split('[')[0].replace('-', '_')
                    if f'{name}-{version}.dist-info/METADATA' not in deps.namelist():
                        raise ValueError(f'APK 缺少指定内核依赖 {name} {version}')
    gradle = (ROOT / 'android/app/build.gradle.kts').read_text('utf-8')
    app_id = re.search(r'applicationId = "([^"]+)"', gradle)[1]
    code = re.search(r'versionCode = ([0-9]+)', gradle)[1]
    for field, value in [('name', app_id), ('versionCode', code), ('versionName', APP_VERSION)]:
        if f"{field}='{value}'" not in info.splitlines()[0]:
            raise ValueError(f'APK {field} 与工程不一致')
    print('APK application ID, version, packaged core, share intent, ABI and CRC verified')



SUFFIXES = {'windows': ('windows-setup.exe', 'windows.zip'),
            'android': ('android.apk',), 'extension': ('extension.zip',)}
SITES = {f'https://{domain}/*' for domain in (
    'www.bilibili.com', 'www.douyin.com', 'www.xiaohongshu.com',
    'www.doubao.com', 'www.youtube.com', 'x.com')}


def checked_members(archive):
    seen = set()
    for info in archive.infolist():
        path = PurePosixPath(info.filename)
        if (path.is_absolute() or '..' in path.parts or '\\' in info.orig_filename or ':' in info.filename
                or '\x00' in info.orig_filename
                or str(path) != info.filename.rstrip('/') or info.filename in seen
                or (info.external_attr >> 16) & 0o170000 == 0o120000):
            raise ValueError(f'归档含重复、链接或越界项 {info.filename}')
        seen.add(info.filename)
    return seen


def verify_android_signatures(signer, apk, fingerprint):
    # Android 10 can prefer v3. Verify the real supported range, then force checks
    # for the v1 and v2 signatures used by older vendor package inspectors.
    for scheme, options in ((None, []), (1, ['--min-sdk-version', '23', '--max-sdk-version', '23']),
                            (2, ['--min-sdk-version', '24', '--max-sdk-version', '27'])):
        report = subprocess.check_output([signer, 'verify', '--verbose', '--print-certs', *options, str(apk)])
        check_signer(report.decode('utf8', 'replace'), fingerprint, scheme)


def check_signer(certs, fingerprint, scheme=2):
    expected = (fingerprint or '').replace(':', '').strip().lower()
    if not re.fullmatch('[0-9a-f]{64}', expected):
        raise ValueError('请配置已核对的正式证书指纹 ANDROID_CERT_SHA256')
    digests = re.findall(r'^Signer #\d+ certificate SHA-256 digest:\s*([a-fA-F0-9]+)\s*$', certs, re.M)
    if len(digests) != 1 or digests[0].lower() != expected or 'CN=Android Debug' in certs:
        raise ValueError('Android 签名者或正式证书指纹不匹配')
    if scheme and not re.search(rf'^Verified using v{scheme} scheme .*: true\s*$', certs, re.M):
        raise ValueError(f'APK 未通过 Android v{scheme} 签名校验')


def extension_files(folder):
    files = {}
    for p in folder.rglob('*'):
        rel = p.relative_to(folder)
        if (set(rel.parts) & {'tests', 'test', 'node_modules', '__pycache__'}
                or p.name.startswith('test_') or p.name.endswith(('.test.js', '.spec.js'))):
            continue
        if (p.is_symlink() or p.is_junction() or not p.resolve().is_relative_to(folder.resolve())
                or any(part.startswith('.') for part in rel.parts)):
            raise ValueError(f'扩展含链接或隐藏文件 {rel}')
        if not p.is_file():
            continue
        if p.suffix.lower() not in {'.js', '.css', '.md', '.txt', '.json', '.png', '.svg', '.html'}:
            raise ValueError(f'扩展文件类型未审核 {rel}')
        files[rel.as_posix()] = p
    return files


def same_contents(payload, source):
    """Windows and Linux checkouts may differ only in text line endings."""
    disk = source.read_bytes()
    if source.suffix.lower() in {'.js', '.css', '.md', '.txt', '.json', '.svg', '.html'}:
        return payload.replace(b'\r\n', b'\n') == disk.replace(b'\r\n', b'\n')
    return payload == disk


class PopupResources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = []

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'link', 'img'):
            self.refs.append(dict(attrs).get('href' if tag == 'link' else 'src') or '')


def check_extension(path, folder=None):
    folder = folder or ROOT / 'extension'
    with ZipFile(path) as z:
        names = checked_members(z)
        files = extension_files(folder)
        if 'manifest.json' not in names or names != set(files):
            raise ValueError('扩展文件不完整或根目录不正确')
        for name in names:
            if not same_contents(z.read(name), files[name]):
                raise ValueError(f'扩展与本次构建源码不匹配 {name}')
        m = json.loads(z.read('manifest.json'))
        if m.get('manifest_version') != 3 or m.get('version') != APP_VERSION:
            raise ValueError('扩展版本与客户端不一致')
        pubkey = base64.b64decode(m.get('key', ''), validate=True)
        extension_id = ''.join(chr(97 + int(c, 16)) for c in hashlib.sha256(pubkey).hexdigest()[:32])
        if extension_id != EXTENSION_ID:
            raise ValueError('浏览器扩展 ID 与客户端不一致')
        csp = m.get('content_security_policy', {}).get('extension_pages', '')
        if {s.strip() for s in csp.split(';') if s.strip()} != {
                "script-src 'self'", "object-src 'none'", f"connect-src http://127.0.0.1:{PORT}"}:
            raise ValueError('扩展页面 CSP 与本机投递配置不符')
        if (set(m.get('permissions', [])) != {'contextMenus', 'alarms'}
                or set(m.get('host_permissions', [])) != {'http://127.0.0.1/*'}
                or any(m.get(k) for k in ('optional_permissions', 'optional_host_permissions',
                                          'externally_connectable', 'web_accessible_resources',
                                          'devtools_page', 'debugger'))
                or '<all_urls>' in json.dumps(m)):
            raise ValueError('扩展权限超出发布范围')
        targets = set()
        refs = [m['background']['service_worker'], m['action']['default_popup']]
        for script in m.get('content_scripts', []):
            if script.get('all_frames') or not script.get('js') or not script.get('matches'):
                raise ValueError('扩展注入范围或脚本声明有误')
            targets.update(script['matches'])
            refs.extend(script['js'])
            refs.extend(script.get('css', []))
        for icons in (m.get('icons', {}), m['action'].get('default_icon', {})):
            refs.extend(icons.values() if isinstance(icons, dict) else [icons])
        if m.get('options_ui'):
            refs.append(m['options_ui']['page'])
        if m.get('options_page'):
            refs.append(m['options_page'])
        popup = PopupResources()
        if refs[1] not in names:
            raise ValueError('缺少扩展弹窗')
        popup.feed(z.read(refs[1]).decode('utf-8'))
        popup.close()
        refs.extend(popup.refs)
        if not any(r.endswith('.js') for r in popup.refs):
            raise ValueError('缺少扩展弹窗脚本')
        if targets != SITES or any(ref not in names or not z.getinfo(ref).file_size for ref in refs):
            raise ValueError('扩展站点、脚本或资源路径异常')


def package_extension(dest, folder=None):
    folder = folder or ROOT / 'extension'
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_suffix('.zip.tmp')
    try:
        with ZipFile(temp, 'w', ZIP_DEFLATED) as z:
            for name, path in sorted(extension_files(folder).items()):
                z.write(path, name)
        check_extension(temp, folder)
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)


def artifacts(folder, platform):
    return [folder / f'{PRODUCT}-{APP_VERSION}-{suffix}'
            for target, suffixes in SUFFIXES.items() if platform in (target, 'all')
            for suffix in suffixes]


def release_notes():
    notes = (ROOT / '发布说明' / f'{APP_VERSION}.md').read_text('utf-8')
    for platform in ('windows', 'android'):
        groups = app_update.parse_notes(notes, platform)
        if [g['title'] for g in groups] != list(app_update.GROUPS):
            raise ValueError(f'{platform} 发布说明分组不完整')
    return notes


def validate_selection(data, hashes, platforms):
    for platform in platforms:
        if platform == 'extension':
            continue
        expected = artifacts(Path(), platform)[0].name
        chosen = app_update.parse_release(data, platform, current='0.0.0')
        if not chosen or chosen['name'] != expected or chosen['digest'] != hashes[expected]:
            raise ValueError(f'{platform} 更新器未匹配本版文件或摘要')
        if platform == 'windows':
            portable = app_update.parse_release(data, platform, current='0.0.0', portable=True)
            zip_name = artifacts(Path(), platform)[1].name
            if not portable or portable['name'] != zip_name or portable['digest'] != hashes[zip_name]:
                raise ValueError('便携更新未匹配压缩包或摘要')
        if app_update.parse_release(data, platform, current=APP_VERSION):
            raise ValueError(f'{platform} 同版误报更新')


def preview(hashes, platforms):
    tag = 'v' + APP_VERSION
    release = {'tag_name': tag, 'body': release_notes(), 'html_url': f'{GITHUB_URL}/releases/tag/{tag}',
               'assets': [{'name': name, 'digest': 'sha256:' + digest,
                           'browser_download_url': f'{GITHUB_URL}/releases/download/{tag}/{name}'}
                          for name, digest in hashes.items()]}
    validate_selection(release, hashes, platforms)


def manifest_name(platform):
    return 'SHA256SUMS' if platform == 'all' else f'SHA256SUMS-{platform}.txt'


def checksum_text(hashes):
    return ''.join(f'{digest}  {name}\n' for name, digest in hashes.items())


def write_manifest(folder, platform, hashes):
    manifest = folder / manifest_name(platform)
    temp = manifest.with_name(manifest.name + '.new')
    temp.write_text(checksum_text(hashes), encoding='utf-8', newline='\n')
    temp.replace(manifest)
    print(manifest.read_text('utf-8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dir', type=Path, default=ROOT / 'dist' / 'installer')
    parser.add_argument('--platform', choices=['all', *SUFFIXES], default='all')
    parser.add_argument('--package-extension', action='store_true')
    parser.add_argument('--build-tools', type=Path)
    parser.add_argument('--cert-sha256', default=os.environ.get('ANDROID_CERT_SHA256'))
    args = parser.parse_args()
    targets = list(SUFFIXES) if args.platform == 'all' else [args.platform]
    files = artifacts(args.dir, args.platform)
    if args.package_extension:
        if 'extension' not in targets:
            parser.error('--package-extension 只用于 extension 或 all')
        package_extension(artifacts(args.dir, 'extension')[0])
    missing = [p.name for p in files if not p.is_file() or p.is_symlink() or p.stat().st_size == 0]
    if missing:
        raise SystemExit('缺少发布产物 ' + ', '.join(missing))
    if 'windows' in targets:
        check_windows(*artifacts(args.dir, 'windows'))
    if 'android' in targets:
        check_android(*artifacts(args.dir, 'android'), args.build_tools, args.cert_sha256)
    if 'extension' in targets:
        check_extension(*artifacts(args.dir, 'extension'))
    hashes = {p.name: sha256(p) for p in files}
    preview(hashes, targets)
    write_manifest(args.dir, args.platform, hashes)


if __name__ == '__main__':
    main()
