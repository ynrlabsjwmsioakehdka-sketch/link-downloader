"""Douyin discovery using the downloader's own persistent browser session.

Only normal page navigation is performed. Search records come from rendered
links or JSON responses the page itself requested; no private signed endpoint
is constructed. Authentication challenges are left for the person at the PC.
"""

from __future__ import annotations

import copy
import json
import re
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

from ms_vendor.core.browser import _BROWSER_LOCK, default_browser_profile, find_edge_executable, launch_persistent_with_retry
from ms_vendor.douyin_parser import DouyinParser


SEARCH_TIMEOUT_SECONDS = 70
RESOLVE_TIMEOUT_SECONDS = 55
USER_WAIT_SECONDS = 300
_CACHE_TTL = 10 * 60
_DETAIL_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()
Report = Callable[[dict[str, Any]], None] | None


class BrowserCancelled(RuntimeError):
    pass


class DouyinBrowserError(ValueError):
    def __init__(self, message: str, code: str = "browser_error") -> None:
        super().__init__(message)
        self.code = code


def _report(report: Report, message: str, status: str = "searching") -> None:
    if report:
        report({"status": status, "message": message})


def _check_cancel(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise BrowserCancelled("采集任务已取消")


@contextmanager
def browser_session(report: Report = None, cancel_event=None):
    """Serialize profile use without making queued cancellation unresponsive."""
    from playwright.sync_api import sync_playwright

    _report(report, "正在准备应用浏览器；登录状态会保留在本机")
    while not _BROWSER_LOCK.acquire(timeout=0.25):
        _check_cancel(cancel_event)
    try:
        _check_cancel(cancel_event)
        with sync_playwright() as playwright:
            profile = default_browser_profile()
            profile.mkdir(parents=True, exist_ok=True)
            options: dict[str, Any] = {
                "headless": False, "locale": "zh-CN",
                "viewport": {"width": 1440, "height": 960},
            }
            executable = find_edge_executable()
            if executable:
                options["executable_path"] = executable
            context = launch_persistent_with_retry(playwright, profile, options)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                yield context, page
            finally:
                context.close()
    finally:
        _BROWSER_LOCK.release()


def work_identity(url: str) -> tuple[str, str] | None:
    """Validate the host before extracting a real work ID (never a search ID)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
        return None
    if parsed.hostname not in {"www.douyin.com", "douyin.com", "www.iesdouyin.com", "iesdouyin.com", "m.douyin.com"}:
        return None
    match = re.search(r"/(?:share/)?(video|note)/(\d{10,25})(?:/|$)", parsed.path)
    if match:
        return match.group(1), match.group(2)
    modal_id = parse_qs(parsed.query).get("modal_id", [""])[0]
    if re.fullmatch(r"\d{10,25}", modal_id):
        return "video", modal_id
    return None


def extract_candidates_from_links(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        url = urljoin("https://www.douyin.com", str(row.get("url") or row.get("href") or ""))
        identity = work_identity(url)
        if not identity:
            continue
        kind, work_id = identity
        candidate = {
            "id": work_id, "work_id": work_id, "url": url,
            "title": str(row.get("title") or row.get("text") or "未显示标题")[:500],
            "author": str(row.get("author") or ""), "cover": row.get("cover") or "",
            "content_type": kind, "source": "douyin_browser", "evidence": "page_link",
        }
        found.setdefault(work_id, candidate)
    return list(found.values())


_CAMEL_KEYS = {"awemeId": "aweme_id", "playAddr": "play_addr", "playAddrH264": "play_addr_h264",
               "playAddrH265": "play_addr_h265", "urlList": "url_list", "bitRate": "bit_rate",
               "downloadUrlList": "download_url_list", "shareUrl": "share_url", "createTime": "create_time"}


def _normalize_item(value: Any) -> Any:
    if isinstance(value, dict):
        return {_CAMEL_KEYS.get(k, k): _normalize_item(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_item(v) for v in value]
    return value


def extract_items(payload: Any) -> list[dict[str, Any]]:
    """Find actual aweme objects in variable search/detail response envelopes."""
    stack = [payload]
    found: dict[str, dict[str, Any]] = {}
    visited = 0
    while stack and visited < 30000:
        value = stack.pop()
        visited += 1
        if isinstance(value, list):
            stack.extend(reversed(value))
        elif isinstance(value, dict):
            work_id = str(value.get("aweme_id") or value.get("awemeId") or "")
            if re.fullmatch(r"\d{10,25}", work_id) and (value.get("video") or value.get("images")):
                found.setdefault(work_id, _normalize_item(value))
            else:
                stack.extend(reversed(list(value.values())))
    return list(found.values())


def candidate_from_item(item: dict[str, Any]) -> dict[str, Any]:
    work_id = str(item["aweme_id"])
    kind = "note" if item.get("images") else "video"
    observed_url = str(item.get("share_url") or "")
    valid_share = work_identity(observed_url)
    # The work ID is observed in the site's own response. Keep a matching
    # complete share URL when supplied, otherwise use its public work route.
    url = observed_url if valid_share and valid_share[1] == work_id else f"https://www.douyin.com/{kind}/{work_id}"
    return {
        "id": work_id, "work_id": work_id, "url": url,
        "title": str(item.get("desc") or "未命名作品"),
        "author": str((item.get("author") or {}).get("nickname") or ""),
        "cover": DouyinParser()._extract_cover(item) or "", "content_type": kind,
        "source": "douyin_browser", "evidence": "page_response",
        "published_at": item.get("create_time"),
    }


_LINKS_SCRIPT = """() => Array.from(document.querySelectorAll('a[href]')).flatMap(a => {
  const href = a.href;
  if (!/\\/(video|note)\\/\\d{10,25}|[?&]modal_id=\\d{10,25}/.test(href)) return [];
  const card = a.closest('li') || a.closest('[data-e2e*="search"]') || a;
  const image = card.querySelector('img');
  return [{url: href, title: a.getAttribute('title') || a.getAttribute('aria-label') ||
    image?.getAttribute('alt') || card.innerText?.trim() || '',
    cover: image?.currentSrc || image?.src || ''}];
})"""

_STATE_SCRIPT = """() => {
  const values = [];
  for (const name of ['_ROUTER_DATA', '__INITIAL_STATE__', '__NEXT_DATA__']) {
    const value = window[name];
    if (value && typeof value === 'object') {
      try { values.push(JSON.parse(JSON.stringify(value))); } catch (_) {}
    }
  }
  for (const node of document.querySelectorAll('script#RENDER_DATA,script#__NEXT_DATA__')) {
    try { values.push(JSON.parse(decodeURIComponent(node.textContent))); }
    catch (_) { try { values.push(JSON.parse(node.textContent)); } catch (_) {} }
  }
  return values;
}"""


def detect_gate(page) -> str | None:
    """A navigation '登录' button alone must never trigger a login wait."""
    try:
        text = page.locator("body").inner_text(timeout=1500)
    except Exception:
        return None
    if any(word in text for word in ("拖动滑块", "完成安全验证", "请完成验证", "验证后继续", "请进行验证")):
        return "verification"
    if any(word in text for word in ("登录后搜索", "登录后即可搜索", "登录后查看搜索", "登录即可搜索", "请先登录", "登录后继续浏览")):
        return "login"
    try:
        for node in page.locator('iframe[src*="captcha"], [id*="captcha_container"], [class*="captcha_verify"] ').all()[:8]:
            if node.is_visible():
                return "verification"
        for node in page.locator('[role="dialog"], [class*="login-panel"], [class*="login-modal"]').all()[:8]:
            if node.is_visible() and any(x in node.inner_text(timeout=500) for x in ("扫码登录", "验证码登录", "手机登录")):
                return "login"
    except Exception:
        pass
    return None


def _wait_for_user(page, report, cancel_event, resume_event, gate: str) -> None:
    if resume_event is not None:
        resume_event.clear()
    message = ("抖音要求安全验证，请在打开的浏览器中完成验证，再点击继续"
               if gate == "verification" else "请在打开的抖音浏览器中完成登录或确认搜索结果，再点击继续")
    _report(report, message, "waiting_user")
    deadline = time.monotonic() + USER_WAIT_SECONDS
    while time.monotonic() < deadline:
        _check_cancel(cancel_event)
        if resume_event is not None and resume_event.is_set():
            resume_event.clear()
            _report(report, "正在重新检查抖音页面")
            return
        page.wait_for_timeout(700)
        # Explicit challenges disappearing can resume without an extra click.
        if gate in ("login", "verification") and detect_gate(page) is None:
            _report(report, "登录或验证页面已关闭，正在继续检查")
            return
    raise DouyinBrowserError("等待登录或验证超时，任务已保存；完成登录后可重试", "user_timeout")


def _observe_responses(page, items: dict[str, dict[str, Any]], search: bool):
    def on_response(response):
        try:
            parsed = urlparse(response.url)
            if parsed.hostname not in {"www.douyin.com", "douyin.com", "www.iesdouyin.com"}:
                return
            if search and "search" not in parsed.path.lower():
                return
            if not search and not any(x in parsed.path.lower() for x in ("aweme", "detail", "search")):
                return
            if "json" not in response.headers.get("content-type", "").lower():
                return
            if int(response.headers.get("content-length") or 0) > 10_000_000:
                return
            for item in extract_items(response.json()):
                items[str(item["aweme_id"])] = item
        except Exception:
            # A non-JSON/aborted/background response is not a task failure.
            return
    page.on("response", on_response)
    return on_response


def _remember(items, context, page) -> None:
    try:
        cookies = context.cookies(["https://www.douyin.com", "https://www.iesdouyin.com"])
        user_agent = page.evaluate("navigator.userAgent")
    except Exception:
        cookies, user_agent = [], ""
    now = time.monotonic()
    with _CACHE_LOCK:
        expired = [key for key, (stamp, _) in _DETAIL_CACHE.items() if now - stamp >= _CACHE_TTL]
        for key in expired:
            _DETAIL_CACHE.pop(key, None)
        for work_id, item in items.items():
            _DETAIL_CACHE[work_id] = (now, {
                "item": copy.deepcopy(item), "cookies": copy.deepcopy(cookies),
                "user_agent": user_agent,
            })
        while len(_DETAIL_CACHE) > 100:
            _DETAIL_CACHE.pop(next(iter(_DETAIL_CACHE)))


def _navigate(page, url: str) -> None:
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
    except Exception as exc:
        # A slow resource must not discard a usable, already committed page.
        if not page.url.startswith("https://www.douyin.com"):
            raise DouyinBrowserError("抖音页面打开失败，请检查网络后重试", "navigation_failed") from exc


def search_douyin(query, limit=5, report=None, cancel_event=None, resume_event=None):
    query = str(query or "").strip()
    if not query or len(query) > 128:
        raise ValueError("搜索词需为 1–128 个字符")
    limit = int(limit)
    if not 1 <= limit <= 20:
        raise ValueError("每次搜索数量需为 1–20")
    _check_cancel(cancel_event)
    url = f"https://www.douyin.com/search/{quote(query, safe='')}?type=video"
    with browser_session(report, cancel_event) as (context, page):
        items: dict[str, dict[str, Any]] = {}
        _observe_responses(page, items, search=True)
        _navigate(page, url)
        _report(report, "正在读取抖音搜索结果")
        candidates: dict[str, dict[str, Any]] = {}
        deadline = time.monotonic() + SEARCH_TIMEOUT_SECONDS
        unchanged = 0
        last_count = 0
        prompted = False
        while time.monotonic() < deadline:
            _check_cancel(cancel_event)
            gate = detect_gate(page)
            if gate:
                _wait_for_user(page, report, cancel_event, resume_event, gate)
                deadline = time.monotonic() + SEARCH_TIMEOUT_SECONDS
                if "/search/" not in page.url:
                    _navigate(page, url)
                continue
            for item in items.values():
                record = candidate_from_item(item)
                candidates[record["id"]] = record
            try:
                for record in extract_candidates_from_links(page.evaluate(_LINKS_SCRIPT)):
                    candidates.setdefault(record["id"], record)
            except Exception:
                pass
            if len(candidates) >= limit:
                break
            if len(candidates) > last_count:
                _report(report, f"已发现 {len(candidates)} 个作品，继续检查结果")
                unchanged = 0
                last_count = len(candidates)
            else:
                unchanged += 1
            if candidates and unchanged >= 6:
                break
            if not candidates:
                try:
                    body = page.locator("body").inner_text(timeout=1500)
                except Exception:
                    body = ""
                if any(x in body for x in ("暂无搜索结果", "没有找到相关", "未找到相关", "换个关键词试试")):
                    _report(report, "抖音未返回匹配作品，请调整关键词")
                    return []
                if unchanged >= 18 and not prompted:
                    prompted = True
                    _wait_for_user(page, report, cancel_event, resume_event, "unknown")
                    deadline = time.monotonic() + SEARCH_TIMEOUT_SECONDS
                    unchanged = 0
                    continue
            # Scroll the results under the pointer; the page may use a nested
            # scrolling panel rather than document.body.
            page.mouse.move(850, 650)
            page.mouse.wheel(0, 700)
            page.wait_for_timeout(900)
        if not candidates:
            raise DouyinBrowserError("未读到可确认的抖音作品链接，请检查浏览器中的登录、验证或搜索结果", "no_results")
        _remember(items, context, page)
        result = list(candidates.values())[:limit]
        _report(report, f"已获取 {len(result)} 个真实作品链接，等待选择下载")
        return result


def _result_from_cached(cached: dict[str, Any], url: str) -> dict[str, Any]:
    result = DouyinParser().result_from_item(cached["item"], url, url)
    result["_browser_cookies"] = copy.deepcopy(cached.get("cookies") or [])
    result["_request_headers"] = {"User-Agent": cached.get("user_agent") or "", "Referer": "https://www.douyin.com/"}
    return result


def resolve_douyin(url, report=None, cancel_event=None, resume_event=None):
    """Resolve the selected work, never a recommendation found on its page."""
    url = str(url or "").strip()
    identity = work_identity(url)
    if not identity:
        extracted = DouyinParser().extract_url_from_share_text(url)
        if not extracted:
            raise ValueError("请输入有效的抖音作品链接")
        url = extracted
        identity = work_identity(url)
        if not identity and urlparse(url).hostname != "v.douyin.com":
            raise ValueError("无法识别抖音作品链接")
    work_id = identity[1] if identity else None
    _check_cancel(cancel_event)
    if work_id:
        with _CACHE_LOCK:
            cached = _DETAIL_CACHE.get(work_id)
            if cached and time.monotonic() - cached[0] < _CACHE_TTL:
                return _result_from_cached(cached[1], url)
    with browser_session(report, cancel_event) as (context, page):
        items: dict[str, dict[str, Any]] = {}
        _observe_responses(page, items, search=False)
        _navigate(page, url)
        _report(report, "正在同一登录配置中读取作品详情")
        deadline = time.monotonic() + RESOLVE_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            _check_cancel(cancel_event)
            if not work_id:
                landed = work_identity(page.url)
                if landed:
                    work_id = landed[1]
            gate = detect_gate(page)
            if gate:
                _wait_for_user(page, report, cancel_event, resume_event, gate)
                deadline = time.monotonic() + RESOLVE_TIMEOUT_SECONDS
                continue
            try:
                for item in extract_items(page.evaluate(_STATE_SCRIPT)):
                    items[str(item["aweme_id"])] = item
            except Exception:
                pass
            if work_id and work_id in items:
                _remember({work_id: items[work_id]}, context, page)
                with _CACHE_LOCK:
                    result = _result_from_cached(_DETAIL_CACHE[work_id][1], url)
                result["final_url"] = page.url
                return result
            page.wait_for_timeout(700)
        raise DouyinBrowserError("已打开作品，但没有读到该作品的可下载信息；可能需要登录、作品不可见或页面规则已变化", "detail_unavailable")
