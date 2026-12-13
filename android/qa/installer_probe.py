"""在 GitHub 临时目录中打两个独立 QA 包，仅替换旧包的 HTTP 输入与应用标识。

两个包均由临时 Android 测试证书签名，不能覆盖正式包，也不会上传为构建资产。
只通过界面操作系统的安装授权与升级确认，不用 adb 代替更新点击。
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import emulator_update as ui

PROBE = 'io.github.ynrlabsjwmsioakehdka.wanxiang.upgradeprobe'

# Only injected in the temporary QA workspace after the target APK has been built.
# Preserve app_update.check, parse_release, download_installer, verified metadata,
# APK signer matching, Compose events, FileProvider, OS permission and installation.
TRANSPORT = r'''
import io as _io
from pathlib import Path as _Path

class _ProbeResponse(_io.BufferedReader):
    status = 200
    def __init__(self, f, url, length, pace=False):
        super().__init__(f)
        self.url, self.pace = url, pace
        self.headers = {'Content-Length': str(length)}

    def geturl(self):
        return self.url

    def read(self, count=-1):
        if self.pace:
            time.sleep(1.5)
        return super().read(count)

class _ProbeTransport:
    def open(self, req, timeout):
        home = _Path(os.environ['APPDATA'])
        info = json.loads((home / 'qa.json').read_text())
        if req.full_url == _API:
            meta = json.dumps(info).encode()
            return _ProbeResponse(_io.BytesIO(meta), _API, len(meta))
        assert req.full_url == info['assets'][0]['browser_download_url']
        apk = home / 'qa.apk'
        return _ProbeResponse(apk.open('rb'), req.full_url, apk.stat().st_size,
                              (home / 'qa.slow').read_text().strip() == '1')

def _opener(proxy=''):
    return _ProbeTransport()
'''


def stage():
    """Use a throwaway source tree. Never modify or sign production build outputs."""
    ui.require(ui.NEW and tuple(map(int, ui.OLD.split('.'))) < tuple(map(int, ui.NEW.split('.'))),
               '需同时指定模拟旧版本和源码中的新版本')
    with tempfile.TemporaryDirectory(dir=os.environ['RUNNER_TEMP']) as temp:
        root = Path(temp)
        archive = root / 'src.tar'
        subprocess.run(['git', 'archive', '-o', archive, 'HEAD', 'android', 'app', 'ms_vendor', 'pan',
                        'LICENSE', 'THIRD_PARTY_NOTICES.md'], check=True)
        subprocess.run(['tar', '-xf', archive, '-C', root], check=True)
        gradle = root / 'android/app/build.gradle.kts'
        brand = root / 'app/__init__.py'
        updater = root / 'app/app_update.py'
        original = gradle.read_text(encoding='utf8')
        old_name = 'applicationId = "' + PROBE.removesuffix('.upgradeprobe') + '"'
        original_signature = 'signingConfig = signingConfigs.findByName("release")'
        previous = int(re.search(r'versionCode = (\d+)', original)[1]) - 1
        ui.require(old_name in original and original_signature in original and previous > 0, 'Gradle 配置已变化')
        source = brand.read_text(encoding='utf8')
        ui.require(f"APP_VERSION = '{ui.NEW}'" in source, '新版本号必须匹配 main 源码')
        qa = original.replace(old_name, f'applicationId = "{PROBE}"').replace(
            original_signature, 'signingConfig = signingConfigs.getByName("debug")')
        qa = qa.replace('manifestPlaceholders["appLabel"] = "万象下载器"', 'manifestPlaceholders["appLabel"] = "万象下载器 QA"')
        qa = qa.replace('arm64-v8a', 'x86_64').replace('aarch64-linux-android', 'x86_64-linux-android')
        qa = qa.replace('environment("GOARCH", "arm64")', 'environment("GOARCH", "amd64")')
        gradle.write_text(qa, encoding='utf8')
        for version in (ui.NEW, ui.OLD):
            if version == ui.OLD:
                brand.write_text(source.replace(f"APP_VERSION = '{ui.NEW}'", f"APP_VERSION = '{ui.OLD}'"),
                                 encoding='utf8')
                gradle.write_text(qa.replace(f'versionCode = {previous+1}', f'versionCode = {previous}'),
                                  encoding='utf8')
                with updater.open('a', encoding='utf8') as f:
                    f.write('\nimport json, os, time\n' + TRANSPORT)
            subprocess.run(['bash', './gradlew', ':app:assembleRelease', '--no-daemon', '--max-workers=2'],
                           cwd=root / 'android', check=True, env={**os.environ, 'CHAQUOPY_BUILD_PYTHON': sys.executable})
            apk = root / 'android/app/build/outputs/apk/release/app-release.apk'
            details = ui.run('aapt', 'dump', 'badging', apk)
            ui.require("package: name='" + PROBE + "'" in details and f"versionName='{version}'" in details,
                       'QA 包名或版本不正确')
            signer = ui.run('apksigner', 'verify', '--print-certs', apk)
            ui.require(ui.PIN not in signer, '禁止在 QA 包里使用公开正式版本的证书')
            shutil.copyfile(apk, ui.asset(version))
        ui.report(f'独立 QA 实验 {ui.OLD} → {ui.NEW}，GitHub 元数据和 APK 流使用离线输入，未取用正式签名')


def tap(node):
    x, y, right, bottom = map(int, re.findall(r'\d+', node['bounds']))
    ui.shell(f'input tap {(x + right) // 2} {(y + bottom) // 2}')


def release_info(apk):
    tag = 'v' + ui.NEW
    url = 'https://github.com/' + os.environ['GITHUB_REPOSITORY'] + '/releases'
    asset = ui.asset(ui.NEW)
    release = {
        'tag_name': tag, 'html_url': url + '/tag/' + tag,
        'body': '## 更新内容\n\n### 改进\n\n- [安卓版] 模拟旧版更新，安装包仅供本次模拟器测试。',
        'assets': [{'name': asset.name, 'digest': 'sha256:' + hashlib.sha256(apk).hexdigest(),
                    'size': len(apk), 'state': 'uploaded',
                    'browser_download_url': f'{url}/download/{tag}/{asset.name}'}],
    }
    return json.dumps(release).encode()


def no_handoff(case):
    ready = ui.DATA + '/cache/app-updates/ready'
    ui.require(not ui.shell(f'ls -A {ready}'), '失败或中止后有残留安装文件')
    ui.require('versionName=' + ui.OLD in ui.shell('dumpsys package ' + PROBE), '包发生意外变动')
    ui.require(any(n.get('package') == PROBE for n in ui.nodes()), '测试包未留在应用内')
    ui.snapshot(case)


def scenario():
    ui.require(ui.PACKAGE == PROBE, '必须是独立 QA 包名')
    _, uid = ui.install(ui.OLD)
    apk = ui.asset(ui.NEW).read_bytes()
    ui.shell(f'mkdir -p {ui.DATA}/files && chown {uid}:{uid} {ui.DATA}/files && restorecon {ui.DATA}/files')
    ui.write_fixture(uid, 'files/qa.json', release_info(apk))
    ui.write_fixture(uid, 'files/qa.slow', b'1')
    # Wrong byte, correct advertised length; normal assignment later restores the actual file.
    ui.write_fixture(uid, 'files/qa.apk', bytes([apk[0] ^ 1]) + apk[1:])
    ui.start()
    ui.click('新版本 ' + ui.NEW)
    action = '下载并安装'
    ui.locate(action)
    ui.snapshot('probe-prompt')
    ui.click(action)
    ui.wait(lambda: any(re.search(r'\b[1-9]\d?%', n.get('text', '')) for n in ui.nodes()),
            '未显示下载进度', 25)
    ui.snapshot('probe-progress')
    ui.click('取消更新')
    ui.locate('已取消更新')
    no_handoff('probe-cancel')
    ui.report('下载过程中点击取消，原版未变，临时下载和最终安装文件均不存在')
    ui.write_fixture(uid, 'files/qa.slow', b'0')
    ui.click(action)
    ui.locate('校验不通过')
    no_handoff('probe-digest')
    ui.report('同大小损坏文件触发 SHA256 校验失败，未继续安装')
    ui.write_fixture(uid, 'files/qa.apk', apk)
    ui.click(action)

    def permission():
        return next((n.attrib for n in ui.nodes() if n.get('package') == 'com.android.settings'
                     and n.get('checkable') == 'true'), None)

    button = ui.wait(permission, '未进入系统设置的安装来源授权页')
    ui.snapshot('probe-permission')
    ui.require(button.get('checked') == 'false', '模拟器没有从未知来源默认禁用开始')
    tap(button)
    ui.wait(lambda: (permission() or {}).get('checked') == 'true', '系统开关未切换')
    ui.shell('input keyevent BACK')

    def installer():
        return next((n.attrib for n in ui.nodes() if n.get('package', '').endswith('packageinstaller') and
                     n.get('enabled') == 'true' and n.get('text', '').lower() in ('update', '更新', 'install', '安装')),
                    None)
    confirm = ui.wait(installer, '从授权页返回后未自动打开系统安装器')
    ui.snapshot('probe-installer')
    ui.report('安装权限初始关闭，完成系统设置授权并返回后打开系统安装器')
    tap(confirm)
    ui.wait(lambda: 'versionName=' + ui.NEW in ui.shell('dumpsys package ' + PROBE), '安装器未完成升级', 120)
    ui.require(ui.shell('stat -c %u ' + ui.DATA) == uid, '系统安装器升级后 UID 改变')
    ui.start()
    ui.snapshot('probe-upgraded')
    ui.report('系统确认后版本号和 UID 验证通过，新版重新打开成功。仅首次安装模拟旧包使用 adb install')


if __name__ == '__main__':
    ui.require(os.getenv('GITHUB_ACTIONS') == 'true' and os.getenv('RUNNER_ENVIRONMENT') == 'github-hosted' and
               ui.PACKAGE == PROBE, '仅允许托管 runner 的隔离环境')
    ui.require(all(re.fullmatch(r'\d+\.\d+\.\d+', v) for v in (ui.OLD, ui.NEW)), '版本不合法')
    ui.TEMP.mkdir(parents=True, exist_ok=True)
    ui.OUTPUT.mkdir(parents=True, exist_ok=True)
    stage()
