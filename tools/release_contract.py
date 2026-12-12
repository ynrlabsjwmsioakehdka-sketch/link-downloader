"""Read-only preflight, artifact assembly and GitHub release verification."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import APP_VERSION, GITHUB_URL, REPO, app_update  # noqa: E402
from tools.check_release import (ROOT, SUFFIXES, artifacts, checksum_text, manifest_name,  # noqa: E402
                                 preview, release_notes, sha256, validate_selection, write_manifest)

TAG = 'v' + APP_VERSION
VERSION = r'(?:0|[1-9][0-9]*)'
TAG_FORMAT = re.compile(rf'v{VERSION}\.{VERSION}\.{VERSION}')


def guard(repo, tag):
    if repo != REPO or tag != TAG or not TAG_FORMAT.fullmatch(tag):
        raise ValueError('仓库或发布标签与 app/__init__.py 不匹配')
    release_notes()


def latest():
    req = urllib.request.Request(app_update._API, headers={
        'User-Agent': 'WanxiangDownloader-release-verifier', 'Accept': 'application/vnd.github+json'})
    try:
        response = app_update._opener().open(req, timeout=20)
    except urllib.error.HTTPError as err:
        err.close()
        raise SystemExit(f'GitHub 更新检查失败，HTTP {err.code} {err.reason}') from err
    with response:
        if response.geturl() != app_update._API:
            raise ValueError('GitHub 元数据请求遭遇重定向')
        return json.load(response)


def check_advance(data):
    old = data.get('tag_name', '')
    if (not TAG_FORMAT.fullmatch(old) or data.get('draft') or data.get('prerelease')
            or data.get('html_url') != f'{GITHUB_URL}/releases/tag/{old}'
            or app_update._norm(old) >= app_update._norm(TAG)):
        raise ValueError('线上最新正式版本没有低于新标签，或发布来源不符')


def published_notes(without_android=False):
    notes = release_notes().strip()
    if without_android:
        notes += ('\n\n## Android 发行状态\n\n本次未配置完整的 Android 正式签名，'
                  '当前发行页提供 Windows 安装版、便携版和浏览器扩展。'
                  'Android 仅完成无签名构建验证，请保留已有安装。')
    return notes


def combine(folder, *, write=False, without_android=False):
    """Keep exact platform manifests in CI. Only the aggregate is released."""
    result = {}
    targets = [p for p in SUFFIXES if p != 'android' or not without_android]
    if without_android and (any(folder.glob('*.apk')) or (folder / manifest_name('android')).exists()):
        raise ValueError('无签名发布目录不能包含 APK 或 Android 正式清单')
    for platform in targets:
        items = artifacts(folder, platform)
        for p in items + [folder / manifest_name(platform)]:
            if not p.is_file() or p.is_symlink() or not p.stat().st_size:
                raise ValueError(f'缺少有效文件 {p.name}')
        hashes = {p.name: sha256(p) for p in items}
        if (folder / manifest_name(platform)).read_bytes() != checksum_text(hashes).encode():
            raise ValueError(f'{platform} 传递后的文件与独立校验清单不一致')
        result.update(hashes)
    preview(result, targets)
    if write:
        write_manifest(folder, 'all', result)
    sums = folder / manifest_name('all')
    if sums.is_symlink() or sums.read_bytes() != checksum_text(result).encode():
        raise ValueError('总校验清单与本地文件不一致')
    result[sums.name] = sha256(sums)
    return result


def verify_remote(data, folder, *, draft, without_android=False):
    expected = combine(folder, without_android=without_android)
    if (data.get('tag_name') != TAG or data.get('draft') is not draft or data.get('prerelease') is not False
            or (data.get('body') or '').replace('\r\n', '\n').strip() != published_notes(without_android)):
        raise ValueError('GitHub 标签、发布状态或说明与本次构建不一致')
    assets = data.get('assets') or []
    if len(assets) != len(expected) or {a.get('name') for a in assets} != set(expected):
        raise ValueError('GitHub 资产缺失、重复或含未批准附件')
    for asset in assets:
        name = asset['name']
        if (asset.get('state') != 'uploaded' or asset.get('digest') != 'sha256:' + expected[name]
                or asset.get('size') != (folder / name).stat().st_size):
            raise ValueError(f'附件上传状态、大小或 GitHub SHA-256 不匹配 {name}')
        if not draft and asset.get('browser_download_url') != f'{GITHUB_URL}/releases/download/{TAG}/{name}':
            raise ValueError(f'正式附件 URL 不匹配 {name}')
    if not draft:
        validate_selection(data, expected, ('windows',) if without_android else ('windows', 'android'))
        if without_android and app_update.parse_release(data, 'android', current='0.0.0'):
            raise ValueError('未签名包不应触发 Android 更新')
    print('Verified', TAG, 'draft' if draft else 'public latest', len(assets), 'assets')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['guard', 'advance', 'combine', 'draft', 'latest', 'inspect', 'notes'])
    parser.add_argument('--without-android', action='store_true',
                        help='Only publish Windows and extension when production signing is unavailable')
    parser.add_argument('--dir', type=Path, default=ROOT / 'dist' / 'installer')
    parser.add_argument('--repo', default=os.environ.get('GITHUB_REPOSITORY', REPO))
    parser.add_argument('--tag', default=TAG)
    parser.add_argument('--from-stdin', action='store_true', help='Read a GitHub REST response from gh api')
    args = parser.parse_args()
    guard(args.repo, args.tag)
    if args.command == 'guard':
        print(TAG)
    elif args.command == 'notes':
        print(published_notes(args.without_android))
    elif args.command == 'advance':
        check_advance(json.load(sys.stdin) if args.from_stdin else latest())
    elif args.command == 'combine':
        combine(args.dir, write=True, without_android=args.without_android)
    elif args.command == 'draft':
        verify_remote(json.load(sys.stdin), args.dir, draft=True, without_android=args.without_android)
    elif args.command == 'latest':
        verify_remote(json.load(sys.stdin) if args.from_stdin else latest(), args.dir,
                      draft=False, without_android=args.without_android)
    elif args.command == 'inspect':
        data = json.load(sys.stdin) if args.from_stdin else latest()
        print('Online:', data['tag_name'])
        for platform in ('windows', 'android'):
            selected = app_update.parse_release(data, platform)
            print(platform, selected['name'] if selected else 'no update')


if __name__ == '__main__':
    main()
