"""Douyin collection through Ego's already signed-in local browser.

Scripts use Ego's documented nodejs, TaskSpace, Page and CDP APIs. Raw browser
responses and cookies are returned only to this local process, never to the UI,
task database or log. No credentials are exported to a third-party service.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from ms_vendor.core.douyin_browser import (
    BrowserCancelled, DouyinBrowserError, _CACHE_LOCK, _CACHE_TTL, _DETAIL_CACHE,
    _LINKS_SCRIPT, _STATE_SCRIPT, _check_cancel, _result_from_cached,
    candidate_from_item, extract_candidates_from_links, extract_items, work_identity,
)

_EGO_LOCK = threading.Lock()
_SPACES: dict[str, int] = {}
_MARKER = '__MATERIAL_RESULT__'


def _key():
    return threading.current_thread().name


def _run(code: str, cancel_event=None, timeout=55):
    binary = shutil.which('ego-browser')
    if not binary:
        raise ValueError('未找到 ego-browser，请完成 Ego 安装设置后重新启动素材台')
    # The shell sees only a generated ASCII file URL. User text stays in UTF-8 JS.
    root = Path(tempfile.gettempdir()) / 'material-ego-scripts'
    root.mkdir(parents=True, exist_ok=True)
    script = root / (uuid.uuid4().hex + '.mjs')
    script.write_text(code, encoding='utf-8')
    process = None
    try:
        process = subprocess.Popen(
            [binary, 'nodejs', '-e', f"await import('{script.as_uri()}')"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        started = time.monotonic()
        while True:
            try:
                output, errors = process.communicate(timeout=0.3)
                break
            except subprocess.TimeoutExpired:
                if (cancel_event is not None and cancel_event.is_set()) or time.monotonic() - started > timeout:
                    process.kill()
                    process.communicate()
                    _check_cancel(cancel_event)
                    raise DouyinBrowserError('Ego 浏览器响应超时，请检查页面后重试', 'ego_timeout')
        # Ego's console bridge writes script console output to stderr on Windows.
        text = (output + b'\n' + errors).decode('utf-8', errors='replace')
        for line in reversed(text.splitlines()):
            if line.startswith(_MARKER):
                data = json.loads(line[len(_MARKER):])
                if isinstance(data, dict) and data.get('spaceId'):
                    _SPACES[_key()] = int(data['spaceId'])
                return data
        if process.returncode:
            # Do not echo runtime output: it can contain private page data.
            raise DouyinBrowserError('Ego 操作未完成。请检查任务空间是否可用、是否已交还控制，再重试。', 'ego_unavailable')
        raise DouyinBrowserError('Ego 未返回可识别的采集结果', 'ego_no_result')
    finally:
        script.unlink(missing_ok=True)


def _space():
    existing = os.environ.get('DOWNLOADER_EGO_SPACE_ID') or _SPACES.get(_key())
    return str(int(existing)) if existing else json.dumps('素材采集 ' + _key(), ensure_ascii=False)


_COLLECT = r'''
const captured = [];
const events = await page.events();
for (const event of events) {
  if (event.method !== 'Network.responseReceived') continue;
  const response = event.params.response;
  let u; try { u = new URL(response.url); } catch { continue; }
  if (!['www.douyin.com','douyin.com','www.iesdouyin.com'].includes(u.hostname)) continue;
  if (!/json/i.test(response.mimeType || '')) continue;
  if (mode === 'search' ? !u.pathname.includes('search') : !u.pathname.includes('/aweme/detail/')) continue;
  try {
    const raw = await page.cdp('Network.getResponseBody', {requestId:event.params.requestId});
    const value = raw.base64Encoded ? Buffer.from(raw.body,'base64').toString('utf8') : raw.body;
    if (value.length < 10000000) captured.push(JSON.parse(value));
  } catch {}
  if (captured.length >= 20) break;
}
'''


def _observe(mode, url=None, scroll=False, cancel_event=None):
    navigate = f"await page.goto({json.dumps(url, ensure_ascii=False)});" if url else ''
    scrolling = "await page.mouse.move(850,650); await page.mouse.wheel(0,700);" if scroll else ''
    # A challenge is reported instead of bypassed. A header login button alone
    # is not sufficient evidence that the page requires authentication.
    script = rf'''
const task = await taskSpace({_space()});
const page = task.page('p1');
const mode = {json.dumps(mode)};
await page.cdp('Network.enable');
{navigate}
{scrolling}
try {{ await page.waitForFunction((currentMode) => {{
  const text=document.body?.innerText||'';
  return /登录后即可搜索|登录后搜索|请先登录|完成安全验证|拖动滑块|暂无搜索结果|未找到相关/.test(text)
    || (currentMode === 'search' ? [...document.querySelectorAll('a[href]')].some(a=>/\/(video|note)\/\d{{10,25}}/.test(a.href)) : !!document.querySelector('video')?.currentSrc);
}}, mode, {{timeout:18000}}); }} catch {{}}
{_COLLECT}
const state = await page.evaluate({ _STATE_SCRIPT });
const links = await page.evaluate({ _LINKS_SCRIPT });
const pageState = await page.evaluate(() => {{
  const text=document.body?.innerText||'';
  return {{url:location.href,title:document.title,userAgent:navigator.userAgent,
    gate:/完成安全验证|拖动滑块|请完成验证|验证后继续/.test(text)?'verification':/登录后即可搜索|登录后搜索|请先登录/.test(text)?'login':null,
    empty:/暂无搜索结果|未找到相关|没有找到相关/.test(text)}};
}});
const cookieData = await page.cdp('Network.getCookies',{{urls:['https://www.douyin.com','https://www.iesdouyin.com']}});
console.log({json.dumps(_MARKER)} + JSON.stringify({{spaceId:task.spaceId, ...pageState, links, data:[...captured,...state], cookies:cookieData.cookies||[]}}));
'''
    return _run(script, cancel_event)


def _cache(data):
    items = extract_items(data.get('data', []))
    now = time.monotonic()
    with _CACHE_LOCK:
        for work_id, (stamp, _) in list(_DETAIL_CACHE.items()):
            if now - stamp > _CACHE_TTL:
                _DETAIL_CACHE.pop(work_id, None)
        for item in items:
            _DETAIL_CACHE[str(item['aweme_id'])] = (now, {'item': item, 'cookies': data.get('cookies', []), 'user_agent': data.get('userAgent', '')})
    return items


def _wait_user(data, report, cancel_event, resume_event):
    if report:
        report({'status':'waiting_user','message':'Ego 中的抖音页面要求登录或验证。请在该任务空间完成，再点击继续。'})
    if resume_event is not None:
        resume_event.clear()
    # Handoff does not authorize taking back control automatically.
    _run(f"const task=await taskSpace({_space()}); await task.handOff(); console.log('{_MARKER}'+JSON.stringify({{spaceId:task.spaceId}}));", cancel_event)
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        _check_cancel(cancel_event)
        if resume_event is not None and resume_event.wait(0.3):
            resume_event.clear()
            _run(f"const task=await takeOverTaskSpace({_space()}); console.log('{_MARKER}'+JSON.stringify({{spaceId:task.spaceId}}));", cancel_event)
            return
        if resume_event is None:
            time.sleep(0.3)
    raise DouyinBrowserError('等待 Ego 登录或验证超时，请完成后继续任务', 'user_timeout')


def search_douyin(query, limit=5, report=None, cancel_event=None, resume_event=None):
    query = str(query or '').strip()
    if not query or len(query) > 128 or not 1 <= int(limit) <= 20:
        raise ValueError('搜索词需为1–128字，每次获取1–20个作品')
    while not _EGO_LOCK.acquire(timeout=0.25):
        _check_cancel(cancel_event)
    try:
        if report:
            report({'status':'searching','message':'正在使用 Ego 已有登录状态搜索抖音'})
        candidates = {}
        url = 'https://www.douyin.com/search/' + quote(query, safe='') + '?type=video'
        for round_index in range(5):
            _check_cancel(cancel_event)
            data = _observe('search', url if round_index == 0 else None, scroll=round_index > 0, cancel_event=cancel_event)
            if data.get('gate'):
                _wait_user(data, report, cancel_event, resume_event)
                continue
            items = _cache(data)
            metadata = {str(item['aweme_id']):candidate_from_item(item) for item in items}
            # Preserve the actual search-page order, enriching only those works.
            links = extract_candidates_from_links(data.get('links', []))
            for row in links or list(metadata.values()):
                if row['id'] in metadata:
                    complete_url = row['url']
                    row.update(metadata[row['id']])
                    row['url'] = complete_url
                row['source'] = 'ego'
                candidates.setdefault(row['id'], row)
            if len(candidates) >= int(limit) or data.get('empty'):
                break
        if not candidates and not data.get('empty'):
            raise DouyinBrowserError('Ego 页面未返回可确认的抖音作品链接，请检查页面状态后重试', 'no_results')
        return list(candidates.values())[:int(limit)]
    finally:
        _EGO_LOCK.release()


def resolve_douyin(url, report=None, cancel_event=None, resume_event=None):
    from ms_vendor.douyin_parser import DouyinParser
    identity = work_identity(url)
    if not identity:
        url = DouyinParser().extract_url_from_share_text(url)
        if not url:
            raise ValueError('请输入有效的抖音作品链接')
        identity = work_identity(url)
    work_id = identity[1] if identity else None
    _check_cancel(cancel_event)
    if work_id:
        with _CACHE_LOCK:
            cached = _DETAIL_CACHE.get(work_id)
            if cached and time.monotonic() - cached[0] < _CACHE_TTL:
                return _result_from_cached(cached[1], url)
    while not _EGO_LOCK.acquire(timeout=0.25):
        _check_cancel(cancel_event)
    try:
        if report:
            report({'status':'downloading','message':'正在 Ego 同一登录环境读取所选作品'})
        for attempt in range(3):
            data = _observe('resolve', url if attempt == 0 else None, cancel_event=cancel_event)
            if data.get('gate'):
                _wait_user(data, report, cancel_event, resume_event)
                continue
            landed = work_identity(data.get('url',''))
            work_id = work_id or (landed[1] if landed else None)
            _cache(data)
            if work_id:
                with _CACHE_LOCK:
                    cached = _DETAIL_CACHE.get(work_id)
                    if cached and time.monotonic() - cached[0] < _CACHE_TTL:
                        result = _result_from_cached(cached[1], url)
                        result['final_url'] = data.get('url') or url
                        return result
        raise DouyinBrowserError('Ego 已打开作品，但未取得该作品的可下载信息', 'detail_unavailable')
    finally:
        _EGO_LOCK.release()


def finish_session():
    """Release only this collection's managed space after final completion."""
    space_id = _SPACES.get(_key())
    if not space_id or os.environ.get('DOWNLOADER_EGO_SPACE_ID'):
        return
    try:
        _run(f"const task=await taskSpace({space_id}); await task.finish({{keep:[]}}); console.log('{_MARKER}'+JSON.stringify({{done:true}}));")
        _SPACES.pop(_key(), None)
    except Exception:
        # User-owned/control-interrupted spaces must not be reclaimed to clean up.
        pass
