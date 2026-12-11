"""Bilibili adapter powered by yt-dlp with an anonymous-API safety net.

All Bilibili-specific authentication and retry policy lives here.  This is
intentional: the platform changes its page/API behaviour independently from
the rest of the desktop shell.

Risk-control notes (observed 2026-09):
- ``www.bilibili.com`` webpage HTML rejects non-browser TLS fingerprints
  with HTTP 412, which breaks direct yt-dlp/requests page scraping.  The
  JSON APIs under ``api.bilibili.com`` still answer anonymous clients that
  present ``buvid3``/``buvid4`` fingerprint cookies, so the fallback path
  never touches the webpage host.
- Anonymous playurl answers cap out around 720P; 1080P requires SESSDATA.
- Edge/Chrome lock their cookie SQLite databases while running, so
  ``cookiesfrombrowser`` only works after the browser fully exits.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from ms_vendor.core.files import platform_output_dir, safe_filename, unique_path
from ms_vendor.core.tasks import TaskContext
from ms_vendor.platform_adapters.base import PlatformAdapter


class BilibiliAdapter(PlatformAdapter):
    platform_id = "bilibili"
    name = "哔哩哔哩"
    short_name = "B站"
    description = (
        "解析公开视频并自动合并音视频；未登录约 720P，登录后可到 1080P。"
    )
    placeholder = "粘贴 B 站视频链接或分享文案，例如：https://www.bilibili.com/video/BV..."
    folder_name = "哔哩哔哩"
    accent = "#00aeec"
    download_label = "下载视频"
    options = [
        {
            "id": "quality",
            "type": "select",
            "label": "画质上限",
            "default": "best",
            "choices": [
                {"value": "best", "label": "最高可用"},
                {"value": "1080", "label": "1080P"},
                {"value": "720", "label": "720P"},
                {"value": "480", "label": "480P"},
            ],
        },
        {
            "id": "cookie_browser",
            "type": "select",
            "label": "登录状态（1080P 需要登录）",
            "default": "app",
            "choices": [
                {"value": "app", "label": "应用内浏览器登录（推荐）"},
                {"value": "edge", "label": "读取 Edge 登录状态（需完全退出 Edge）"},
                {"value": "chrome", "label": "读取 Chrome 登录状态（需完全退出 Chrome）"},
                {"value": "none", "label": "不读取浏览器"},
            ],
        },
    ]

    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": self._browser_user_agent(),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
            }
        )
        self._app_cookie_file: Path | None = None

    _url_pattern = re.compile(
        r"https?://(?:(?:www|m)\.)?bilibili\.com/video/(?:BV[\w]+|av\d+)[^\s]*"
        r"|https?://b23\.tv/[A-Za-z0-9]+",
        re.IGNORECASE,
    )

    def can_handle(self, text: str) -> bool:
        return bool(self._url_pattern.search(text or ""))

    def _extract_url(self, text: str) -> str:
        match = self._url_pattern.search(text or "")
        if not match:
            raise ValueError("没有识别到有效的 B 站视频链接")
        return match.group(0).rstrip("。，,;；!！?？)]}")

    @staticmethod
    def _yt_dlp():
        try:
            import yt_dlp
        except ImportError as exc:
            raise RuntimeError("缺少 yt-dlp，请重新安装 requirements.txt 中的依赖") from exc
        return yt_dlp

    @staticmethod
    def _browser_user_agent() -> str:
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0"
        )

    def _build_ydl_options(
        self,
        *,
        cookie_browser: str = "none",
        cookiefile: Path | None = None,
        skip_download: bool = False,
        **overrides: Any,
    ) -> dict[str, Any]:
        """Build one consistent yt-dlp profile for parse and download.

        Bilibili authenticated streams commonly require the same browser
        cookies, user-agent and referer.  Keeping these options in one helper
        means future extractor fixes stay local to this adapter.
        """

        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "extract_flat": False,
            "retries": 10,
            "fragment_retries": 10,
            "extractor_retries": 3,
            "socket_timeout": 30,
            "concurrent_fragment_downloads": 4,
            "http_headers": {
                "User-Agent": self._browser_user_agent(),
                # Bilibili's risk-control layer currently rejects the WBI
                # metadata request with HTTP 412 unless it looks like a
                # same-origin browser request.  yt-dlp propagates these
                # headers to both extraction and media requests.
                "Origin": "https://www.bilibili.com",
                "Referer": "https://www.bilibili.com/",
                "Accept-Language": "zh-CN,zh;q=0.9",
            },
        }
        if skip_download:
            options["skip_download"] = True
        if cookiefile:
            options["cookiefile"] = str(cookiefile)
        elif cookie_browser in {"edge", "chrome"}:
            options["cookiesfrombrowser"] = (cookie_browser,)
        options.update(overrides)
        return options

    def _app_login_cookie_file(self) -> Path | None:
        """Return a cookie file from the app-profile browser login.

        The login window only opens once; later parses and downloads reuse
        the persisted SESSDATA until it expires.  Returns ``None`` when the
        user did not log in.
        """

        if self._app_cookie_file and self._app_cookie_file.exists():
            return self._app_cookie_file
        from ms_vendor.core.video_browser import read_bilibili_cookies

        cookies = read_bilibili_cookies()
        self._apply_login_cookies(cookies)
        self._app_cookie_file = self._write_cookie_file(cookies)
        return self._app_cookie_file

    def _apply_login_cookies(self, cookies: list[dict[str, Any]]) -> None:
        for cookie in cookies or []:
            name = cookie.get("name")
            value = cookie.get("value")
            if not name or not value:
                continue
            try:
                self.session.cookies.set(
                    name,
                    value,
                    domain=cookie.get("domain") or ".bilibili.com",
                    path=cookie.get("path") or "/",
                )
            except ValueError:
                continue

    @staticmethod
    def _write_cookie_file(cookies: list[dict[str, Any]]) -> Path | None:
        """Persist Playwright cookies in Netscape format for yt-dlp."""

        rows = ["# Netscape HTTP Cookie File", "# Written by 万象素材台"]
        for cookie in cookies or []:
            name = cookie.get("name")
            value = cookie.get("value")
            if not name or value is None:
                continue
            domain = cookie.get("domain") or ".bilibili.com"
            include_subdomain = "TRUE" if domain.startswith(".") else "FALSE"
            path = cookie.get("path") or "/"
            secure = "TRUE" if cookie.get("secure") else "FALSE"
            expires = int(cookie.get("expires") or 0) or 2147483647
            rows.append(
                f"{domain}\t{include_subdomain}\t{path}\t{secure}\t{expires}\t{name}\t{value}"
            )
        if len(rows) <= 2:
            return None
        descriptor, raw_path = tempfile.mkstemp(
            prefix="bili-cookies-", suffix=".txt"
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write("\n".join(rows) + "\n")
        return Path(raw_path)

    def _ensure_buvid_cookies(self) -> None:
        """Seed anonymous fingerprint cookies so playurl answers without 412."""

        if self.session.cookies.get("buvid3", domain=".bilibili.com"):
            return
        try:
            response = self.session.get(
                "https://api.bilibili.com/x/frontend/finger/spi",
                timeout=(10, 20),
            )
            payload = response.json()
        except (requests.RequestException, ValueError):
            return
        data = payload.get("data") or {}
        buvid3 = data.get("b_3") or ""
        buvid4 = data.get("b_4") or ""
        if buvid3:
            self.session.cookies.set("buvid3", buvid3, domain=".bilibili.com")
        if buvid4:
            self.session.cookies.set("buvid4", buvid4, domain=".bilibili.com")

    _video_id_pattern = re.compile(
        r"/video/(BV[\w]+|av\d+)", re.IGNORECASE
    )

    @classmethod
    def _extract_video_ids(cls, url: str) -> tuple[str, str, int]:
        """Return (bvid, aid, page_number) from a canonical video URL."""

        match = cls._video_id_pattern.search(url)
        if not match:
            raise ValueError(f"没有识别到 B 站视频编号：{url}")
        token = match.group(1)
        bvid = token if token.upper().startswith("BV") else ""
        aid = token[2:] if token.lower().startswith("av") else ""
        page_no = 1
        for key, value in parse_qsl(urlsplit(url).query):
            if key == "p" and value.isdigit():
                page_no = max(1, int(value))
                break
        return bvid, aid, page_no

    def _view_api(self, bvid: str, aid: str) -> dict[str, Any]:
        params = {"bvid": bvid} if bvid else {"avid": aid}
        response = self.session.get(
            "https://api.bilibili.com/x/web-interface/view",
            params=params,
            headers=self._request_headers("https://www.bilibili.com/"),
            timeout=(10, 40),
        )
        response.raise_for_status()
        payload = response.json()
        if int(payload.get("code", -1)) != 0:
            raise ValueError(
                str(payload.get("message") or "B 站视频信息接口没有返回数据")
            )
        return payload.get("data") or {}

    def _playurl_api(
        self,
        bvid: str,
        aid: str,
        cid: str,
        quality: str,
        referer: str,
    ) -> dict[str, Any]:
        qn = {"1080": "80", "720": "64", "480": "32"}.get(quality, "80")
        response = self.session.get(
            "https://api.bilibili.com/x/player/playurl",
            params={
                **({"bvid": bvid} if bvid else {"avid": aid}),
                "cid": cid,
                "qn": qn,
                "fnval": "4048",
                "fnver": "0",
                "fourk": "1",
            },
            headers=self._request_headers(referer),
            timeout=(10, 40),
        )
        response.raise_for_status()
        payload = response.json()
        if int(payload.get("code", -1)) != 0:
            raise ValueError(
                str(payload.get("message") or "B 站公开播放接口未返回可用流")
            )
        return payload.get("data") or {}

    def _request_headers(self, referer: str | None = None) -> dict[str, str]:
        return {
            "User-Agent": self._browser_user_agent(),
            "Referer": referer or "https://www.bilibili.com/",
            "Origin": "https://www.bilibili.com",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Accept": "application/json, text/plain, */*",
        }

    @staticmethod
    def _canonical_url(url: str) -> str:
        """Drop share-tracking parameters while preserving the selected page."""

        parts = urlsplit(url)
        if not parts.query:
            return url
        kept = [(key, value) for key, value in parse_qsl(parts.query) if key == "p"]
        return urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urlencode(kept), "")
        )

    def _parse_public_fallback(
        self,
        url: str,
        options: dict[str, Any],
        previous_errors: list[str],
    ) -> dict[str, Any]:
        """Parse metadata and streams through the anonymous Bilibili JSON APIs.

        Bilibili's risk-control layer rejects webpage fetches from non-browser
        TLS stacks with HTTP 412, so this path never touches
        ``www.bilibili.com``.  It seeds ``buvid3``/``buvid4`` fingerprint
        cookies, then reads metadata from ``x/web-interface/view`` and DASH
        streams from ``x/player/playurl``.  Without login the stream caps out
        around 720P; SESSDATA (app-login cookies) unlocks 1080P.
        """

        self._ensure_buvid_cookies()
        bvid, aid, page_no = self._extract_video_ids(url)
        view = self._view_api(bvid, aid)
        cid = str(view.get("cid") or "")
        page_title_suffix = ""
        if page_no > 1:
            pages = view.get("pages") or []
            selected = next(
                (item for item in pages if int(item.get("page") or 1) == page_no),
                None,
            )
            if not selected:
                raise ValueError(f"B 站视频没有第 {page_no} 分 P")
            cid = str(selected.get("cid") or "")
            page_title_suffix = f" P{page_no} {selected.get('part') or ''}".rstrip()
        if not cid:
            raise ValueError("B 站视频信息接口缺少分 P 编号")

        source_url = self._canonical_url(url)
        quality = str(options.get("quality") or "best")
        play_data = self._playurl_api(bvid, aid, cid, quality, source_url)
        streams = self._select_public_streams(play_data, quality)
        if not streams.get("video_url"):
            raise ValueError("B 站公开播放接口没有返回视频流")
        streams["referer"] = source_url

        owner = view.get("owner") or {}
        work_id = str(view.get("bvid") or bvid or f"av{view.get('aid')}" or "")
        errors = [item for item in previous_errors if item]
        warnings = []
        if any("412" in item for item in errors):
            warnings.append("B 站网页风控暂时拦截了直连，已改用公开接口解析")
        elif errors:
            warnings.append(f"yt-dlp 原因：{errors[-1][:240]}")
        locked_browser = any(
            "Could not copy Chrome cookie database" in item or "PermissionError" in item
            for item in errors
        )
        if locked_browser:
            warnings.append(
                "Edge/Chrome 正在运行并占用 Cookie 数据库，未读取到登录状态"
            )
        if not self.session.cookies.get("SESSDATA", domain=".bilibili.com"):
            warnings.append(
                "未登录画质约 720P：完全退出 Edge/Chrome 后重试，或改用"
                "「应用内浏览器登录」可获取 1080P"
            )

        title = f"{view.get('title') or 'B站视频'}{page_title_suffix}"
        pages = view.get("pages") or []
        duration = 0
        if len(pages) >= page_no:
            duration = int(pages[page_no - 1].get("duration") or 0)
        elif view.get("duration"):
            duration = int(view.get("duration"))
        return {
            "success": True,
            "platform": self.platform_id,
            "content_type": "video",
            "work_id": work_id,
            "title": title,
            "author": owner.get("name") or "未知 UP 主",
            "cover": view.get("pic"),
            "asset_count": 1,
            "assets": [
                {
                    "type": "video",
                    "index": 1,
                    "url": source_url,
                    "preview_url": view.get("pic"),
                    "filename": f"{safe_filename(title or work_id)}.mp4",
                    "width": streams.get("width"),
                    "height": streams.get("height"),
                    "duration": duration,
                    "source": "bilibili-public-api",
                    "is_original": True,
                }
            ],
            "source_url": source_url,
            "final_url": source_url,
            "quality": (
                f"最高 {streams.get('height')}P"
                if streams.get("height")
                else "公开接口自动选择"
            ),
            "warnings": warnings,
            "_public_streams": streams,
        }

    @staticmethod
    def _select_public_streams(
        play_data: dict[str, Any],
        quality: str,
    ) -> dict[str, Any]:
        dash = play_data.get("dash") or {}
        videos = [
            item
            for item in dash.get("video") or []
            if item.get("baseUrl") or item.get("base_url")
        ]
        audios = [
            item
            for item in dash.get("audio") or []
            if item.get("baseUrl") or item.get("base_url")
        ]
        max_height = int(quality) if quality.isdigit() else None
        if max_height:
            eligible = [
                item
                for item in videos
                if int(item.get("height") or 0) <= max_height
            ]
            if eligible:
                videos = eligible
        videos.sort(
            key=lambda item: (
                int(item.get("height") or 0),
                int(item.get("bandwidth") or 0),
            ),
            reverse=True,
        )
        audios.sort(key=lambda item: int(item.get("bandwidth") or 0), reverse=True)
        if videos:
            video = videos[0]
            video_url = video.get("baseUrl") or video.get("base_url")
            audio_url = ""
            if audios:
                audio_url = (
                    audios[0].get("baseUrl")
                    or audios[0].get("base_url")
                    or ""
                )
            return {
                "video_url": video_url,
                "audio_url": audio_url,
                "width": video.get("width"),
                "height": video.get("height"),
                "video_size": video.get("size"),
                "audio_size": audios[0].get("size") if audios else 0,
            }

        durls = play_data.get("durl") or []
        if durls and durls[0].get("url"):
            return {
                "video_url": durls[0]["url"],
                "audio_url": "",
                "width": None,
                "height": play_data.get("quality"),
                "video_size": durls[0].get("size"),
                "audio_size": 0,
            }
        return {}

    def parse(
        self,
        share_text: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = self._canonical_url(self._extract_url(share_text))
        yt_dlp = self._yt_dlp()
        adapter_options = options or {}
        cookie_browser = str(
            adapter_options.get("cookie_browser") or "none"
        ).lower()

        # Attempts are (yt-dlp cookie mode, cookiefile) pairs.  A no-cookie
        # retry still handles public videos and is more useful than failing
        # solely because the SQLite cookie DB was busy or risk control
        # rejected the authenticated request.
        app_cookie_file: Path | None = None
        warnings: list[str] = []
        if cookie_browser == "app":
            try:
                app_cookie_file = self._app_login_cookie_file()
            except Exception as exc:
                warnings.append(f"应用内浏览器登录未完成：{exc}")
        attempts: list[tuple[str, Path | None]] = []
        if cookie_browser in {"edge", "chrome"}:
            attempts.append((cookie_browser, None))
            attempts.append(("none", None))
        elif cookie_browser == "app":
            if app_cookie_file:
                attempts.append(("app", app_cookie_file))
            attempts.append(("none", None))
        else:
            attempts.append(("none", None))

        info = None
        errors: list[str] = []
        used_cookie_browser = "none"
        for attempt, cookie_file in attempts:
            ydl_options = self._build_ydl_options(
                cookie_browser=attempt,
                cookiefile=cookie_file,
                skip_download=True,
            )
            try:
                with yt_dlp.YoutubeDL(ydl_options) as downloader:
                    info = downloader.extract_info(url, download=False)
                used_cookie_browser = attempt
                break
            except Exception as exc:
                errors.append(str(exc))
        if info is None:
            try:
                fallback = self._parse_public_fallback(url, adapter_options, errors)
            except Exception as fallback_error:
                browser_hint = ""
                if cookie_browser in {"edge", "chrome"}:
                    browser_hint = (
                        "；Edge/Chrome 正在占用 Cookie 数据库，请完全退出浏览器后重试"
                    )
                elif cookie_browser == "app" and not app_cookie_file:
                    browser_hint = (
                        "；可在保存设置中先完成应用内浏览器登录，或改选「不读取浏览器」"
                    )
                detail = errors[-1] if errors else "未返回错误信息"
                raise ValueError(
                    f"B 站视频解析失败：{detail}；公开接口回退也失败："
                    f"{fallback_error}{browser_hint}"
                ) from None
            if warnings:
                fallback = dict(fallback)
                fallback["warnings"] = list(fallback.get("warnings") or []) + warnings
            return fallback

        if not info:
            raise ValueError("B 站没有返回可下载的视频信息")
        if info.get("_type") == "playlist":
            entries = [entry for entry in info.get("entries") or [] if entry]
            if not entries:
                raise ValueError("该链接没有可下载的视频分集")
            info = entries[0]

        formats = info.get("formats") or []
        heights = [
            int(item.get("height") or 0)
            for item in formats
            if item.get("vcodec") not in {None, "none"}
        ]
        max_height = max(heights, default=int(info.get("height") or 0))
        work_id = str(info.get("id") or "")
        source_url = info.get("webpage_url") or url
        if cookie_browser in {"edge", "chrome"} and used_cookie_browser == "none":
            warnings.append("读取浏览器登录状态失败，已回退为公开页面解析")
        return {
            "success": True,
            "platform": self.platform_id,
            "content_type": "video",
            "work_id": work_id,
            "title": info.get("title") or f"B站视频 {work_id}",
            "author": info.get("uploader") or info.get("channel") or "未知 UP 主",
            "cover": info.get("thumbnail"),
            "asset_count": 1,
            "assets": [
                {
                    "type": "video",
                    "index": 1,
                    "url": source_url,
                    "preview_url": info.get("thumbnail"),
                    "filename": f"{safe_filename(info.get('title') or work_id)}.mp4",
                    "width": info.get("width"),
                    "height": max_height or info.get("height"),
                    "duration": info.get("duration"),
                    "source": "yt-dlp",
                    "is_original": True,
                }
            ],
            "source_url": source_url,
            "final_url": source_url,
            "quality": f"最高 {max_height}P" if max_height else "自动选择",
            "warnings": warnings,
        }

    def _download_public_stream(
        self,
        url: str,
        path: Path,
        referer: str,
        task: TaskContext,
        label: str,
        overall_start: float,
        overall_span: float,
        total_items: int,
    ) -> None:
        response = self.session.get(
            url,
            headers=self._request_headers(referer),
            stream=True,
            timeout=(10, 90),
            allow_redirects=True,
        )
        response.raise_for_status()
        total = int(response.headers.get("Content-Length") or 0)
        downloaded = 0
        with path.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=256 * 1024):
                if not chunk:
                    continue
                handle.write(chunk)
                downloaded += len(chunk)
                ratio = downloaded / total if total else 0
                task.update(
                    percent=min(
                        98,
                        int((overall_start + overall_span * ratio) * 100),
                    ),
                    current=label,
                    current_index=1,
                    total_items=total_items,
                    downloaded_bytes=downloaded,
                    total_bytes=total,
                )
        if path.stat().st_size == 0:
            path.unlink(missing_ok=True)
            raise RuntimeError(f"{label} 返回空文件")

    def _download_public_streams(
        self,
        parsed: dict[str, Any],
        output_dir: Path,
        task: TaskContext,
    ) -> Path:
        streams = parsed.get("_public_streams") or {}
        video_url = str(streams.get("video_url") or "")
        audio_url = str(streams.get("audio_url") or "")
        if not video_url:
            raise ValueError("B 站公开接口没有返回视频流")

        target_root = platform_output_dir(output_dir, self.folder_name)
        title = safe_filename(parsed.get("title") or "B站视频")
        work_id = safe_filename(str(parsed.get("work_id") or "video"))
        base_name = safe_filename(f"{title} [{work_id}]")
        output_path = safe_filename(base_name)
        final_path = Path(unique_path(target_root / f"{output_path}.mp4"))
        video_part = target_root / f".{output_path}.video.m4s"
        audio_part = target_root / f".{output_path}.audio.m4s"
        referer = str(streams.get("referer") or parsed.get("source_url") or "")
        task.update(status="running", total_items=1, current="下载 B 站公开视频流")
        try:
            self._download_public_stream(
                video_url,
                video_part,
                referer,
                task,
                "视频流",
                0.0,
                0.78 if audio_url else 1.0,
                1,
            )
            if audio_url:
                self._download_public_stream(
                    audio_url,
                    audio_part,
                    referer,
                    task,
                    "音频流",
                    0.78,
                    0.20,
                    1,
                )
                try:
                    import imageio_ffmpeg

                    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
                except Exception as exc:
                    raise RuntimeError(
                        "缺少 FFmpeg，无法合并 B 站音视频流；请重新安装依赖"
                    ) from exc
                task.update(percent=99, current="正在合并音视频")
                subprocess.run(
                    [
                        ffmpeg,
                        "-y",
                        "-i",
                        str(video_part),
                        "-i",
                        str(audio_part),
                        "-c",
                        "copy",
                        str(final_path),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=180,
                )
            else:
                video_part.replace(final_path)
            if not final_path.exists() or final_path.stat().st_size == 0:
                raise RuntimeError("公开流下载完成，但没有生成有效 MP4")
            task.add_file(final_path)
            return target_root
        finally:
            video_part.unlink(missing_ok=True)
            audio_part.unlink(missing_ok=True)

    def download(
        self,
        parsed: dict[str, Any],
        output_dir: Path,
        options: dict[str, Any],
        task: TaskContext,
    ) -> Path:
        source_url = parsed.get("source_url") or parsed.get("final_url")
        if not source_url:
            raise ValueError("下载地址已失效，请重新解析")
        if parsed.get("_public_streams"):
            return self._download_public_streams(parsed, output_dir, task)

        target_root = platform_output_dir(output_dir, self.folder_name)
        title = safe_filename(parsed.get("title") or "B站视频")
        work_id = safe_filename(str(parsed.get("work_id") or "video"))
        base_name = safe_filename(f"{title} [{work_id}]")
        output_template = str(target_root / f"{base_name}.%(ext)s")
        quality = str(options.get("quality") or "best")
        cookie_browser = str(options.get("cookie_browser") or "none").lower()

        cookie_file: Path | None = None
        download_warnings: list[str] = []
        if cookie_browser == "app":
            try:
                cookie_file = self._app_login_cookie_file()
            except Exception as exc:
                download_warnings.append(f"应用内浏览器登录未完成：{exc}")

        format_selector = "bv*+ba/b"
        if quality.isdigit():
            format_selector = f"bv*[height<={quality}]+ba/b[height<={quality}]/b"

        try:
            import imageio_ffmpeg

            ffmpeg_location = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            ffmpeg_location = None

        def progress_hook(progress: dict[str, Any]) -> None:
            status = progress.get("status")
            if status == "downloading":
                downloaded = int(progress.get("downloaded_bytes") or 0)
                total = int(
                    progress.get("total_bytes")
                    or progress.get("total_bytes_estimate")
                    or 0
                )
                percent = min(98, int(downloaded / total * 100)) if total else 0
                task.update(
                    percent=percent,
                    current=Path(progress.get("filename") or base_name).name,
                    downloaded_bytes=downloaded,
                    total_bytes=total,
                )
            elif status == "finished":
                task.update(percent=99, current="正在合并音视频")

        ydl_options = self._build_ydl_options(
            cookie_browser=cookie_browser,
            format=format_selector,
            merge_output_format="mp4",
            outtmpl=output_template,
            windowsfilenames=True,
            progress_hooks=[progress_hook],
            overwrites=False,
        )
        if ffmpeg_location:
            ydl_options["ffmpeg_location"] = ffmpeg_location

        yt_dlp = self._yt_dlp()
        attempts = [(cookie_browser, cookie_file)]
        if cookie_browser in {"edge", "chrome"}:
            attempts.append(("none", None))
        errors: list[str] = []
        for attempt, attempt_cookie_file in attempts:
            attempt_options = dict(ydl_options)
            if attempt != cookie_browser:
                attempt_options.pop("cookiesfrombrowser", None)
                attempt_options.pop("cookiefile", None)
            elif attempt_cookie_file:
                attempt_options["cookiefile"] = str(attempt_cookie_file)
            try:
                with yt_dlp.YoutubeDL(attempt_options) as downloader:
                    downloader.download([source_url])
                if attempt != cookie_browser:
                    task.add_warning("浏览器登录状态读取失败，已回退为公开页面下载")
                for warning in download_warnings:
                    task.add_warning(warning)
                break
            except Exception as exc:
                errors.append(str(exc))
        else:
            # The metadata request may succeed while the later media request
            # is rejected by Bilibili's risk-control layer. Reuse the public
            # page/API path before surfacing the yt-dlp error so a transient
            # 412 does not become a user-visible hard failure.
            try:
                public_parsed = self._parse_public_fallback(
                    str(source_url),
                    options,
                    errors,
                )
            except Exception as fallback_error:
                public_parsed = None
                fallback_detail = str(fallback_error)
            else:
                task.add_warning(
                    "yt-dlp 媒体下载暂时失败，已切换 B 站公开页面/API 下载"
                )
                return self._download_public_streams(
                    public_parsed,
                    output_dir,
                    task,
                )
            hint = ""
            if cookie_browser == "none":
                hint = (
                    "；如需 1080P 画质，可改用「应用内浏览器登录」或读取"
                    "已退出的 Edge/Chrome 登录状态"
                )
            detail = errors[-1] if errors else "未返回错误信息"
            raise RuntimeError(f"B 站视频下载失败：{detail}{hint}") from None

        # Do not use ``Path.glob(f"{base_name}.*")`` here: titles commonly
        # contain ``[BV...]`` and glob interprets those brackets as a
        # character class, making a successfully merged file appear missing.
        # Prefer the exact merged basename so an unmerged ``.fxxxxx`` video
        # fragment is never reported as a completed download.
        candidates = sorted(
            (
                path
                for path in target_root.iterdir()
                if path.is_file()
                and path.stem == base_name
                and path.suffix.lower() not in {".part", ".ytdl", ".temp"}
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if not candidates:
            raise RuntimeError("下载流程已结束，但没有找到输出文件")

        task.add_file(candidates[0])
        return target_root
