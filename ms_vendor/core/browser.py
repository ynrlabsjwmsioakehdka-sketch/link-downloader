"""Small, optional browser bridge used by browser-sensitive adapters.

The desktop app deliberately keeps browser automation behind this module.  A
platform adapter can ask for the rendered DOM without knowing whether the
machine has Edge, Chrome, or a bundled Playwright browser.  If no browser is
available the caller can fall back to its normal HTTP implementation.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any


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
    cookies: tuple[dict[str, Any], ...] = ()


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
    """Use an app-owned profile so an open personal Edge profile is untouched.

    Logins saved in this profile (Yuanbao, Bilibili, WeChat article
    verification) must survive Windows temp-file cleanup, so the durable
    location is %LOCALAPPDATA%.  The temp tree is only a fallback for managed
    machines that deny writes there.  An existing temp profile (including a
    login the user already completed) is migrated once.
    """

    override = os.environ.get("DOWNLOADER_BROWSER_PROFILE")
    if override:
        return Path(override).expanduser()

    legacy = Path(tempfile.gettempdir()) / "material-downloader" / "browser-profile"
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if not local_app_data:
            return legacy
        durable = Path(local_app_data) / "material-downloader" / "browser-profile"
    else:
        durable = Path.home() / ".material-downloader" / "browser-profile"

    try:
        durable.mkdir(parents=True, exist_ok=True)
        probe = durable / f".write-test-{os.getpid()}"
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
    except OSError:
        return legacy

    _migrate_legacy_profile(legacy, durable)
    return durable


def _migrate_legacy_profile(legacy: Path, durable: Path) -> None:
    """Move an existing temp profile to the durable location, best effort."""

    try:
        has_content = any(legacy.iterdir())
    except OSError:
        return
    if not has_content:
        return
    try:
        if any(durable.iterdir()):
            return  # Durable profile already in use; leave it alone.
        for child in legacy.iterdir():
            shutil.move(str(child), str(durable / child.name))
        try:
            legacy.rmdir()
        except OSError:
            pass
    except OSError:
        return


def launch_persistent_with_retry(playwright, profile: Path, options: dict[str, Any], attempts: int = 3):
    """Launch the persistent browser, retrying transient instant-exit failures.

    Edge occasionally exits right after spawn while the debugging pipe is
    being handed over (observed intermittently on busy desktops; the same
    profile launches fine on retry).  A short retry with a stale-process
    sweep turns that flake into an occasional one-second delay.  The sweep
    only ever touches processes using OUR profile directory.
    """

    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            return playwright.chromium.launch_persistent_context(str(profile), **options)
        except Exception as exc:  # playwright raises several error types
            last_error = exc
            _terminate_stale_browser_processes(options.get("executable_path"), profile)
            if attempt + 1 < attempts:
                threading.Event().wait(1.0 + attempt)
    raise BrowserLaunchError(
        "浏览器启动失败（已重试）。请关闭多余的 Edge/Chrome 窗口后重试。"
        f"原始错误：{type(last_error).__name__}: {str(last_error).splitlines()[0][:200]}"
    ) from last_error


def _terminate_stale_browser_processes(executable: str | None, profile: Path) -> None:
    """Kill only leftover browser processes bound to our own profile dir."""

    if os.name != "nt":
        return
    binary = Path(executable or "msedge.exe").name
    marker = str(profile).replace("'", "''")
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='%s'\" | "
        "Where-Object { $_.CommandLine -like '*%s*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        % (binary, marker)
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return


def render_page_html(
    url: str,
    *,
    timeout_ms: int = 60_000,
    visible: bool = True,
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
            "未安装 Playwright，已跳过浏览器抓取；请运行 pip install -r requirements.txt"
        ) from exc

    executable = find_edge_executable()
    profile = (user_data_dir or default_browser_profile()).expanduser()
    try:
        profile.mkdir(parents=True, exist_ok=True)
    except OSError:
        # A caller-provided profile should be honoured when possible, but a
        # stale/locked path must not make WeChat extraction unusable.
        fallback = Path(tempfile.gettempdir()) / "material-downloader" / "browser-profile"
        fallback.mkdir(parents=True, exist_ok=True)
        profile = fallback
    launch_options: dict[str, Any] = {
        "headless": not visible,
        "locale": "zh-CN",
        "viewport": {"width": 1440, "height": 1000},
        "args": ["--disable-blink-features=AutomationControlled"],
    }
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
                        raise BrowserRenderError(f"{hint}：{exc}") from exc

                    # The browser-based open-source WeChat downloaders all do
                    # this for a reason: images are commonly lazy-loaded and
                    # only receive their real CDN URL after scrolling.
                    for _ in range(5):
                        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                        page.wait_for_timeout(280)
                    page.evaluate("window.scrollTo(0, 0)")
                    page.wait_for_timeout(500)
                    html = page.content()
                    cookies = tuple(context.cookies())
                    return RenderedPage(
                        html=html,
                        final_url=page.url,
                        title=page.title(),
                        cookies=cookies,
                    )
                finally:
                    context.close()
    except BrowserRenderError:
        raise
    except Exception as exc:
        raise BrowserRenderError(f"浏览器打开文章失败：{exc}") from exc
