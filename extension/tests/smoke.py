"""Exercise the released MV3 code with disposable Chromium profiles and a real loopback receiver."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

EXTENSION = Path(__file__).resolve().parents[1]
ROOT = EXTENSION.parent
sys.path.insert(0, str(ROOT))
from app.extension_host import EXTENSION_ID, MemoryStore, ProtectedStore, canonical_url, serve


SAMPLES = [
    'https://www.bilibili.com/video/BV1GJ411x7h7/?p=2&from=test',
    'https://www.douyin.com/note/7616399587141737704?src=sample',
    'https://www.xiaohongshu.com/explore/0123456789abcdef01234567?utm_source=fixture',
    'https://www.doubao.com/video-sharing?video_id=v0269cg10004da8dq2q7dldaen4cma80&share_id=53757795860822274',
    'https://www.youtube.com/watch?v=01234567890&list=not-sent',
    'https://x.com/fixture/status/1234567890123456789/photo/1'
]
OUTPUT = ROOT / 'build' / 'extension212'
POPUP = f'chrome-extension://{EXTENSION_ID}/popup.html'


def start_browser(playwright, directory):
    options = [f'--disable-extensions-except={EXTENSION}', f'--load-extension={EXTENSION}']
    context = playwright.chromium.launch_persistent_context(
        directory, channel='chromium', headless=True, args=options, viewport={'width': 980, 'height': 680})
    worker = context.service_workers[0] if context.service_workers else context.wait_for_event('serviceworker')
    assert urlsplit(worker.url).hostname == EXTENSION_ID
    print('Chromium', context.browser.version if context.browser else 'headless', flush=True)
    return context


def setup(context):
    page = context.pages[0]
    page.route('**/*', lambda route: route.fulfill(
        content_type='text/html; charset=utf-8',
        body='<html lang="zh"><title>测试作品</title><main>本地测试页面</main></html>'))
    page.goto(SAMPLES[0])
    page.locator('[data-wanxiang-link]').wait_for()
    popup = context.new_page()
    popup.set_viewport_size({'width': 356, 'height': 360})
    page.bring_to_front()
    popup.goto(POPUP)
    return page, popup


def shot(popup, name):
    popup.bring_to_front()
    height = popup.evaluate("Math.ceil(document.body.getBoundingClientRect().height)")
    popup.set_viewport_size({'width': 356, 'height': height})
    popup.screenshot(path=OUTPUT / f'{name}.png', full_page=True)


def wait_for(page, condition, label, seconds=12):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        page.wait_for_timeout(80)
    assert condition(), label


def exercise_buttons(page, popup, delivered):
    page.bring_to_front()
    for index, sample in enumerate(SAMPLES):
        if index:
            page.goto(sample)
        control = page.locator('[data-wanxiang-link]')
        control.wait_for(state='visible')
        bounds = control.bounding_box()
        assert bounds
        page.mouse.click(bounds['x'] + 20, bounds['y'] + 20)
        wait_for(page, lambda: len(delivered) == index+1, f'button {index}')
        assert delivered == list(map(canonical_url, SAMPLES[:index+1]))
        print('button', urlsplit(sample).hostname, 'ok', flush=True)
        if index == 0:
            page.wait_for_timeout(100)
            page.screenshot(path=OUTPUT / 'button.png', clip={'x':650, 'y':365, 'width':330, 'height':270})
    page.evaluate("history.pushState({}, '', '/home')")
    page.locator('[data-wanxiang-link]').wait_for(state='detached')
    page.evaluate("history.pushState({}, '', '/fixture/status/1234567890123456789')")
    page.locator('[data-wanxiang-link]').wait_for(state='visible')
    popup.reload()
    expect(popup.locator('#send')).to_be_enabled()
    popup.locator('#send').click()
    expect(popup.locator('#status')).to_have_text('已发送到万象下载器')
    assert len(delivered) == 7 and delivered[-1] == canonical_url(SAMPLES[-1])
    shot(popup, 'sent')
    print('SPA and popup send OK', flush=True)


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, sync_playwright() as playwright:
        root = Path(tmp)
        profile = root / 'profile'
        os.environ['APPDATA'] = str(root)
        delivered, prompts = [], []
        memory = MemoryStore()
        def receiver():
            store = ProtectedStore(root / 'approval.bin') if os.name == 'nt' else memory
            return serve(delivered.append, lambda identity, cid: prompts.append((identity, cid)), store=store)

        server = receiver()
        context = None
        try:
            context = start_browser(playwright, profile)
            wait_for(context.pages[0], lambda: len(prompts) == 1, 'extension installation should request approval')
            page, popup = setup(context)
            expect(popup.locator('#state')).to_have_text('等待授权')
            identity, cid = prompts[0]
            assert identity == EXTENSION_ID
            expect(popup.locator('#hint')).to_contain_text(cid[:8])
            assert not delivered and not server.snapshot()
            assert not popup.locator('input').count()
            shot(popup, 'permission')
            assert server.approve(cid, True)
            expect(popup.locator('#state')).to_have_text('已连接', timeout=9000)
            assert server.snapshot()[0]['online'] and not delivered
            if os.name == 'nt':
                assert (root / 'approval.bin').read_bytes().startswith(b'VDS1')
            assert popup.evaluate("""async () => {
                const db = await new Promise(resolve => {
                    const r = indexedDB.open('wanxiang'); r.onsuccess = () => resolve(r.result);
                });
                const key = await new Promise(resolve => {
                    const r = db.transaction('vault').objectStore('vault').get('wrapping');
                    r.onsuccess = () => resolve(r.result);
                });
                const data = await new Promise(resolve => {
                    const r = db.transaction('vault').objectStore('vault').get('connection');
                    r.onsuccess = () => resolve(r.result);
                });
                db.close();
                return key.extractable === false && key.algorithm.name === 'AES-GCM'
                    && Object.keys(data).sort().join() === 'iv,sealed';
            }""")
            print('desktop approval, encrypted storage and heartbeat OK', flush=True)
            exercise_buttons(page, popup, delivered)

            context.close()
            server.close()
            server = receiver()
            context = start_browser(playwright, profile)
            wait_for(context.pages[0], lambda: server.snapshot()[0]['online'], 'restart without popup')
            assert len(prompts) == 1 and len(delivered) == 7
            page, popup = setup(context)
            expect(popup.locator('#send')).to_be_enabled()
            shot(popup, 'reconnected')
            print('browser and receiver restart, startup heartbeat without popup OK', flush=True)

            server.close()
            page.bring_to_front()
            popup.reload()
            expect(popup.locator('#state')).to_have_text('未连接', timeout=9000)
            shot(popup, 'offline')
            server = receiver()
            page.bring_to_front()
            expect(popup.locator('#state')).to_have_text('已连接', timeout=12000)
            assert len(prompts) == 1 and server.snapshot()[0]['online']
            print('receiver-only restart and popup silent retry OK', flush=True)

            original = server.discover
            server.discover = lambda **kw: (200, {'proof': '0' * 64})
            popup.reload()
            expect(popup.locator('#state')).to_have_text('未验证')
            assert len(delivered) == 7 and len(prompts) == 1
            server.discover = original
            assert server.revoke(EXTENSION_ID)
            popup.reload()
            expect(popup.locator('#state')).to_have_text('未授权')
            shot(popup, 'revoked')
            popup.reload()
            expect(popup.locator('#state')).to_have_text('未授权')
            assert len(prompts) == 1
            popup.locator('#retry').click()
            wait_for(popup, lambda: len(prompts) == 2, 'manual request')
            assert prompts[-1][1] != cid and server.approve(prompts[-1][1], False)
            expect(popup.locator('#state')).to_have_text('未授权', timeout=9000)
            assert not server.snapshot() and len(delivered) == 7
            print('invalid proof, revocation, explicit re-authorization with a fresh key, denial OK', flush=True)
        finally:
            server.close()
            if context:
                context.close()


if __name__ == '__main__':
    main()
