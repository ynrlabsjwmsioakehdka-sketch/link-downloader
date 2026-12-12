"""把解析结果分为原生媒体流和需要归档/后处理的素材组。"""
from __future__ import annotations

import hashlib
from pathlib import PurePosixPath
from urllib.parse import urlsplit

PLATFORM_NAMES = {'douyin': '抖音', 'bilibili': 'B站', 'doubao': '豆包', 'wechat': '微信公众号',
                  'xiaohongshu': '小红书', 'channels': '微信视频号'}
MATERIAL_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
               '(KHTML, like Gecko) Chrome/131.0 Safari/537.36')
_EXT = {'video': ('mp4', 'webm', 'mov', 'm4v', 'mkv'), 'audio': ('m4a', 'mp3', 'flac', 'aac', 'wav', 'ogg', 'opus'),
        'image': ('jpg', 'jpeg', 'png', 'webp', 'gif', 'avif', 'heic')}


class MaterialParseError(Exception):
    def __init__(self, message, *, stop_fallback=False):
        super().__init__(message)
        self.stop_fallback = stop_fallback


def _registry():
    from ms_vendor.platform_adapters import build_default_registry
    return build_default_registry()


def detect_platform(text):
    if not text:
        return None
    adapter = _registry().detect(text)
    return (adapter.platform_id, adapter) if adapter else None


def _suffix(asset):
    return PurePosixPath(asset.get('filename') or urlsplit(asset['url']).path).suffix.lower().lstrip('.')


def _kind_of(asset):
    kind = asset.get('type') or asset.get('kind')
    if kind in (*_EXT, 'live'):
        return kind
    return next((k for k, exts in _EXT.items() if _suffix(asset) in exts), 'image')


def _headers_for(parsed, asset):
    headers = {'User-Agent': MATERIAL_UA, 'Referer': parsed.get('source_url')}
    for group in (parsed.get('_request_headers'), asset.get('http_headers')):
        for k, v in (group or {}).items():
            name = k.title()
            if name in ('Referer', 'Origin', 'User-Agent', 'Accept', 'Accept-Language') and v:
                headers[name] = str(v)
    return {k: v for k, v in headers.items() if v}


def _format(parsed, asset):
    kind = _kind_of(asset)
    ext = _EXT['video' if kind == 'live' else kind]
    suffix = _suffix(asset)
    url = asset['url']
    fmt = {'url': url, 'format_id': 'http-original', 'ext': suffix if suffix in ext else ext[0],
           'protocol': 'm3u8_native' if '.m3u8' in urlsplit(url).path.lower() else urlsplit(url).scheme,
           'http_headers': _headers_for(parsed, asset)}
    if kind in ('audio', 'image'):
        fmt['vcodec'] = 'none'
        fmt['acodec'] = fmt['ext'] if kind == 'audio' else 'none'
    if asset.get('backup_urls'):
        fmt['url_candidates'] = [url, *asset['backup_urls']]
    for k in ('height', 'width', 'filesize', 'fps'):
        if isinstance(asset.get(k), (int, float)):
            fmt[k] = asset[k]
    return fmt


def build_video(parsed, platform, url, settings=None, adapter=None):
    from .. import core
    from ..config import Settings
    if not isinstance(parsed, dict) or parsed.get('success') is False:
        reason = parsed.get('error') if isinstance(parsed, dict) else ''
        raise MaterialParseError(str(reason or '解析器没有返回结果'))
    settings = settings or Settings()
    name = PLATFORM_NAMES[platform]
    native = parsed.get('_native_info')
    if native:
        if platform == 'bilibili':
            for fmt in native.get('formats') or []:
                if fmt.get('url'):
                    urls = core.yt().extractors.bili_url_candidates(fmt['url'], fmt.get('url_candidates') or [])
                    fmt['url'], fmt['url_candidates'] = urls[0], urls
        video = core.Parser._make(url, dict(native, material_source=platform), settings, parsed.get('locked', ''))
        if not video.options or (platform == 'bilibili' and not any(o.kind == 'video' for o in video.options)):
            raise MaterialParseError('没有支持的视频格式')
        video.collection = parsed.get('_collection')
        return video

    assets = [a for a in parsed.get('assets') or [] if isinstance(a, dict)
              and str(a.get('url', '')).startswith(('https://', 'http://'))]
    article = platform == 'wechat' and bool((parsed.get('_article') or {}).get('markdown'))
    if not assets and not article:
        raise MaterialParseError('没有找到可保存的素材')
    page = parsed.get('source_url') or url
    parsed = dict(parsed, assets=assets, source_url=page)
    title = str(parsed.get('title') or parsed.get('desc') or '').strip() or name + '素材'
    author = str(parsed.get('author') or parsed.get('nickname') or '').strip()
    uid = parsed.get('work_id') or parsed.get('aweme_id') or parsed.get('note_id') or hashlib.sha256(page.encode()).hexdigest()[:20]
    kinds = [_kind_of(a) for a in assets]
    images = [a for a in assets if _kind_of(a) == 'image']
    cover = parsed.get('cover') or (images[0]['url'] if images else '')
    info = {'id': f'ms_{platform}_{uid}', 'title': title, 'uploader': author, 'original_url': url,
            'webpage_url': page, 'extractor': 'Wanxiang', 'extractor_key': 'Wanxiang', 'material_source': platform,
            'thumbnail': cover, 'duration': float(parsed.get('duration') or 0),
            'description': str(parsed.get('description') or parsed.get('desc') or title),
            'tags': parsed.get('tags') or [],
            'material_warnings': list(parsed.get('warnings') or [])}
    if not article and len(assets) == 1 and kinds[0] in ('video', 'audio') and not assets[0].get('decode_key'):
        # 普通音视频直接进入原生格式选择、剪辑、分段下载、历史记录与过期重解析。
        fmt = _format(parsed, assets[0])
        info.update(formats=[fmt], http_headers=fmt['http_headers'])
        video = core.Parser._make(url, info, settings)
        if not video.options:
            raise MaterialParseError('没有可用的音视频格式')
        return video

    summary = ' · '.join(f'{kinds.count(k)} {suffix}' for k, suffix in (
        ('image', '张图'), ('live', '段实况'), ('video', '段视频'), ('audio', '段音频')) if k in kinds)
    single = len(assets) == 1 and kinds[0] == 'video' and not article
    info.update(material_platform=platform, material_parsed=parsed, material_summary=summary or '纯文字',
                material_article=article, vd_gallery=[_format(parsed, a) for a in images])
    label = '离线图文包 · HTML + Markdown' if article else '原片' if single else f'全部素材 · {len(assets)} 项'
    opt = core.QualityOption
    options = [opt(label, '离线图文' if article else '原片' if single else '全部素材', 'material',
                   'video' if single else 'gallery')]
    if images and len(images) < len(assets) and not article:
        options.append(opt(f'仅图片 · {len(images)} 张', '图片', 'material-image', 'gallery'))
    if 'audio' in kinds and not article:
        options.append(opt('仅音频', '音频', 'material-audio', 'audio'))
    return core.ParsedVideo(url, info, title, name, info['duration'], author, options)


def parse_material(text, url=None, settings=None, *, found=None, browser=False, mobile=False):
    found = found or detect_platform(text)
    if not found:
        raise MaterialParseError('未匹配素材解析器')
    platform, adapter = found
    try:
        options = {'proxy': getattr(settings, 'proxy', '')}
        if mobile and platform == 'xiaohongshu':
            options['mobile'] = True
        if browser and platform == 'wechat':
            options['source_mode'] = 'browser'
        parsed = adapter.parse(text, options)
        return build_video(parsed, platform, url or text, settings, adapter), adapter
    except MaterialParseError:
        raise
    except Exception as exc:
        from ms_vendor.platform_adapters.base import ParseRejected
        raise MaterialParseError(str(exc) or type(exc).__name__, stop_fallback=isinstance(exc, ParseRejected)) from exc
