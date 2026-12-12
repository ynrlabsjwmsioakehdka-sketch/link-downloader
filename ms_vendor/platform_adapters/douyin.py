"""Douyin platform adapter backed by the existing parser."""

from __future__ import annotations

from ms_vendor.core.http import configure_proxy
from ms_vendor.core.media import download_assets
from ms_vendor.douyin_parser import DouyinParser
from ms_vendor.platform_adapters.base import ParseRejected, PlatformAdapter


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

    def can_handle(self, text):
        return bool(self.parser.extract_url_from_share_text(text or ""))

    def parse(self, share_text, options=None):
        configure_proxy(self.parser.session, options)
        result = self.parser.get_work_info(share_text)
        if not result.get("success"):
            if result.get("stop_fallback"):
                raise ParseRejected(result["error"])
            raise ValueError(result.get("error") or "抖音作品解析失败")
        return result

    def download(self, parsed, output_dir, options, task):
        return download_assets(parsed, output_dir, options, task)
