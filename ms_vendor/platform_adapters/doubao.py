"""Doubao original-material adapter.

The page-data and media API parsing strategy is adapted from the MIT-licensed
ihmily/doubao-nomark project. See THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import html
import json
import re
import time
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, urlparse

import requests

from ms_vendor.core.files import guess_extension, platform_output_dir, safe_filename, unique_path
from ms_vendor.core.tasks import TaskContext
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
    _page_patterns = [
        re.compile(
            r'data-script-src="modern-run-router-data-fn"\s+data-fn-args="(.*?)"\s+nonce="',
            re.DOTALL,
        ),
        re.compile(
            r'data-script-src="modern-run-window-fn"\s+'
            r'data-fn-name="mergeLoaderData"\s+data-fn-args="(.*?)"\s+nonce="',
            re.DOTALL,
        ),
    ]

    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/143.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
            }
        )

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
        del options
        urls = self._extract_urls(share_text)
        assets: list[dict[str, Any]] = []
        warnings: list[str] = []

        for source_url in urls:
            try:
                assets.extend(self._parse_url(source_url, len(assets)))
            except Exception as exc:
                warnings.append(f"{source_url}：{exc}")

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
        }

    def _parse_url(self, url: str, offset: int) -> list[dict[str, Any]]:
        parsed_url = urlparse(url)
        source_title = ""
        source_author = ""
        if parsed_url.path.startswith("/s/"):
            response = self.session.get(url, timeout=(10, 35), allow_redirects=True)
            response.raise_for_status()
            redirected = str(response.url)
            if redirected != url and self._url_pattern.search(redirected):
                return self._parse_url(redirected, offset)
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
                video_ids = self._extract_video_ids(
                    json.dumps(share_data, ensure_ascii=False)
                )
                source_title, source_author = self._share_metadata(share_data)
            except Exception:
                # Older links and links protected by a generated msToken may
                # reject the snapshot API. The public landing page remains a
                # useful compatibility path for those variants.
                pass

            if not images and not video_ids:
                response = self.session.get(url, timeout=(10, 35), allow_redirects=True)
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
            video = self._get_video_info(video_id)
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
                timeout=(10, 35),
            )
        else:
            response = self.session.post(
                request_url,
                params=common_params,
                headers=headers,
                json=body,
                timeout=(10, 35),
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
        page_data: Any = None
        for pattern in self._page_patterns:
            match = pattern.search(page_html)
            if not match:
                continue
            try:
                page_data = json.loads(html.unescape(match.group(1)))
                break
            except json.JSONDecodeError:
                continue
        if page_data is None:
            return []
        return self._extract_images_from_data(page_data)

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
            if not image_url or image_url in seen_urls:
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
        candidates = re.findall(r'\{\\"vid\\":\\"(.*?)\\"', page_html)
        candidates.extend(re.findall(r'"vid"\s*:\s*"([^"]+)"', page_html))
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
            timeout=(10, 35),
        )
        response.raise_for_status()
        payload = response.json()
        try:
            data = payload["data"]
            media = data["original_media_info"]
            meta = media["meta"]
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
        if "/thread/" in parsed.path:
            return parsed.path.rstrip("/").rsplit("/", 1)[-1]
        return parse_qs(parsed.query).get("video_id", ["video"])[0]

    def download(
        self,
        parsed: dict[str, Any],
        output_dir: Path,
        options: dict[str, Any],
        task: TaskContext,
    ) -> Path:
        del options
        assets = parsed.get("assets") or []
        if not assets:
            raise ValueError("解析结果中没有可下载素材")

        target_root = platform_output_dir(output_dir, self.folder_name)
        folder_name = safe_filename(parsed.get("title") or "豆包素材")
        material_dir = unique_path(target_root / folder_name)
        material_dir.mkdir(parents=True, exist_ok=True)
        task.update(open_path=str(material_dir), total_items=len(assets))
        saved: list[str] = []

        for position, asset in enumerate(assets, start=1):
            filename = safe_filename(
                asset.get("filename") or f"豆包素材_{position:02d}",
                f"豆包素材_{position:02d}",
            )
            task.update(
                current=filename,
                current_index=position,
                percent=int((position - 1) / max(len(assets), 1) * 100),
            )
            try:
                output_path = self._download_asset(
                    asset,
                    material_dir,
                    filename,
                    position,
                    len(assets),
                    task,
                )
            except Exception as exc:
                task.add_warning(f"{filename} 下载失败：{exc}")
                continue
            saved.append(str(output_path))
            task.add_file(output_path)

        if not saved:
            raise RuntimeError("豆包素材全部下载失败")

        metadata_path = material_dir / "metadata.json"
        metadata_path.write_text(
            json.dumps(
                {
                    "platform": self.platform_id,
                    "title": parsed.get("title"),
                    "source_urls": parsed.get("source_urls") or [parsed.get("source_url")],
                    "asset_count": len(assets),
                    "saved_files": saved,
                    "parser_attribution": "Based on ihmily/doubao-nomark (MIT)",
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        task.add_file(metadata_path)
        return material_dir

    def _download_asset(
        self,
        asset: dict[str, Any],
        material_dir: Path,
        filename: str,
        position: int,
        total_items: int,
        task: TaskContext,
    ) -> Path:
        response = self.session.get(
            asset["url"],
            headers={"Referer": "https://www.doubao.com/"},
            stream=True,
            timeout=(10, 90),
            allow_redirects=True,
        )
        response.raise_for_status()
        default_extension = ".mp4" if asset.get("type") == "video" else ".jpg"
        extension = guess_extension(
            str(response.url),
            response.headers.get("Content-Type"),
            default_extension,
        )
        output_path = unique_path((material_dir / filename).with_suffix(extension))
        total_bytes = int(response.headers.get("Content-Length") or 0)
        downloaded = 0
        with output_path.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=256 * 1024):
                if not chunk:
                    continue
                handle.write(chunk)
                downloaded += len(chunk)
                item_progress = downloaded / total_bytes if total_bytes else 0
                overall = ((position - 1) + item_progress) / max(total_items, 1)
                task.update(
                    percent=min(99, int(overall * 100)),
                    current=output_path.name,
                    downloaded_bytes=downloaded,
                    total_bytes=total_bytes,
                )
        if output_path.stat().st_size == 0:
            output_path.unlink(missing_ok=True)
            raise RuntimeError("服务器返回了空文件")
        return output_path
