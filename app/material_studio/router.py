"""两端共用解析策略。B站优先原生，其他站点先尝试轻量适配器。"""
from dataclasses import dataclass, replace
import re
from urllib.parse import urlsplit

from .bridge import MaterialParseError, detect_platform, parse_material


@dataclass
class Attempt:
    platform: str = ''
    video: object = None
    error: str = ''
    deferred: tuple | None = None
    stop_fallback: bool = False


def attempt(url, settings, status=None, *, refresh=False, mobile=False):
    result = Attempt()
    try:
        found = detect_platform(url)
        if not found:
            return result
        result.platform = found[0]
        if result.platform == 'bilibili' and not refresh:
            # 原生提取器会取网页的实际档位，还保留字幕、弹幕和登录画质。直接
            # 请求公开 DASH 接口时，即使网页提供 1080P，也可能只得到 480P。
            result.deferred = found
            return result
        if status:
            status(url, '正在读取素材…')
        result.video, _ = parse_material(url, url, settings, found=found, mobile=mobile)
    except Exception as exc:
        result.error = str(exc) or type(exc).__name__
        result.stop_fallback = isinstance(exc, MaterialParseError) and exc.stop_fallback
        if status and not result.stop_fallback:
            status(url, '正在尝试原生解析…')
    return result


def _cid(info):
    """12.6 原生提取结果通常只在弹幕 URL 里带分 P 的 CID。"""
    if info.get('cid'):
        return str(info['cid'])
    for item in (info.get('subtitles') or {}).get('danmaku') or []:
        if isinstance(item, dict):
            match = re.match(r'https?://comment\.bilibili\.com/(\d+)\.xml(?:[?#]|$)', item.get('url') or '')
            if match:
                return match[1]
    return ''


def same_bili_part(previous, current):
    """换源和续传都要求同一作品；有 CID 时还要比对 CID，防止作者换源后混拼。"""
    previous_cid = _cid(previous)
    return (bool(previous.get('id')) and previous.get('id') == current.get('id')
            and (not previous_cid or previous_cid == _cid(current)))


def _with_sound(fmt, audio):
    if audio:
        return bool(audio.get('url')) and audio.get('acodec') not in (None, 'none')
    # yt-dlp 在 DASH 没有音频轨时会将 acodec 标为 None。完整的老版
    # durl 也可能没有编码信息，不能将这两种情况一概而论。
    if not fmt.get('acodec'):
        return not urlsplit(fmt.get('url') or '').path.lower().endswith('.m4s')
    return fmt['acodec'] != 'none'


def _bili_videos(info, options):
    formats = {f.get('format_id'): f for f in info.get('formats') or []}
    if not formats and info.get('url'):
        formats[info.get('format_id')] = info
    for opt in options:
        if opt.kind != 'video' or not opt.streams:
            continue
        video = formats.get(opt.streams[0][0])
        if not video or not video.get('url'):
            continue
        audio = formats.get(opt.streams[1][0]) if len(opt.streams) > 1 else None
        if len(opt.streams) > 1 and (not audio or not audio.get('url')):
            continue
        yield opt, video, _with_sound(video, audio)


def bili_options(info, options):
    """保留主动选择无声或仅音频的入口。自动下载优先选择本端可用的完整视频。"""
    complete, silent = [], []
    for opt, _, sound in _bili_videos(info, options):
        if sound:
            complete.append(opt)
        else:
            silent.append(opt if '无音轨' in opt.label else replace(opt, label=opt.label + ' · 无音轨'))
    return complete + silent + [opt for opt in options if opt.kind == 'audio']


def _video_score(info, options):
    """仅比较本端能选的完整视频。单独音频和未开放档位都不参与。"""
    best = (False, -1, 0)
    for opt, fmt, sound in _bili_videos(info, options):
        best = max(best, (sound, opt.res or 0, fmt.get('fps') or 0))
    return best


def better_bili(result, url, settings, native=None, options=(), *, error='', device_options=None):
    """原生失败或只有低清时才比较公开备用档位。相同质量保留原生。

    不拼接不同来源的 format_id。任务续传时仍由原来的提取路径刷新地址。
    """
    if not result.deferred:
        return None
    from .. import core
    if error and (core.needs_login(error) or 'rate limit' in error.lower() or error.startswith(
            ('地区限制', '视频不可用', '请求过于频繁', '服务器拒绝访问'))):
        return None
    score = _video_score(native or {}, options)
    if score >= (True, 1080, 0):
        return None
    try:
        alt, _ = parse_material(url, url, settings, found=result.deferred)
        if native:
            # 短链若在解析期间发生变化，不能把另一条视频或另一分 P 当备选。
            if not same_bili_part(native, alt.info):
                return None
        if device_options:
            alt.info, alt.options = device_options(alt.info)
        alt.options = bili_options(alt.info, alt.options)
        rank = _video_score(alt.info, alt.options)
        if not rank[0] or rank <= score:
            return None
        if native:
            for field in ('automatic_captions', 'description', 'tags', 'comment_count', 'chapters'):
                if native.get(field):
                    alt.info[field] = native[field]
            alt.info['subtitles'] = {**(alt.info.get('subtitles') or {}), **(native.get('subtitles') or {})}
        return alt
    except Exception:
        # 备用接口有故障时保留原生成功结果或原始错误，避免误判为不支持。
        return None


def should_sniff(msg, raw, matched=False):
    from .. import core
    if core.needs_login(raw) or msg.startswith(core.LOGIN_EXPIRED):
        return False
    return msg.startswith('暂不支持') or bool(matched and not msg.startswith(('地区限制', '视频不可用', '请求过于频繁')))
