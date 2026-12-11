"""Douyin work parser and downloader.

The parser supports regular video works and image/note works from Douyin share
text. It intentionally returns a resource list instead of a single URL so the
UI can handle videos and image albums through the same flow.
"""

from __future__ import annotations

import json
import mimetypes
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests


ProgressCallback = Callable[[int, int], None]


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
        self.session = requests.Session()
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
            match = re.search(pattern, share_text)
            if match:
                return match.group(0)
        return None

    def resolve_share_url(self, url: str) -> str:
        """Follow short-link redirects and return the final URL."""

        if "v.douyin.com" not in url:
            return url

        response = self.session.get(
            url,
            allow_redirects=True,
            timeout=20,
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
            response = self.session.get(page_url, timeout=25, headers=self.headers)
            response.raise_for_status()

            router_data = self._extract_router_data(response.text)
            if not router_data:
                result["error"] = "无法从页面中提取作品数据"
                return result

            item = self._extract_first_item(router_data)
            if not item:
                result["error"] = "未找到作品信息，作品可能已删除、私密或需要登录"
                return result

            content_type = "note" if item.get("images") else "video"
            aweme_id = str(item.get("aweme_id") or work_id)
            assets = (
                self._build_note_assets(item, aweme_id)
                if content_type == "note"
                else self._build_video_assets(item, aweme_id)
            )

            if not assets:
                result["error"] = "未找到可下载资源"
                return result

            result.update(
                {
                    "success": True,
                    "content_type": content_type,
                    "aweme_id": aweme_id,
                    "title": item.get("desc") or "未命名作品",
                    "author": item.get("author", {}).get("nickname") or "未知作者",
                    "cover": self._extract_cover(item),
                    "assets": assets,
                    "asset_count": len(assets),
                }
            )

            if content_type == "video":
                result["video_url"] = assets[0]["url"]

        except requests.exceptions.Timeout:
            result["error"] = "请求超时，请检查网络连接"
        except requests.exceptions.ConnectionError:
            result["error"] = "网络连接失败，请检查网络"
        except requests.RequestException as exc:
            result["error"] = f"请求失败: {exc}"
        except Exception as exc:  # Keep UI-facing parser failures readable.
            result["error"] = f"解析失败: {exc}"

        return result

    def download_video(
        self,
        video_url: str,
        save_path: str,
        progress_callback: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Backward-compatible video downloader."""

        return self.download_url(video_url, save_path, progress_callback)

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
        return result

    def download_url(
        self,
        url: str,
        save_path: str | Path,
        progress_callback: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """Stream a URL to disk."""

        result = {"success": False, "error": None, "content_type": None}
        headers = {"User-Agent": self.headers["User-Agent"], "Referer": self.headers.get("Referer", "https://www.iesdouyin.com/")}
        save_path = Path(save_path)
        partial_path = save_path.with_suffix(save_path.suffix + ".part")

        try:
            with self.session.get(
                url,
                stream=True,
                timeout=90,
                headers=headers,
                allow_redirects=True,
            ) as response:
                response.raise_for_status()
                total_size = int(response.headers.get("content-length") or 0)
                result["content_type"] = response.headers.get("content-type")

                if "text/" in (response.headers.get("content-type") or "").lower():
                    raise ValueError("服务器返回网页，视频地址可能已失效")
                downloaded = 0
                save_path.parent.mkdir(parents=True, exist_ok=True)
                with partial_path.open("wb") as file:
                    for chunk in response.iter_content(chunk_size=1024 * 64):
                        if not chunk:
                            continue
                        file.write(chunk)
                        downloaded += len(chunk)
                        if progress_callback:
                            progress_callback(downloaded, total_size)
                if not downloaded or (total_size and downloaded != total_size):
                    raise ValueError("视频文件下载不完整")
                with partial_path.open("rb") as file:
                    prefix = file.read(32)
                if prefix[4:8] != b"ftyp":
                    raise ValueError("下载内容不是有效的 MP4 视频")
            partial_path.replace(save_path)
            result["success"] = True
        except requests.exceptions.Timeout:
            result["error"] = "下载超时，请重试"
        except requests.exceptions.ConnectionError:
            result["error"] = "网络连接中断"
        except requests.RequestException as exc:
            result["error"] = f"下载请求失败: {type(exc).__name__}"
        except Exception as exc:
            result["error"] = f"下载失败: {exc}"

        finally:
            partial_path.unlink(missing_ok=True)
        return result

    def fetch_bytes(self, url: str) -> tuple[bytes, str | None]:
        """Fetch an image-like asset into memory."""

        headers = {
            "User-Agent": self.headers["User-Agent"],
            "Referer": self.headers.get("Referer", "https://www.iesdouyin.com/"),
        }
        response = self.session.get(url, timeout=90, headers=headers, allow_redirects=True)
        response.raise_for_status()
        return response.content, response.headers.get("content-type")

    def _extract_router_data(self, html: str) -> dict[str, Any] | None:
        match = re.search(r"window\._ROUTER_DATA\s*=\s*({.*?})</script>", html, re.DOTALL)
        if not match:
            return None
        return json.loads(match.group(1))

    def _extract_first_item(self, router_data: dict[str, Any]) -> dict[str, Any] | None:
        loader_data = router_data.get("loaderData", {})
        for value in loader_data.values():
            if not isinstance(value, dict):
                continue
            video_info = value.get("videoInfoRes")
            if not isinstance(video_info, dict):
                continue
            item_list = video_info.get("item_list") or []
            if item_list:
                return item_list[0]
        return None

    def _build_video_assets(self, item: dict[str, Any], aweme_id: str) -> list[dict[str, Any]]:
        video_data = item.get("video") or {}
        play_addr = video_data.get("play_addr") or {}
        url_list = play_addr.get("url_list") or []
        video_uri = play_addr.get("uri") or ""

        if url_list:
            url = url_list[0].replace("playwm", "play")
        elif video_uri:
            url = (
                "https://aweme.snssdk.com/aweme/v1/play/"
                f"?video_id={video_uri}&ratio=1080p&line=0&watermark=0"
            )
        else:
            return []

        return [
            {
                "type": "video",
                "index": 1,
                "url": url,
                "backup_urls": [entry.replace("playwm", "play") for entry in url_list if entry and entry.replace("playwm", "play") != url],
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
            original_url_list = image_info.get("url_list") or []
            watermark_url_list = image_info.get("download_url_list") or []
            original_url = self._first_url(original_url_list)
            watermark_url = self._first_url(watermark_url_list)
            url = original_url or watermark_url
            if not url:
                continue

            source = "original_cdn" if original_url else "watermark_fallback"
            assets.append(
                {
                    "type": "image",
                    "index": index,
                    "url": url,
                    "preview_url": original_url or watermark_url or url,
                    "watermark_url": watermark_url,
                    "fallback_url": watermark_url if watermark_url and watermark_url != url else None,
                    "source": source,
                    "is_original": bool(original_url),
                    "filename": f"{index:02d}.jpg",
                    "extension": ".jpg",
                    "width": image_info.get("width"),
                    "height": image_info.get("height"),
                    "uri": image_info.get("uri"),
                    "aweme_id": aweme_id,
                }
            )
        return assets

    @staticmethod
    def _first_url(url_list: list[str] | None) -> str | None:
        return next((candidate for candidate in url_list or [] if candidate), None)

    def _extract_cover(self, item: dict[str, Any]) -> str | None:
        if item.get("images"):
            first = item["images"][0]
            url_list = first.get("url_list") or first.get("download_url_list") or []
            return url_list[0] if url_list else None

        video_cover = (item.get("video") or {}).get("cover") or {}
        url_list = video_cover.get("url_list") or []
        return url_list[0] if url_list else None


def guess_extension(url: str, content_type: str | None = None) -> str:
    """Return a reasonable extension for fallback file names."""

    if content_type:
        extension = mimetypes.guess_extension(content_type.split(";")[0].strip())
        if extension:
            return ".jpg" if extension == ".jpe" else extension

    path = urlparse(url).path
    extension = Path(path).suffix.lower()
    if extension:
        return extension
    return ".bin"
