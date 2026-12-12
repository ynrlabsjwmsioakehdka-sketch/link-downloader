"""Douyin work parser.

The parser supports regular video works and image/note works from Douyin share
text. It intentionally returns a resource list instead of a single URL so the
UI can handle videos and image albums through the same flow.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit, urlencode

import requests

from ms_vendor.core.http import TIMEOUT, metadata_session


class DouyinParser:
    """Resolve Douyin share URLs and extract downloadable assets."""

    def __init__(self) -> None:
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
                "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Connection": "keep-alive",
        }
        self.session = metadata_session()
        self.session.headers.update(self.headers)

    def extract_url_from_share_text(self, share_text: str) -> str | None:
        """Extract the first supported Douyin URL from arbitrary share text."""

        patterns = [
            r"https?://v\.douyin\.com/[A-Za-z0-9_-]+/?",
            r"https?://(?:www\.)?douyin\.com/(?:video|note)/\d+/?(?:\?[^\s<>\"'，。；！？]*)?",
            r"https?://(?:www\.)?iesdouyin\.com/share/(?:video|note)/\d+/?(?:\?[^\s<>\"'，。；！？]*)?",
            r"https?://m\.douyin\.com/share/(?:video|note)/\d+/?(?:\?[^\s<>\"'，。；！？]*)?",
        ]
        for pattern in patterns:
            match = re.search(pattern, share_text, re.I)
            if match:
                return match.group(0)
        return None

    def resolve_share_url(self, url: str) -> str:
        """Follow short-link redirects and return the final URL."""

        if urlsplit(url).hostname != "v.douyin.com":
            return url

        response = self.session.get(
            url,
            allow_redirects=True,
            timeout=TIMEOUT,
            headers=self.headers,
        )
        response.raise_for_status()
        return response.url

    def get_work_identity(self, url: str) -> tuple[str | None, str | None, str | None]:
        """Return (work_type, work_id, final_url). work_type is video or note."""

        try:
            final_url = self.resolve_share_url(url)
        except requests.RequestException:
            final_url = url

        patterns = [
            ("video", r"/(?:share/)?video/(\d+)"),
            ("note", r"/(?:share/)?note/(\d+)"),
        ]
        for work_type, pattern in patterns:
            match = re.search(pattern, final_url)
            if match:
                return work_type, match.group(1), final_url

        return None, None, final_url

    def get_video_id_from_url(self, url: str) -> str | None:
        """Backward-compatible helper for older callers."""

        work_type, work_id, _ = self.get_work_identity(url)
        return work_id if work_type == "video" else None

    def get_video_info(self, share_text: str) -> dict[str, Any]:
        """Backward-compatible alias for the unified parser."""

        return self.get_work_info(share_text)

    def get_work_info(self, share_text: str) -> dict[str, Any]:
        """Parse a Douyin video or note share and return a unified asset model."""

        result: dict[str, Any] = {
            "success": False,
            "content_type": None,
            "aweme_id": None,
            "title": None,
            "author": None,
            "cover": None,
            "assets": [],
            "asset_count": 0,
            "source_url": None,
            "final_url": None,
            "error": None,
        }

        try:
            source_url = self.extract_url_from_share_text(share_text)
            if not source_url:
                result["error"] = "无法从分享文本中提取有效的抖音链接"
                return result

            work_type, work_id, final_url = self.get_work_identity(source_url)
            result["source_url"] = source_url
            result["final_url"] = final_url

            if not work_type or not work_id:
                result["error"] = "无法识别作品类型或作品 ID，请检查链接是否有效"
                return result

            page_url = f"https://www.iesdouyin.com/share/{work_type}/{work_id}"
            with self.session.get(page_url, timeout=TIMEOUT, headers=self.headers) as response:
                if response.status_code in (401, 403, 429):
                    return dict(result, stop_fallback=True, error=(
                        "抖音请求过于频繁，请稍后重试" if response.status_code == 429 else
                        "抖音拒绝公开访问，请在抖音内确认作品是否可见"))
                response.raise_for_status()
                content = response.text
            router_data = self._extract_router_data(content)
            if not router_data:
                result["error"] = "无法从页面中提取作品数据"
                return result

            item = self._extract_first_item(router_data, work_id)
            if not item:
                # Some notes return a successful page with an app-only notice but
                # no album. App icons and suggested clips are not the shared work.
                if work_type == "note" and self._note_requires_app(router_data, work_id, content):
                    return dict(result, stop_fallback=True,
                                error="未取得图集，抖音分享页提示请在抖音内观看。请确认作品可见后重新分享")
                result["error"] = "公开分享页未返回作品数据"
                return result

            return self.result_from_item(item, source_url, final_url)

        except requests.exceptions.Timeout:
            result["error"] = "请求超时，请检查网络连接"
        except requests.exceptions.ConnectionError:
            result["error"] = "网络连接失败，请检查网络"
        except requests.RequestException as exc:
            result["error"] = f"请求失败（{type(exc).__name__}）"
        except Exception as exc:  # Keep UI-facing parser failures readable.
            result["error"] = f"解析失败（{type(exc).__name__}）"

        return result

    def result_from_item(self, item: dict[str, Any], source_url: str, final_url: str | None = None) -> dict[str, Any]:
        """Normalize the selected item obtained by HTTP or the same browser session."""
        work_id = str(item.get("aweme_id") or "")
        if not re.fullmatch(r"\d{10,25}", work_id):
            raise ValueError("作品数据缺少有效 ID")
        expected = re.search(r"/(?:share/)?(?:video|note)/(\d+)", source_url)
        if expected and expected.group(1) != work_id:
            raise ValueError("页面作品与所选链接不一致，已停止解析")
        content_type = "note" if item.get("images") else "video"
        assets = self._build_note_assets(item, work_id) if content_type == "note" else self._build_video_assets(item, work_id)
        if not assets:
            raise ValueError("所选作品未返回可下载资源")
        result = {
            "success": True, "platform": "douyin", "content_type": content_type,
            "aweme_id": work_id, "work_id": work_id,
            "title": item.get("desc") or "未命名作品",
            "author": (item.get("author") or {}).get("nickname") or "未知作者",
            "cover": self._extract_cover(item), "assets": assets, "asset_count": len(assets),
            "source_url": source_url, "final_url": final_url or source_url, "error": None,
        }
        if content_type == "video":
            result["video_url"] = assets[0]["url"]
            result["duration"] = int(assets[0].get("duration") or 0) / 1000
        result["_request_headers"] = {
            "User-Agent": self.headers["User-Agent"], "Referer": "https://www.iesdouyin.com/"
        }
        return result

    def _extract_router_data(self, html: str) -> dict[str, Any] | None:
        match = re.search(r"window\._ROUTER_DATA\s*=\s*", html, re.DOTALL)
        if not match:
            return None
        return json.JSONDecoder().raw_decode(html, match.end())[0]

    @staticmethod
    def _note_requires_app(data, work_id, content):
        values = (data.get("loaderData") or {}).values()
        if not any(isinstance(v, dict) and str(v.get("itemId")) == work_id for v in values):
            return False
        # Do not match app prompts embedded in scripts or default translations.
        visible = re.sub(r"(?is)<(script|style|template)\b[^>]*>.*?</\1\s*>|<!--.*?-->", "", content)
        visible = re.sub(r"<[^>]*>|\s+", "", visible)
        return "请尝试在抖音内观看" in visible

    def _extract_first_item(self, router_data: dict[str, Any], work_id=None) -> dict[str, Any] | None:
        loader_data = router_data.get("loaderData", {})
        for value in loader_data.values():
            if not isinstance(value, dict):
                continue
            video_info = value.get("videoInfoRes")
            if not isinstance(video_info, dict):
                continue
            item_list = video_info.get("item_list") or []
            for item in item_list:
                if isinstance(item, dict) and (not work_id or str(item.get("aweme_id")) == work_id):
                    return item
        return None

    def _build_video_assets(self, item: dict[str, Any], aweme_id: str) -> list[dict[str, Any]]:
        video_data = item.get("video") or {}
        play_addr = video_data.get("play_addr") or {}
        url_list = self._valid_urls(play_addr.get("url_list"))
        video_uri = play_addr.get("uri") or ""
        if not url_list and video_uri:
            query = urlencode({"video_id": video_uri, "ratio": "1080p", "line": 0})
            url_list.append(f"https://aweme.snssdk.com/aweme/v1/play/?{query}")
        if not url_list:
            return []
        # Only normalize the playback endpoint, never alter a signed query.
        candidates = list(dict.fromkeys([u.replace("/playwm/", "/play/", 1)
                                         if "/playwm/" in urlsplit(u).path else u
                                         for u in url_list] + url_list))

        return [
            {
                "type": "video",
                "index": 1,
                "url": candidates[0],
                "backup_urls": candidates[1:],
                "filename": f"{aweme_id}.mp4",
                "extension": ".mp4",
                "width": video_data.get("width"),
                "height": video_data.get("height"),
                "duration": video_data.get("duration"),
            }
        ]

    def _build_note_assets(self, item: dict[str, Any], aweme_id: str) -> list[dict[str, Any]]:
        assets = []
        for index, image_info in enumerate(item.get("images") or [], start=1):
            originals = self._valid_urls(image_info.get("url_list"))
            marked = self._valid_urls(image_info.get("download_url_list"))
            urls = list(dict.fromkeys(originals + marked))
            if not urls:
                continue
            assets.append({
                "type": "image", "index": index, "url": urls[0], "preview_url": urls[0],
                "original_urls": originals, "watermark_urls": marked, "backup_urls": urls[1:],
                "source": "original_cdn" if originals else "watermark_fallback",
                "is_original": bool(originals), "filename": f"{index:02d}.jpg",
                "width": image_info.get("width"), "height": image_info.get("height"),
            })
            if image_info.get("video"):
                for clip in self._build_video_assets(image_info, aweme_id):
                    clip.update(type="live", index=index, filename=f"{index:02d}.mp4")
                    assets.append(clip)
        music = item.get("music") or {}
        tracks = self._valid_urls((music.get("play_url") or {}).get("url_list"))
        if tracks and assets:
            assets.append({"type": "audio", "url": tracks[0], "backup_urls": tracks[1:],
                           "filename": "背景音乐.mp3", "index": 1})
        return assets

    @staticmethod
    def _valid_urls(urls):
        return list(dict.fromkeys(u for u in urls or [] if isinstance(u, str)
                                  and u.startswith(("https://", "http://"))))

    def _extract_cover(self, item: dict[str, Any]) -> str | None:
        if item.get("images"):
            first = item["images"][0]
            url_list = first.get("url_list") or first.get("download_url_list") or []
            return url_list[0] if url_list else None

        video_cover = (item.get("video") or {}).get("cover") or {}
        url_list = video_cover.get("url_list") or []
        return url_list[0] if url_list else None
