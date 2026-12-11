"""Douyin platform adapter backed by the existing parser."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from ms_vendor.core.files import guess_extension, platform_output_dir, safe_filename, unique_path
from ms_vendor.core.tasks import TaskContext
from ms_vendor.douyin_parser import DouyinParser
from ms_vendor.platform_adapters.base import PlatformAdapter
from ms_vendor.watermark import save_image_as_jpeg


class DouyinAdapter(PlatformAdapter):
    platform_id = "douyin"
    name = "抖音"
    short_name = "抖音"
    description = "视频与图文作品本地下载，优先保存官方 CDN 原始素材。"
    placeholder = "粘贴抖音分享文案或链接，例如：https://v.douyin.com/..."
    folder_name = "抖音"
    accent = "#ff2c55"
    download_label = "下载全部素材"
    options = [
        {
            "id": "remove_watermark",
            "type": "toggle",
            "label": "原图不可用时启用本地去水印兜底",
            "default": True,
        }
    ]

    def __init__(self) -> None:
        self.parser = DouyinParser()

    def can_handle(self, text: str) -> bool:
        return bool(
            re.search(
                r"https?://(?:v\.douyin\.com|(?:www\.)?douyin\.com|"
                r"(?:www\.)?iesdouyin\.com|m\.douyin\.com)/",
                text or "",
                re.IGNORECASE,
            )
        )

    def parse(
        self,
        share_text: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        options = options or {}
        mode = options.get("source_mode", "auto")
        if mode not in {"auto", "http", "browser"}:
            raise ValueError("未知抖音解析方式")
        if mode == "browser":
            from ms_vendor.core.douyin_browser import resolve_douyin
            return resolve_douyin(share_text)
        result = self.parser.get_work_info(share_text)
        if not result.get("success"):
            if mode == "auto":
                from ms_vendor.core.douyin_browser import resolve_douyin
                return resolve_douyin(share_text)
            raise ValueError(result.get("error") or "抖音作品解析失败")
        result["platform"] = self.platform_id
        result["work_id"] = result.get("aweme_id")
        return result

    def download(
        self,
        parsed: dict[str, Any],
        output_dir: Path,
        options: dict[str, Any],
        task: TaskContext,
    ) -> Path:
        assets = parsed.get("assets") or []
        if not assets:
            raise ValueError("解析结果中没有可下载素材")

        target_root = platform_output_dir(output_dir, self.folder_name)
        content_type = parsed.get("content_type")
        title = safe_filename(parsed.get("title") or "", "抖音作品")
        work_id = parsed.get("aweme_id") or parsed.get("work_id") or "unknown"
        base_name = safe_filename(f"{title}_{work_id}", "抖音作品")
        # Per-download context prevents concurrent jobs from sharing account state.
        parser = DouyinParser()
        for name in ("User-Agent", "Referer"):
            value = (parsed.get("_request_headers") or {}).get(name)
            if value:
                parser.headers[name] = str(value)
                parser.session.headers[name] = str(value)
        for cookie in parsed.get("_browser_cookies") or []:
            domain = str(cookie.get("domain") or "").lstrip(".")
            if domain == "douyin.com" or domain.endswith(".douyin.com") or domain == "iesdouyin.com" or domain.endswith(".iesdouyin.com"):
                parser.session.cookies.set(cookie["name"], cookie["value"], domain=cookie["domain"], path=cookie.get("path", "/"))

        if content_type == "video":
            return self._download_video(assets[0], target_root, base_name, task, parser)
        if content_type == "note":
            return self._download_album(
                parsed,
                assets,
                target_root,
                base_name,
                bool(options.get("remove_watermark", True)),
                task,
                parser,
            )
        raise ValueError(f"暂不支持该抖音作品类型：{content_type or '未知'}")

    def _download_video(
        self,
        asset: dict[str, Any],
        target_root: Path,
        base_name: str,
        task: TaskContext,
        parser: DouyinParser | None = None,
    ) -> Path:
        video_path = unique_path(target_root / f"{base_name}.mp4")

        def on_progress(downloaded: int, total: int) -> None:
            percent = min(99, int(downloaded / total * 100)) if total else 0
            task.update(
                percent=percent,
                current=video_path.name,
                downloaded_bytes=downloaded,
                total_bytes=total,
            )

        parser = parser or self.parser
        result = {"success": False, "error": "没有可用的视频地址"}
        for url in dict.fromkeys([asset["url"], *(asset.get("backup_urls") or [])]):
            result = parser.download_url(url, video_path, on_progress)
            if result.get("success"):
                break
        if not result.get("success") or not video_path.exists() or video_path.stat().st_size == 0:
            video_path.unlink(missing_ok=True)
            raise RuntimeError(result.get("error") or "视频下载失败")

        task.add_file(video_path)
        return video_path.parent

    def _download_album(
        self,
        parsed: dict[str, Any],
        assets: list[dict[str, Any]],
        target_root: Path,
        base_name: str,
        remove_watermark: bool,
        task: TaskContext,
        parser: DouyinParser | None = None,
    ) -> Path:
        album_dir = unique_path(target_root / base_name)
        album_dir.mkdir(parents=True, exist_ok=True)
        saved_files: list[str] = []
        task.update(open_path=str(album_dir), total_items=len(assets))

        for position, asset in enumerate(assets, start=1):
            filename = asset.get("filename") or f"{position:02d}.jpg"
            task.update(
                current=filename,
                current_index=position,
                percent=int((position - 1) / max(len(assets), 1) * 100),
            )
            try:
                image_path = self._save_image_asset(
                    album_dir,
                    filename,
                    asset["url"],
                    bool(asset.get("is_original")),
                    remove_watermark,
                    parser,
                )
            except Exception as original_error:
                fallback_url = asset.get("fallback_url")
                if not fallback_url:
                    task.add_warning(f"{filename} 下载失败：{original_error}")
                    continue
                try:
                    image_path = self._save_image_asset(
                        album_dir,
                        filename,
                        fallback_url,
                        False,
                        remove_watermark,
                        parser,
                    )
                    task.add_warning(f"{filename} 原图不可用，已使用备用图：{original_error}")
                except Exception as fallback_error:
                    task.add_warning(
                        f"{filename} 原图与备用图均下载失败：{original_error}; {fallback_error}"
                    )
                    continue

            saved_files.append(str(image_path))
            task.add_file(image_path)
            task.update(percent=int(position / max(len(assets), 1) * 100))

        if not saved_files:
            raise RuntimeError("图文作品没有成功下载任何图片")

        metadata_path = album_dir / "metadata.json"
        metadata_path.write_text(
            json.dumps(
                {
                    "platform": self.platform_id,
                    "content_type": parsed.get("content_type"),
                    "work_id": parsed.get("aweme_id") or parsed.get("work_id"),
                    "title": parsed.get("title"),
                    "author": parsed.get("author"),
                    "source_url": parsed.get("source_url"),
                    "final_url": parsed.get("final_url"),
                    "saved_files": saved_files,
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        task.add_file(metadata_path)
        return album_dir

    def _save_image_asset(
        self,
        album_dir: Path,
        filename: str,
        url: str,
        is_original: bool,
        remove_watermark: bool,
        parser: DouyinParser | None = None,
    ) -> Path:
        content, content_type = (parser or self.parser).fetch_bytes(url)
        extension = guess_extension(url, content_type, ".jpg")
        image_path = unique_path((album_dir / filename).with_suffix(extension))
        if is_original:
            image_path.parent.mkdir(parents=True, exist_ok=True)
            image_path.write_bytes(content)
        else:
            save_image_as_jpeg(content, image_path, remove_watermark=remove_watermark)
        return image_path
