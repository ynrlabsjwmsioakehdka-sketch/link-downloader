"""Explicit, user-visible login flows using an application-owned profile."""
import time
from contextlib import contextmanager
from urllib.parse import parse_qs, urlparse

from ms_vendor.core.browser import _BROWSER_LOCK, default_browser_profile, find_edge_executable


@contextmanager
def video_browser():
    from playwright.sync_api import sync_playwright
    from ms_vendor.core.browser import launch_persistent_with_retry
    with _BROWSER_LOCK, sync_playwright() as playwright:
        profile = default_browser_profile()
        profile.mkdir(parents=True, exist_ok=True)
        executable = find_edge_executable()
        args = {'headless': False, 'locale': 'zh-CN'}
        if executable:
            args['executable_path'] = executable
        context = launch_persistent_with_retry(playwright, profile, args)
        try:
            yield context, context.pages[0] if context.pages else context.new_page()
        finally:
            context.close()


def read_xhs_note(url):
    with video_browser() as (context, page):
        page.goto(url, wait_until='domcontentloaded', timeout=60000)
        # Notes can be video or image posts; waiting for video only would
        # hang image notes until the timeout.
        page.wait_for_function('''() => {
          const n = window.__INITIAL_STATE__?.note;
          const note = n?.noteDetailMap?.[n.currentNoteId || n.firstNoteId]?.note;
          return Boolean(note && (note.video || (note.imageList || []).length));
        }''', timeout=180000)
        note = page.evaluate('''() => {
          const n = window.__INITIAL_STATE__.note;
          return n.noteDetailMap[n.currentNoteId || n.firstNoteId].note;
        }''')
        return note, page.url


def read_bilibili_cookies():
    """Open the app-profile browser and wait for a Bilibili login.

    Returns every cookie of the bilibili.com session (SESSDATA included) so
    the adapter can drive both yt-dlp and the anonymous playurl API.  If the
    profile already holds a login the window only flashes briefly.
    """
    with video_browser() as (context, page):
        page.goto('https://www.bilibili.com/', wait_until='domcontentloaded', timeout=60000)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            cookies = context.cookies('https://www.bilibili.com')
            if any(c.get('name') == 'SESSDATA' and c.get('value') for c in cookies):
                return cookies
            page.wait_for_timeout(2000)
    raise ValueError('等待登录超时：未检测到 B 站登录状态（SESSDATA）。请在打开的窗口中完成登录后重试。')


def read_channels_profile(url):
    from ms_vendor.platform_adapters.channels import FEED_API
    with video_browser() as (_, page):
        page.goto('https://yuanbao.tencent.com/', wait_until='domcontentloaded', timeout=60000)
        deadline = time.monotonic() + 180
        playable = ''
        unauthorized = False
        login_page_opened = False
        while time.monotonic() < deadline:
            result = page.evaluate('''async (url) => {
              try {
                const r = await fetch('/api/weixin/get_parse_result', {
                  method: 'POST', credentials: 'include',
                  headers: {'Content-Type': 'application/json'},
                  body: JSON.stringify({type: 'video_channel_url', url, scene: 1}),
                  signal: AbortSignal.timeout(15000)
                });
                let body = {};
                try { body = await r.json(); } catch (error) { body = {}; }
                return {status: r.status, body};
              } catch { return {status: 0, body: {}}; }
            }''', url)
            playable = (result.get('body').get('data') or {}).get('playable_url') or ''
            if playable:
                break
            # 401 means the profile holds no Yuanbao login. Surface the login
            # page once and allow extra time for a WeChat QR scan; without
            # this the loop silently times out with no actionable message.
            if result.get('status') == 401 and not unauthorized:
                unauthorized = True
                deadline = max(deadline, time.monotonic() + 300)
                if not login_page_opened:
                    login_page_opened = True
                    try:
                        page.goto('https://yuanbao.tencent.com/login',
                                  wait_until='domcontentloaded', timeout=60000)
                    except Exception:
                        pass
            page.wait_for_timeout(4000)
        if not playable:
            if unauthorized:
                raise ValueError('腾讯元宝尚未登录：请在打开的窗口中完成登录（支持微信扫码）后重新解析。'
                                 '登录状态会保留在本机应用目录，不再随系统临时文件清理丢失。')
            raise ValueError('登录等待已结束，腾讯元宝仍未返回可播放地址。请确认登录成功、链接在微信内可播放，再重试。')
        parts = urlparse(playable)
        if parts.hostname != 'channels.weixin.qq.com':
            raise ValueError('腾讯元宝未返回受支持的官方视频预览链接')
        query = parse_qs(parts.query)
        if not query.get('eid'):
            raise ValueError('官方预览链接缺少作品标识')
        page.goto(playable, wait_until='domcontentloaded', timeout=60000)
        return page.evaluate('''async ({api, body}) => {
          const r = await fetch(api, {method: 'POST', credentials: 'include',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
            signal: AbortSignal.timeout(30000)});
          return await r.json();
        }''', {'api': FEED_API, 'body': {'baseReq': {'generalToken': query.get('token', [''])[0]},
                                       'exportId': query['eid'][0]}})
