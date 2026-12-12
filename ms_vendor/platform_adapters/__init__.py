"""Per-job adapters. Detection imports only the module for a matching host."""

from __future__ import annotations

from importlib import import_module
import re
from typing import Iterable

from .base import PlatformAdapter


# A module is loaded only for its hosts. No browser, optional pixel backend
# or article dependencies are involved in recognizing other sites.
_BUILTINS = {
    'douyin': ('DouyinAdapter', ('douyin.com', 'iesdouyin.com')),
    'bilibili': ('BilibiliAdapter', ('bilibili.com', 'b23.tv', 'bili2233.cn')),
    'doubao': ('DoubaoAdapter', ('doubao.com',)),
    'wechat': ('WechatAdapter', ('mp.weixin.qq.com',)),
    'xiaohongshu': ('XiaohongshuAdapter', ('xiaohongshu.com', 'xhslink.cn', 'xhslink.com')),
    'channels': ('ChannelsAdapter', ('weixin.qq.com',)),
}
_HOST = re.compile(r'(?<![a-zA-Z0-9./_-])(?:https?://)?([a-zA-Z0-9.-]+\.[a-zA-Z]+)/', re.I)


class AdapterRegistry:
    def __init__(self, adapters: Iterable[PlatformAdapter] = (), *, defaults=False):
        self._defaults = defaults
        self._adapters = {}
        for adapter in adapters:
            self.register(adapter)

    def register(self, adapter: PlatformAdapter):
        key = adapter.platform_id
        if key in self._adapters or (self._defaults and key in _BUILTINS):
            raise ValueError(f'平台适配器已注册：{key}')
        self._adapters[key] = adapter

    def get(self, platform_id: str) -> PlatformAdapter:
        if platform_id in self._adapters:
            return self._adapters[platform_id]
        if self._defaults and platform_id in _BUILTINS:
            class_name, _ = _BUILTINS[platform_id]
            # Fresh session even when one registry is reused by many threads.
            return getattr(import_module(f'.{platform_id}', __name__), class_name)()
        raise KeyError(f'暂不支持平台：{platform_id}')

    def detect(self, text: str) -> PlatformAdapter | None:
        for adapter in self._adapters.values():
            if adapter.can_handle(text):
                return adapter
        if not self._defaults:
            return None
        for host in _HOST.findall(text or ''):
            host = host.lower()
            for key, (_, domains) in _BUILTINS.items():
                if any(host == domain or host.endswith('.' + domain) for domain in domains):
                    try:
                        adapter = self.get(key)
                    except ImportError:
                        continue
                    if adapter.can_handle(text):
                        return adapter
                    break
        return None

    def public_platforms(self):
        platforms = [a.public_info() for a in self._adapters.values()]
        if self._defaults:
            for key in _BUILTINS:
                try:
                    platforms.append(self.get(key).public_info())
                except ImportError:
                    continue
        return platforms


def build_default_registry():
    return AdapterRegistry(defaults=True)
