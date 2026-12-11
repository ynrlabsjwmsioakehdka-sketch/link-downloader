"""把「万象素材台」六个平台适配器的解析结果翻译成 link-downloader 的数据结构。

设计要点：
* 只产出 ParsedVideo 需要的字段，原版 UI（卡片、预览、下拉清晰度、队列、历史）一行不改就能用；
* 下载时不走 yt-dlp 的通用下载器，而是挂一个 material_job，交回适配器自己的下载实现
  （视频号要解密、公众号要出 Markdown 包、豆包要带 Referer，这些 yt-dlp 做不了）；
* 任何适配器异常都抛 MaterialParseError，由 router 决定是报错还是落回原版解析。
"""

from __future__ import annotations

import os
import re
from typing import Any

MATERIAL_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
               '(KHTML, like Gecko) Chrome/124.0 Safari/537.36')

PLATFORM_NAMES = {
    'douyin': '抖音',
    'bilibili': 'B站',
    'doubao': '豆包',
    'wechat': '微信公众号',
    'xiaohongshu': '小红书',
    'channels': '微信视频号',
}

# 原版 link-downloader 完全没有这三个平台：必须走自研解析，失败就是失败
FORCED_PLATFORMS = ('doubao', 'wechat', 'channels')
# 原版有、但自研直链更稳：先试自研，不成就无缝落回原版 extractors / 网页嗅探
PREFERRED_PLATFORMS = ('douyin', 'xiaohongshu', 'bilibili')

_VIDEO_EXT = ('.mp4', '.m4v', '.mov', '.webm', '.mkv')
_IMAGE_EXT = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.heic', '.avif')
_AUDIO_EXT = ('.mp3', '.m4a', '.aac', '.wav', '.flac', '.ogg', '.opus')


class MaterialParseError(Exception):
    """自研解析没拿到结果；message 会直接显示在卡片上。"""


def _registry():
    from ms_vendor.platform_adapters import build_default_registry

    return build_default_registry()


def detect_platform(text: str) -> tuple[str, Any] | None:
    """认平台：返回 (platform_id, adapter)。整段分享口令也能认出来。"""
    if not text:
        return None
    try:
        adapter = _registry().detect(text)
    except Exception:  # noqa: BLE001 - 识别失败就当不认识
        return None
    return (adapter.platform_id, adapter) if adapter else None


def _ext_of(asset: dict, kind: str) -> str:
    name = str(asset.get('filename') or '')
    ext = os.path.splitext(name)[1].lower()
    if ext:
        return ext.lstrip('.')
    url = str(asset.get('url') or asset.get('preview_url') or '')
    path = re.sub(r'[?#].*$', '', url)
    ext = os.path.splitext(path)[1].lower()
    if ext:
        return ext.lstrip('.')
    return {'video': 'mp4', 'audio': 'm4a'}.get(kind, 'jpg')


def _kind_of(asset: dict) -> str:
    kind = str(asset.get('type') or asset.get('kind') or '').lower()
    if kind in ('video', 'image', 'audio', 'live'):
        return 'video' if kind == 'live' else kind
    ext = _ext_of(asset, 'image')
    if f'.{ext}' in _VIDEO_EXT:
        return 'video'
    if f'.{ext}' in _AUDIO_EXT:
        return 'audio'
    return 'image'


def _headers_for(parsed: dict, asset: dict) -> dict:
    headers = dict(parsed.get('_request_headers') or {})
    headers.update(asset.get('http_headers') or {})
    headers.setdefault('User-Agent', MATERIAL_UA)
    if parsed.get('source_url') and 'Referer' not in headers:
        headers['Referer'] = str(parsed['source_url'])
    return {str(k): str(v) for k, v in headers.items() if v}


def _clean(parsed: dict) -> dict:
    if not isinstance(parsed, dict):
        raise MaterialParseError('解析器没有返回结果')
    if parsed.get('success') is False:
        raise MaterialParseError(str(parsed.get('error') or '解析失败'))
    assets = [a for a in (parsed.get('assets') or []) if isinstance(a, dict) and a.get('url')]
    if not assets:
        raise MaterialParseError('没有解析到可下载的素材')
    parsed['assets'] = assets
    return parsed


def build_video(parsed: dict, platform: str, url: str, settings=None, adapter=None):
    """parsed → ParsedVideo（顺带把 material_job 挂上去）。"""
    from ..core import ParsedVideo, QualityOption      # 延迟导入：避免与 core 的循环引用

    parsed = _clean(parsed)
    assets = parsed['assets']
    kinds = [_kind_of(a) for a in assets]
    videos = [a for a, k in zip(assets, kinds) if k == 'video']
    images = [a for a, k in zip(assets, kinds) if k == 'image']
    audios = [a for a, k in zip(assets, kinds) if k == 'audio']

    title = str(parsed.get('title') or parsed.get('desc') or '').strip() or f'{PLATFORM_NAMES.get(platform, platform)}素材'
    author = str(parsed.get('author') or parsed.get('nickname') or '').strip()
    work_id = str(parsed.get('work_id') or parsed.get('aweme_id') or parsed.get('note_id') or '') or 'material'
    page_url = str(parsed.get('source_url') or url)
    cover = parsed.get('cover') or (images[0]['url'] if images else '')

    first = assets[0]
    first_kind = kinds[0]
    headers = _headers_for(parsed, first)

    multi = len(assets) > 1 or bool(images) and bool(videos) or str(parsed.get('content_type') or '') in ('note', 'article')
    info: dict[str, Any] = {
        'id': f'ms_{platform}_{work_id}',
        'title': title,
        'uploader': author,
        'webpage_url': page_url,
        'original_url': url,
        'extractor': 'MaterialStudio',
        'extractor_key': 'MaterialStudio',
        'duration': float(parsed.get('duration') or 0),
        'thumbnail': cover,
        'http_headers': headers,
        'formats': [{
            'format_id': 'material',
            'url': first['url'],
            'ext': _ext_of(first, first_kind),
            'protocol': 'https',
            'http_headers': headers,
            'vcodec': 'h264' if first_kind == 'video' else 'none',
            'acodec': 'none' if first_kind != 'audio' else 'aac',
            'format_note': '原片',
        }],
    }

    if images:
        info['vd_gallery'] = [{
            'url': a['url'],
            'ext': _ext_of(a, 'image'),
            'http_headers': _headers_for(parsed, a),
            **({'width': a['width'], 'height': a['height']} if a.get('width') and a.get('height') else {}),
        } for a in images]

    # 历史记录只存 info：把「这是自研解析的结果」和原始 parsed 一起塞进去，
    # 这样从历史里点重试也能重新走适配器下载（而不是丢给 yt-dlp）。
    info['material_platform'] = platform
    try:
        info['material_parsed'] = _json_safe(parsed)
    except Exception:  # noqa: BLE001 - 存不下就只留平台标记
        pass

    total = len(assets)
    if multi:
        label = f'全部 {total} 项' + (f'（图 {len(images)}' if images else '') + \
                (f' · 视频 {len(videos)}' if videos else '') + (f' · 音频 {len(audios)}' if audios else '') + '）'
        option = QualityOption(label=label, tag='原片', format='material', kind='gallery', size=0)
    elif first_kind == 'audio':
        option = QualityOption(label=f'音频 · {_ext_of(first, "audio").upper()}', tag='音频',
                               format='material', kind='audio', size=0)
    else:
        option = QualityOption(label=f'原片 · {_ext_of(first, first_kind).upper()}', tag='原片',
                               format='material', kind='video', size=0)

    video = ParsedVideo(
        url=url,
        info=info,
        title=title,
        platform=PLATFORM_NAMES.get(platform, platform),
        duration=float(parsed.get('duration') or 0),
        uploader=author,
        options=[option],
    )
    # 下载阶段认这个标记：交给平台适配器自己的下载实现
    video.material_job = {
        'platform': platform,
        'parsed': parsed,
        'asset_total': total,
        'kinds': kinds,
        'adapter': adapter,
    }
    return video


def _json_safe(value):
    """把适配器结果压成可进 history/SQLite 的 JSON（丢掉 cookies 之类不可序列化的对象）。"""
    import json

    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items() if not str(k).startswith('_cookies')}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def parse_material(text: str, url: str | None = None, settings=None):
    """识别 → 解析 → 翻译。失败抛 MaterialParseError。"""
    found = detect_platform(text)
    if not found:
        raise MaterialParseError('不是六大平台的链接')
    platform, adapter = found
    try:
        parsed = adapter.parse(text, {})
    except MaterialParseError:
        raise
    except Exception as exc:  # noqa: BLE001 - 适配器内部的 ValueError/网络错误统一转成可读文案
        raise MaterialParseError(str(exc) or exc.__class__.__name__) from exc
    return build_video(parsed, platform, url or str(parsed.get('source_url') or text), settings,
                       adapter=adapter), adapter
