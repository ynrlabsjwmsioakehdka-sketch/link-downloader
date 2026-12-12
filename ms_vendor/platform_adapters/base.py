"""Base contract implemented by every platform module."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from ms_vendor.core.tasks import TaskContext


class ParseRejected(ValueError):
    """来源明确拒绝请求或返回了其他作品。停止自动回退，保留具体原因。"""


class PlatformAdapter(ABC):
    platform_id = ""
    name = ""
    short_name = ""
    description = ""
    placeholder = ""
    folder_name = ""
    accent = "#111111"
    download_label = "开始下载"
    supports_batch = False
    options: list[dict[str, Any]] = []

    def public_info(self) -> dict[str, Any]:
        return {
            "id": self.platform_id,
            "name": self.name,
            "short_name": self.short_name or self.name,
            "description": self.description,
            "placeholder": self.placeholder,
            "accent": self.accent,
            "download_label": self.download_label,
            "supports_batch": self.supports_batch,
            "options": self.options,
        }

    @abstractmethod
    def can_handle(self, text: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def parse(
        self,
        share_text: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def download(
        self,
        parsed: dict[str, Any],
        output_dir: Path,
        options: dict[str, Any],
        task: TaskContext,
    ) -> Path:
        raise NotImplementedError
