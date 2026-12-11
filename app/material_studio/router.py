"""Router Hook：插在 link-downloader 的 Parser._run 最前面。

规则（对应 PRD FR-01 的双引擎状态机）：

    抖音 / 小红书 / B站   → 自研直链优先，失败静默落回原版 extractors（return False）
    豆包 / 公众号 / 视频号 → 原版没有这两个能力，强制自研，失败直接报错

只在这一层做判断，不改原版解析逻辑。
"""

from __future__ import annotations

from .bridge import (FORCED_PLATFORMS, PREFERRED_PLATFORMS, MaterialParseError,
                     detect_platform, parse_material)


def _status(on_status, url, text):
    if on_status:
        try:
            on_status(url, text)
        except Exception:  # noqa: BLE001 - 状态文案永远不该影响解析
            pass


def try_handle(parser, url, on_result, on_error, on_status=None, extra=None) -> bool:
    """返回 True 表示这个链接已经处理完（成功或报错都算），False 表示交给原版。"""
    if extra:                       # 网页嗅探出来的资源地址不归我们管
        return False
    found = detect_platform(url)
    if not found:
        return False
    platform, _adapter = found

    if platform not in FORCED_PLATFORMS and platform not in PREFERRED_PLATFORMS:
        return False

    forced = platform in FORCED_PLATFORMS
    _status(on_status, url, '正在用万象解析…')
    try:
        video, _adapter = parse_material(url, url, parser.get_settings() if parser else None)
    except MaterialParseError as exc:
        if forced:
            on_error(url, str(exc), 'material:' + platform)
            return True
        parser.log('info', f'万象解析 {platform} 未成功（{exc}），回退原版解析：{url}')
        return False
    except Exception as exc:  # noqa: BLE001 - 任何意外都不要吞掉原版能力
        if forced:
            on_error(url, f'万象解析失败：{exc}', 'material:' + platform)
            return True
        parser.log('warning', f'万象解析 {platform} 异常（{exc}），回退原版解析：{url}')
        return False

    on_result(url, video)
    return True
