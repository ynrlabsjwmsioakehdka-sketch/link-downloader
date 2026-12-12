"""Small, optional browser bridge used by browser-sensitive adapters.

The desktop app deliberately keeps browser automation behind this module.  A
platform adapter can ask for the rendered DOM without knowing whether the
machine has Edge, Chrome, or a bundled Playwright browser.  If no browser is
available the caller can fall back to its normal HTTP implementation.
"""

from __future__ import annotations

import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


_BROWSER_LOCK = threading.Lock()


class BrowserRenderError(RuntimeError):
    """Raised when a page cannot be rendered in the local browser."""


class BrowserLaunchError(RuntimeError):
    """Raised when the local browser cannot be started at all."""


@dataclass(frozen=True)
class RenderedPage:
    html: str
    final_url: str
    title: str = ""
    media_urls: tuple[str, ...] = ()


def _wechat_video(page_url, response):
    """Allow only article media from the WeChat video CDN in this visible tab."""
    if urlsplit(page_url).hostname != "mp.weixin.qq.com" or response.status not in (200, 206):
        return None
    parts = urlsplit(response.url)
    if (parts.scheme == "https" and parts.netloc == "mpvideo.qpic.cn"
            and parts.path.lower().endswith(".mp4")
            and response.headers.get("content-type", "").partition(";")[0].lower() == "video/mp4"):
        return response.url
    return None


def find_edge_executable() -> str | None:
    """Return a locally installed Chromium executable, preferring Edge."""

    candidates = [
        os.environ.get("DOWNLOADER_EDGE_PATH"),
        os.environ.get("PLAYWRIGHT_EDGE_PATH"),
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.extend(
            [
                str(Path(local_app_data) / "Microsoft/Edge/Application/msedge.exe"),
                str(Path(local_app_data) / "Google/Chrome/Application/chrome.exe"),
            ]
        )

    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate))
    return None


def default_browser_profile() -> Path:
    """Use a dedicated profile, never open another application's account store."""
    root = os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share"
    return Path(root) / "WanxiangDownloader" / "wechat-browser"


def launch_persistent_with_retry(playwright, profile: Path, options: dict[str, Any], attempts: int = 3):
    """Retry startup briefly without terminating any existing browser process."""
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            return playwright.chromium.launch_persistent_context(str(profile), **options)
        except Exception as exc:  # playwright raises several error types
            last_error = exc
            if attempt + 1 < attempts:
                threading.Event().wait(1.0 + attempt)
    raise BrowserLaunchError(
        "浏览器启动失败（已重试）。请关闭多余的 Edge/Chrome 窗口后重试。"
        f"错误类型：{type(last_error).__name__}"
    ) from last_error


def render_page_html(
    url: str,
    *,
    timeout_ms: int = 60_000,
    visible: bool = True,
    proxy: str = "",
    user_data_dir: Path | None = None,
) -> RenderedPage:
    """Open ``url`` in a persistent local browser and return the rendered DOM.

    The persistent profile is intentional: when WeChat shows a login or
    verification page, the user can complete it once and the next parse keeps
    the session.  No remote browser or third-party extraction service is used.
    """

    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # pragma: no cover - depends on optional install
        raise BrowserRenderError(
            "未安装 Playwright，已跳过浏览器抓取；请运行 pip install -r requirements-material.txt"
        ) from exc

    executable = find_edge_executable()
    profile = (user_data_dir or default_browser_profile()).expanduser()
    try:
        profile.mkdir(parents=True, exist_ok=True)
    except OSError:
        # A caller-provided profile should be honoured when possible, but a
        # stale/locked path must not make WeChat extraction unusable.
        fallback = Path(tempfile.gettempdir()) / "WanxiangDownloader" / "browser-profile"
        fallback.mkdir(parents=True, exist_ok=True)
        profile = fallback
    launch_options: dict[str, Any] = {
        "headless": not visible,
        "locale": "zh-CN",
        "viewport": {"width": 1440, "height": 1000},
    }
    if proxy:
        launch_options["proxy"] = {"server": proxy}
    if executable:
        launch_options["executable_path"] = executable

    selectors = (
        "#js_content, .rich_media_content, #img-content, "
        ".rich_media_area_primary_inner, main .rich_media_content"
    )
    try:
        # A persistent Chromium profile cannot be opened by two processes at
        # once.  Serializing this small critical section also makes accidental
        # double-clicks in the UI deterministic.
        with _BROWSER_LOCK:
            with sync_playwright() as playwright:
                context = launch_persistent_with_retry(playwright, profile, launch_options)
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    media_urls = {}

                    def remember(response):
                        video = _wechat_video(page.url, response)
                        if video:
                            media_urls[video] = None

                    if visible and urlsplit(url).hostname == "mp.weixin.qq.com":
                        page.on("response", remember)
                    page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                    # WeChat lazy-loads article images and sometimes swaps its
                    # content root after a verification redirect.
                    try:
                        page.wait_for_selector(selectors, timeout=timeout_ms)
                    except PlaywrightError as exc:
                        body_text = ""
                        try:
                            body_text = page.locator("body").inner_text(timeout=2_000)
                        except Exception:
                            pass
                        hint = (
                            "页面可能要求在打开的浏览器窗口中完成登录/验证后重试"
                            if body_text
                            else "页面没有返回可识别的文章正文"
                        )
                        raise BrowserRenderError(hint) from exc

                    # The browser-based open-source WeChat downloaders all do
                    # this for a reason: images are commonly lazy-loaded and
                    # only receive their real CDN URL after scrolling.
                    for step in range(1, 7):
                        page.evaluate("(step) => window.scrollTo(0, document.body.scrollHeight * step / 6)", step)
                        page.wait_for_timeout(280)
                    page.evaluate("window.scrollTo(0, 0)")
                    page.wait_for_timeout(500)
                    html = page.content()
                    return RenderedPage(
                        html=html,
                        final_url=page.url,
                        title=page.title(),
                        media_urls=tuple(media_urls),
                    )
                finally:
                    context.close()
    except BrowserRenderError:
        raise
    except Exception as exc:
        raise BrowserRenderError(f"浏览器打开文章失败（{type(exc).__name__}）") from exc
