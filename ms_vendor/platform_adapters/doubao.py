"""Doubao original-material adapter.

The page-data and media API parsing strategy is adapted from the MIT-licensed
ihmily/doubao-nomark project. See THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, urlparse

import requests

from ms_vendor.core.http import TIMEOUT, USER_AGENT, configure_proxy, metadata_session
from ms_vendor.core.media import download_assets
from ms_vendor.core.tasks import TaskContext
from bs4 import BeautifulSoup
from ms_vendor.platform_adapters.base import PlatformAdapter


class DoubaoAdapter(PlatformAdapter):
    platform_id = "doubao"
    name = "豆包"
    short_name = "豆包"
    description = "提取豆包生成图片与视频的原始高清素材，支持多链接批量下载。"
    placeholder = (
        "粘贴一个或多个豆包对话/视频分享链接，每行一个；"
        "支持 /thread/ 与 /video-sharing"
    )
    folder_name = "豆包"
    accent = "#2f6bff"
    download_label = "批量下载原始素材"
    supports_batch = True
    options: list[dict[str, Any]] = []

    _url_pattern = re.compile(
        r"https?://(?:www\.)?doubao\.com/(?:thread/[A-Za-z0-9_-]+"
        r"|s/[A-Za-z0-9_-]+|video-sharing\?[^\s\"'<>]+)",
        re.IGNORECASE,
    )
    def __init__(self):
        self.session = metadata_session()

    def can_handle(self, text: str) -> bool:
        return bool(self._url_pattern.search(html.unescape(text or "")))

    def _extract_urls(self, text: str) -> list[str]:
        decoded = html.unescape(text or "")
        urls: list[str] = []
        for match in self._url_pattern.finditer(decoded):
            url = match.group(0).rstrip("。，,;；!！?？)]}")
            if url not in urls:
                urls.append(url)
        if not urls:
            raise ValueError("没有识别到豆包对话或视频分享链接")
        return urls

    def parse(
        self,
        share_text: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        configure_proxy(self.session, options)
        urls = self._extract_urls(share_text)
        assets: list[dict[str, Any]] = []
        warnings: list[str] = []

        for sequence, source_url in enumerate(urls, 1):
            try:
                assets.extend(self._parse_url(source_url, len(assets), warnings))
            except Exception as exc:
                warnings.append(f"第 {sequence} 个分享链接解析失败（{type(exc).__name__}）")

        if not assets:
            details = "；".join(warnings) if warnings else "链接中没有找到素材"
            raise ValueError(f"豆包素材解析失败：{details}")

        for index, asset in enumerate(assets, start=1):
            asset["index"] = index
            if asset["type"] == "video":
                asset.setdefault("filename", f"豆包视频_{index:02d}.mp4")
            else:
                asset.setdefault("filename", f"豆包图片_{index:02d}.jpg")

        asset_types = {asset["type"] for asset in assets}
        content_type = next(iter(asset_types)) if len(asset_types) == 1 else "mixed"
        work_id = self._work_id(urls[0])
        cover = next(
            (
                asset.get("preview_url") or asset.get("url")
                for asset in assets
                if asset.get("type") == "video"
            ),
            assets[0].get("preview_url") or assets[0].get("url"),
        )
        source_title = next(
            (str(asset.get("source_title")) for asset in assets if asset.get("source_title")),
            "",
        )
        source_author = next(
            (str(asset.get("source_author")) for asset in assets if asset.get("source_author")),
            "",
        )
        title = (
            f"豆包批量素材（{len(urls)} 个链接）"
            if len(urls) > 1
            else source_title or f"豆包素材 {work_id}"
        )
        return {
            "success": True,
            "platform": self.platform_id,
            "content_type": content_type,
            "work_id": work_id,
            "title": title,
            "author": source_author or "豆包",
            "cover": cover,
            "asset_count": len(assets),
            "assets": assets,
            "source_url": urls[0],
            "source_urls": urls,
            "final_url": urls[0],
            "warnings": warnings,
            "_request_headers": {
                "Referer": "https://www.doubao.com/", "Origin": "https://www.doubao.com",
                "User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9",
            },
        }

    def _parse_url(self, url: str, offset: int, warnings: list[str]) -> list[dict[str, Any]]:
        parsed_url = urlparse(url)
        source_title = ""
        source_author = ""
        if parsed_url.path.startswith("/s/"):
            response = self.session.get(url, timeout=TIMEOUT, allow_redirects=True)
            response.raise_for_status()
            redirected = str(response.url)
            if (redirected != url and self._url_pattern.match(redirected)
                    and not urlparse(redirected).path.startswith("/s/")):
                return self._parse_url(redirected, offset, warnings)
            # Some short links render the same page data without a redirect.
            # Feed it through the normal page-data extractors before giving up.
            images = self._extract_images(response.text)
            video_ids = self._extract_video_ids(response.text)
            if not images and not video_ids:
                raise ValueError(
                    "豆包短链接未展开为公开素材页，请改用 thread 或 video-sharing 分享链接"
                )
        elif parsed_url.path.startswith("/thread/"):
            images: list[dict[str, Any]] = []
            video_ids: list[str] = []
            try:
                share_data = self._request_thread_share(url)
                images = self._extract_images_from_data(share_data)
                video_ids = list(dict.fromkeys(
                    node["vid"] for node in self._walk_json(share_data)
                    if isinstance(node, dict) and isinstance(node.get("vid"), str) and node["vid"]
                ))
                source_title, source_author = self._share_metadata(share_data)
            except (requests.RequestException, ValueError):
                # Older links and links protected by a generated msToken may
                # reject the snapshot API. The public landing page remains a
                # useful compatibility path for those variants.
                pass

            if not images and not video_ids:
                response = self.session.get(url, timeout=TIMEOUT, allow_redirects=True)
                response.raise_for_status()
                page_html = response.text
                images = self._extract_images(page_html)
                video_ids = self._extract_video_ids(page_html)
        else:
            images = []
            video_ids = parse_qs(urlparse(url).query).get("video_id", [])
            if not video_ids:
                raise ValueError("视频分享链接缺少 video_id")

        assets: list[dict[str, Any]] = []
        for index, image in enumerate(images, start=1):
            image_url = html.unescape(str(image.get("url") or ""))
            if not image_url:
                continue
            assets.append(
                {
                    "type": "image",
                    "index": offset + index,
                    "url": image_url,
                    "preview_url": image_url,
                    "width": image.get("width"),
                    "height": image.get("height"),
                    "source": "doubao_original_image",
                    "is_original": True,
                    "source_page": url,
                    "source_title": source_title,
                    "source_author": source_author,
                }
            )

        for video_id in video_ids:
            try:
                video = self._get_video_info(video_id)
            except (requests.RequestException, ValueError) as exc:
                warnings.append(f"豆包未返回可用视频，已保留其余素材（{type(exc).__name__}）")
                continue
            assets.append(
                {
                    "type": "video",
                    "index": offset + len(assets) + 1,
                    "url": video["url"],
                    "preview_url": video.get("poster_url"),
                    "width": video.get("width"),
                    "height": video.get("height"),
                    "duration": video.get("duration"),
                    "definition": video.get("definition"),
                    "source": "doubao_original_video",
                    "is_original": True,
                    "source_page": url,
                    "source_title": source_title,
                    "source_author": source_author,
                }
            )
        return assets

    def _request_thread_share(self, url: str) -> dict[str, Any]:
        """Load current Doubao share data through the prefix-specific API."""

        share_id = self._work_id(url)
        common_params: dict[str, Any] = {
            "aid": "497858",
            "device_platform": "web",
        }
        headers = {
            "Origin": "https://www.doubao.com",
            "Referer": url,
            "Content-Type": "application/json; encoding=utf-8",
        }

        if share_id.startswith("x"):
            endpoint = "/im/message/share/get"
            method = "post"
            body = {"share_id": share_id, "need_bot_info": True}
        elif share_id.startswith("w"):
            endpoint = "/samantha/thread/share/snapshot/get"
            method = "post"
            body = {"share_id": share_id, "need_bot": False}
        elif share_id.startswith("c"):
            endpoint = "/samantha/collection/thread/share"
            method = "get"
            body = {"share_id": share_id, "need_bot": False}
        elif share_id.startswith("d"):
            endpoint = "/samantha/bookmark/dir/share/conversation/get"
            method = "post"
            body = {"share_id": share_id}
        else:
            endpoint = "/alice/message/share/get"
            method = "post"
            body = {"share_id": share_id}
            common_params["samantha_web"] = "0"

        request_url = f"https://www.doubao.com{endpoint}"
        if method == "get":
            response = self.session.get(
                request_url,
                params={**common_params, **body},
                headers=headers,
                timeout=TIMEOUT,
            )
        else:
            response = self.session.post(
                request_url,
                params=common_params,
                headers=headers,
                json=body,
                timeout=TIMEOUT,
            )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("豆包分享接口返回了无法识别的数据")
        code = payload.get("code")
        if code not in {None, 0}:
            raise ValueError(
                str(payload.get("message") or payload.get("msg") or f"错误码 {code}")
            )
        return payload

    @staticmethod
    def _share_metadata(page_data: dict[str, Any]) -> tuple[str, str]:
        data = page_data.get("data") if isinstance(page_data, dict) else {}
        share_info = data.get("share_info") if isinstance(data, dict) else {}
        user = share_info.get("user") if isinstance(share_info, dict) else {}
        title = str((share_info or {}).get("share_name") or "").strip()
        author = str((user or {}).get("nick_name") or "").strip()
        return title, author

    def _extract_images(self, page_html: str) -> list[dict[str, Any]]:
        soup = BeautifulSoup(page_html, "html.parser")
        roots = []
        for element in soup.select("[data-fn-args]"):
            if (element.get("data-script-src") != "modern-run-router-data-fn" and
                    element.get("data-fn-name") != "mergeLoaderData"):
                continue
            try:
                roots.append(json.loads(element["data-fn-args"]))
            except json.JSONDecodeError:
                continue
        return self._extract_images_from_data(roots)

    def _extract_images_from_data(self, page_data: Any) -> list[dict[str, Any]]:
        images: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for node in self._walk_json(page_data):
            if not isinstance(node, dict):
                continue
            raw = node.get("image_ori_raw")
            if not isinstance(raw, dict):
                continue
            image_url = html.unescape(str(raw.get("url") or ""))
            if not image_url.startswith(("https://", "http://")) or image_url in seen_urls:
                continue
            seen_urls.add(image_url)
            normalized = dict(raw)
            normalized["url"] = image_url
            images.append(normalized)
        return images

    def _walk_json(self, value: Any) -> Iterator[Any]:
        yield value
        if isinstance(value, dict):
            for child in value.values():
                yield from self._walk_json(child)
        elif isinstance(value, list):
            for child in value:
                yield from self._walk_json(child)
        elif isinstance(value, str):
            stripped = html.unescape(value).strip()
            if stripped.startswith(("{", "[")):
                try:
                    decoded = json.loads(stripped)
                except json.JSONDecodeError:
                    return
                yield from self._walk_json(decoded)

    @staticmethod
    def _extract_video_ids(page_html: str) -> list[str]:
        page_html = html.unescape(page_html)
        # Nested JSON strings may contain spacing, escaped quotes and other
        # fields before vid. Restrict each match to one identifier.
        candidates = re.findall(r'"vid"\s*:\s*"([A-Za-z0-9_-]+)"',
                                page_html.replace(chr(92) + '"', '"'))
        return list(dict.fromkeys(candidates))

    def _get_video_info(self, video_id: str) -> dict[str, Any]:
        params = {
            "version_code": "20800",
            "language": "zh-CN",
            "device_platform": "web",
            "aid": "497858",
            "real_aid": "497858",
            "pkg_type": "release_version",
            "pc_version": "2.51.7",
            "samantha_web": "1",
            "use-olympus-account": "1",
        }
        response = self.session.post(
            "https://www.doubao.com/samantha/media/get_play_info",
            params=params,
            headers={"Origin": "https://www.doubao.com"},
            json={"key": video_id},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
        try:
            data = payload["data"]
            media = data["original_media_info"]
            meta = media.get("meta") or {}
            if not str(media.get("main_url") or "").startswith(("https://", "http://")):
                raise ValueError("豆包未提供公开视频直链")
            return {
                "url": media["main_url"],
                "poster_url": data.get("poster_url"),
                "width": meta.get("width"),
                "height": meta.get("height"),
                "definition": meta.get("definition"),
                "duration": meta.get("duration"),
            }
        except (KeyError, TypeError) as exc:
            raise ValueError("豆包视频接口没有返回原始素材，链接可能已失效") from exc

    @staticmethod
    def _work_id(url: str) -> str:
        parsed = urlparse(url)
        if parsed.path.startswith(("/thread/", "/s/")):
            return parsed.path.rstrip("/").rsplit("/", 1)[-1]
        return parse_qs(parsed.query).get("video_id", ["video"])[0]

    def download(
        self,
        parsed: dict[str, Any],
        output_dir: Path,
        options: dict[str, Any],
        task: TaskContext,
    ) -> Path:
        return download_assets(parsed, output_dir, options, task)
