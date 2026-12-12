"""Use a previous source tree against the real public Release. Never start the installer."""
from pathlib import Path
import argparse
import os
import json
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def verify(previous_source, out, data=None):
    sys.path.insert(0, str(previous_source.resolve()))
    from app import APP_VERSION, REPO, app_update, gui, theme, update_ui
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QWidget
    assert REPO == 'ynrlabsjwmsioakehdka-sketch/link-downloader'
    if data is not None:
        print('Metadata via authenticated gh REST', data['tag_name'], data['published_at'], flush=True)

    def check(platform, current=APP_VERSION):
        if data is not None:
            return app_update.parse_release(data, platform, current)
        return app_update.check(platform, current=current, timeout=35)

    release = check('windows')
    assert release and release['sections'] and release['digest'], 'No new Windows installer with notes'
    print('Windows', APP_VERSION, '->', release['name'], flush=True)
    assert not check('windows', release['version'])
    mobile = check('android')
    if mobile:
        print('Android', APP_VERSION, '->', mobile['name'], flush=True)
        assert mobile['sections'] and mobile['digest'] and mobile['version'] == release['version']
        assert not check('android', mobile['version'])
    else:
        print('No newer Android release for this client', flush=True)
    app = gui.setup_app([])
    theme.apply(app, 'light')
    host = QWidget()
    host.setAttribute(Qt.WA_DontShowOnScreen)
    host.resize(960, 820)
    host.show()
    out.mkdir(exist_ok=True, parents=True)
    # A source checkout lacks an Inno receipt. Exercise installed-mode UI with
    # the old client and the actual public response, download and checksum.
    with patch.object(update_ui, 'installed_copy', return_value=True), \
            patch.object(update_ui, 'UPDATE_DIR', str(out)):
        dialog = update_ui.UpdateDialog(host, release)
        dialog.open()
        QTest.qWait(300)
        assert dialog.direct and dialog.go_btn.text() == '下载并安装'
        assert dialog.panel.grab().save(str(out / 'online-update.png'))
        dialog.go_btn.click()
        end = time.monotonic() + 600
        shot = False
        while dialog._busy and time.monotonic() < end:
            QTest.qWait(30)
            time.sleep(.01)
            if not shot and 5 < dialog.progress.value() < 990:
                shot = dialog.panel.grab().save(str(out / 'online-transfer.png'))
        assert dialog.result == 'install', dialog.status.text()
        path = Path(dialog.installer)
        assert path.stat().st_size == release['size'] and app_update._sha256(path) == release['digest']
        print('Download verified. Stopped before installation.', path.name, release['digest'])
    host.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('previous_source', type=Path, help='Directory containing the previous app/ package')
    parser.add_argument('--out', type=Path, default=ROOT / 'build/online')
    parser.add_argument('--gh', action='store_true', help='Use GitHub CLI for metadata only when the anonymous API is rate limited')
    options = parser.parse_args()
    payload = None
    if options.gh:
        payload = json.loads(subprocess.check_output(
            ['gh', 'api', 'repos/ynrlabsjwmsioakehdka-sketch/link-downloader/releases/latest']))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        os.environ['APPDATA'] = profile
        verify(options.previous_source, options.out.resolve(), payload)
