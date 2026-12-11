"""Platform adapter registry."""

from __future__ import annotations

from typing import Iterable

from ms_vendor.platform_adapters.base import PlatformAdapter


class AdapterRegistry:
    def __init__(self, adapters: Iterable[PlatformAdapter] | None = None) -> None:
        self._adapters: dict[str, PlatformAdapter] = {}
        for adapter in adapters or []:
            self.register(adapter)

    def register(self, adapter: PlatformAdapter) -> None:
        if adapter.platform_id in self._adapters:
            raise ValueError(f"平台适配器已注册：{adapter.platform_id}")
        self._adapters[adapter.platform_id] = adapter

    def get(self, platform_id: str) -> PlatformAdapter:
        adapter = self._adapters.get(platform_id)
        if not adapter:
            raise KeyError(f"暂不支持平台：{platform_id}")
        return adapter

    def detect(self, text: str) -> PlatformAdapter | None:
        for adapter in self._adapters.values():
            if adapter.can_handle(text):
                return adapter
        return None

    def public_platforms(self) -> list[dict]:
        return [adapter.public_info() for adapter in self._adapters.values()]


def build_default_registry() -> AdapterRegistry:
    from ms_vendor.platform_adapters.bilibili import BilibiliAdapter
    from ms_vendor.platform_adapters.doubao import DoubaoAdapter
    from ms_vendor.platform_adapters.douyin import DouyinAdapter
    from ms_vendor.platform_adapters.wechat import WechatAdapter
    from ms_vendor.platform_adapters.xiaohongshu import XiaohongshuAdapter
    from ms_vendor.platform_adapters.channels import ChannelsAdapter

    return AdapterRegistry(
        [
            DouyinAdapter(),
            BilibiliAdapter(),
            DoubaoAdapter(),
            WechatAdapter(),
            XiaohongshuAdapter(),
            ChannelsAdapter(),
        ]
    )


__all__ = ["AdapterRegistry", "build_default_registry"]
