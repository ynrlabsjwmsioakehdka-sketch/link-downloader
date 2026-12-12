"""Offline rehearsal with real Windows/extension archives and a disposable Android signature.

The test key and the signed APK exist only in the temporary directory. No GitHub calls.
"""
import argparse
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import zipfile

import check_release as cr
import release_contract as rc


def exercise(sdk, unsigned, folder, source):
    signer = sdk / 'build-tools' / '36.0.0' / ('apksigner.bat' if os.name == 'nt' else 'apksigner')
    key = folder / 'discard-test.p12'
    env = {**os.environ, 'WX_REHEARSAL_PASS': secrets.token_hex(20)}
    def run(*cmd):
        return subprocess.run(list(map(str, cmd)), env=env, check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=150).stdout
    if not unsigned.is_file() or unsigned.name != 'app-release-unsigned.apk':
        raise SystemExit('Requires a clean unsigned release APK')
    with zipfile.ZipFile(unsigned) as archive:
        if archive.testzip():
            raise ValueError('Damaged unsigned APK')
    run('keytool', '-genkeypair', '-alias', 'rehearsal', '-dname', 'CN=Local QA only',
        '-validity', '1', '-keystore', key, '-storetype', 'PKCS12', '-keyalg', 'RSA',
        '-storepass:env', 'WX_REHEARSAL_PASS', '-keypass:env', 'WX_REHEARSAL_PASS')
    cert = run('keytool', '-exportcert', '-keystore', key, '-alias', 'rehearsal',
               '-storepass:env', 'WX_REHEARSAL_PASS')
    target, = cr.artifacts(folder, 'android')
    run(signer, 'sign', '--ks', key, '--ks-key-alias', 'rehearsal',
        '--ks-pass', 'env:WX_REHEARSAL_PASS', '--key-pass', 'env:WX_REHEARSAL_PASS',
        '--v1-signing-enabled', 'true', '--v2-signing-enabled', 'true',
        '--v4-signing-enabled', 'false', '--out', target, unsigned)
    cr.check_android(target, signer.parent, hashlib.sha256(cert).hexdigest())
    cr.write_manifest(folder, 'android', {target.name: cr.sha256(target)})
    for platform in ('windows', 'extension'):
        items = cr.artifacts(source, platform)
        for item in [*items, source / cr.manifest_name(platform)]:
            if not item.is_file() or item.is_symlink():
                raise ValueError(f'Missing {item.name}')
            shutil.copyfile(item, folder / item.name)
    hashes = rc.combine(folder, write=True)
    release = dict(tag_name=rc.TAG, body=cr.release_notes(), prerelease=False,
                   html_url=f'{cr.GITHUB_URL}/releases/tag/{rc.TAG}',
                   assets=[dict(name=name, digest='sha256:'+digest, state='uploaded',
                                size=(folder / name).stat().st_size,
                                browser_download_url=f'{cr.GITHUB_URL}/releases/download/{rc.TAG}/{name}')
                           for name, digest in hashes.items()])
    for draft in (True, False):
        print('Local metadata simulation only')
        rc.verify_remote(dict(release, draft=draft), folder, draft=draft)
    print('Unsigned SHA256', cr.sha256(unsigned))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk', type=Path, required=True)
    args = parser.parse_args()
    build = cr.ROOT / 'build'
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as tmp:
        exercise(args.sdk, cr.ROOT / 'android/app/build/outputs/apk/release/app-release-unsigned.apk',
                 Path(tmp), cr.ROOT / 'dist/installer')
    print('Local rehearsal finished and test signing files removed')
