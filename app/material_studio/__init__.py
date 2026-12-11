"""万象素材台 · 六大平台解析层（注入 link-downloader 的非侵入式附加包）。

这个包只做三件事：
  1. 认出链接属于哪个平台（含整段分享口令里混着的链接）；
  2. 调 vendored 的平台适配器取回媒体地址与请求头；
  3. 把结果翻译成 link-downloader 自己的 ParsedVideo，让原版 UI / 队列 / 历史直接可用。

原版 app/core.py 只多了一处很短的 Router Hook 和一处下载分支，其余一行没动。
"""

from __future__ import annotations

from .bridge import parse_material, PLATFORM_NAMES, FORCED_PLATFORMS, PREFERRED_PLATFORMS

__all__ = ['parse_material', 'PLATFORM_NAMES', 'FORCED_PLATFORMS', 'PREFERRED_PLATFORMS']
