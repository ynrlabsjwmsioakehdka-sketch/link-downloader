"""Independently exercise the public, unauthenticated updater against the current release."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import APP_VERSION, GITHUB_URL, app_update
from tools.check_release import sha256
from tools.release_contract import latest


def review(previous: str, folder: Path):
    folder.mkdir(parents=True, exist_ok=True)
    metadata = latest()
    assert metadata['tag_name'] == 'v' + APP_VERSION and not metadata['draft'] and not metadata['prerelease']
    assert metadata['html_url'] == f'{GITHUB_URL}/releases/tag/v{APP_VERSION}'
    seen = {}
    for platform, portable in [('windows', False), ('windows', True), ('android', False)]:
        rel = app_update.check(platform, current=previous, portable=portable, timeout=30)
        assert rel and rel['sections'] and rel['version'] == APP_VERSION
        assert app_update.parse_release(metadata, platform, current=APP_VERSION, portable=portable) is None
        progress = []
        with patch.object(app_update, 'APP_VERSION', previous):
            path = Path(app_update.download_installer(rel, str(folder), progress.append, timeout=90,
                                                      platform=platform, portable=portable))
        assert path.name == rel['name'] and path.stat().st_size == rel['size'] and sha256(path) == rel['digest']
        assert progress == sorted(progress) and progress[-1] == 1
        seen[path.name] = dict(sha256=rel['digest'], size=rel['size'], progress_events=len(progress),
                               previous=previous, same_version='no update', sections=len(rel['sections']))
        print(path.name, seen[path.name], flush=True)

    # Download the other two files without generating or overwriting the release checksum manifest locally.
    for item in metadata['assets']:
        name = item['name']
        if name not in ('SHA256SUMS', f'WanxiangDownloader-{APP_VERSION}-extension.zip'):
            continue
        assert item['browser_download_url'] == f'{GITHUB_URL}/releases/download/v{APP_VERSION}/{name}'
        with app_update._opener().open(item['browser_download_url'], timeout=30) as response:
            data = response.read(2 * 1024 * 1024)
        assert len(data) == item['size']
        path = folder / name
        path.write_bytes(data)
        assert 'sha256:' + sha256(path) == item['digest']
    sums = (folder / 'SHA256SUMS').read_text('utf8').splitlines()
    assert len(sums) == 4
    for item in metadata['assets']:
        name = item['name']
        if name != 'SHA256SUMS':
            assert name in seen or name == f'WanxiangDownloader-{APP_VERSION}-extension.zip'
            assert f'{sha256(folder / name)}  {name}' in sums
    print(json.dumps({'release': metadata['html_url'], 'artifacts': len(sums), 'hashes': 'verified'}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--previous', required=True)
    parser.add_argument('--dir', type=Path, default=ROOT / 'build' / ('public-' + APP_VERSION))
    args = parser.parse_args()
    review(args.previous, args.dir)
