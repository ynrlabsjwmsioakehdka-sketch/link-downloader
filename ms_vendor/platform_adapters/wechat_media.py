"""Public media embedded in a WeChat article. Never execute page JavaScript."""
from __future__ import annotations

import html
import re
from collections import Counter, OrderedDict
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

MEDIA = (
    "video,audio,mpvoice,mpvideo,qqmusic,mp-common-videosnap,mp-common-mpaudio,"
    "iframe,embed,[data-mpvid],[data-vid],.js_video_channel_container,"
    ".js_audio_area[data-voiceid],.js_audio_area[data-mediaid],.js_audio_area[data-audio-url],"
    "[voice_encode_fileid],[data-voice_encode_fileid],"
    "a[href*='v.qq.com/x/page/'],a[href*='v.qq.com/x/cover/']"
)
_LABEL = {"image": "图片", "audio": "音频", "video": "视频"}
_PREFIX = {"image": "img", "audio": "audio", "video": "video"}
_EXT = {
    "image": ("jpg", "jpeg", "gif", "webp", "png", "bmp", "avif", "heic"),
    "video": ("mp4", "webm", "mov", "m4v", "mkv", "m3u8", "mpd"),
    "audio": ("mp3", "ogg", "m4a", "aac", "wav", "flac", "opus", "m3u8"),
}
_URL = re.compile(r"""(?:https?:)?//[^\s"'<>\\]+""", re.I)
_WX_VIDEO_ID = re.compile(r"\bwxv_[\w-]+\b")
_CDN = re.compile(r"^(.+?)(?:\.f(\d+))?\.mp4$", re.I)


def unescape(value):
    """Undo JS string escaping in JsDecode(...) or serialized JSON fields."""
    value = str(value or "").replace(r"\/", "/")
    value = re.sub(r"\\(?:u00|x)([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16)), value)
    return html.unescape(value).strip()


def absolute(value, page):
    value = unescape(value)
    if re.match(r"^(?:https?%3a)?%2f%2f", value, re.I):
        # WeChat URL-encodes the entire data-cover value, including the scheme.
        value = unquote(value)
    if not value or value.startswith("#") or any(c in value for c in "\r\n\\"):
        return ""
    try:
        url = urlsplit(urljoin(page, value))
        if url.scheme not in ("https", "http") or not url.hostname or url.username is not None:
            return ""
        return url._replace(fragment="").geturl()
    except ValueError:
        return ""


def _ext(url, kind):
    path = urlsplit(url).path.lower()
    ext = path.rsplit(".", 1)[-1]
    return ext if ext in _EXT[kind] else ""


def _urls(values):
    return list(dict.fromkeys(v for v in values if v))


def _stream_key(url):
    # Only qpic has this rendition naming contract. Two unrelated hosts can
    # both serve /video.mp4, and some CDNs distinguish videos by query string.
    u = urlsplit(url)
    stem = _CDN.match(u.path)
    if u.hostname == "mpvideo.qpic.cn" and stem:
        return ("mpvideo", stem[1])
    return ("url", url)


def originals(src):
    """Only upgrade known mmbiz size aliases. Preserve signatures and source fallback."""
    u = urlsplit(src)
    if u.hostname not in ("mmbiz.qpic.cn", "mmbiz.qlogo.cn") or not u.path.startswith(("/mmbiz", "/sz_mmbiz")):
        return [src]
    path = re.sub(r"/\d{1,4}$", "/0", u.path)
    original = u._replace(scheme="https", path=path).geturl()
    return _urls([original, src])


def _ordered_streams(items):
    """One video per ID. Prefer the highest resolution; keep mirrors for retry."""
    def rank(item):
        def number(key):
            try:
                return int(item.get(key) or 0)
            except (TypeError, ValueError):
                return 0
        # CDN rendition IDs do not encode quality. Use declared dimensions and bitrate.
        codec = str(item.get("vcodec") or item.get("codec") or "").lower()
        return (number("height"), number("width"), number("video_quality_level"),
                codec.startswith(("avc", "h264")), number("bitrate"), number("filesize"))

    return _urls(x["url"] for x in sorted(items, key=rank, reverse=True))


def _rendition(data, match):
    """Read only numeric and codec fields of the enclosing variant, never evaluate JS."""
    start = data.rfind("{", max(0, match.start() - 2500), match.start())
    end = data.find("}", match.end(), match.end() + 2500)
    if start == -1 or end == -1:
        return {}
    fields = data[start:match.start()] + " " + data[match.end():end]
    if "{" in fields[1:] or "}" in fields:
        return {}
    return dict(re.findall(
        r"""\b(height|width|video_quality_level|bitrate|filesize|vcodec|codec)["']?\s*:\s*["']?([a-zA-Z0-9.]+)""",
        fields,
    ))


def script_media(soup, page, rendered):
    """Group quality variants by CDN stem, keeping independent videos separate."""
    streams = OrderedDict()
    stream_ids = {}
    covers = []
    audio = []
    for script in soup.find_all("script"):
        data = unescape(script.string)
        if not data:
            continue
        for match in _URL.finditer(data):
            url = absolute(match[0], page)
            if not url:
                continue
            u = urlsplit(url)
            key = data[max(0, match.start() - 60):match.start()]
            if re.search(r"""(?:msg_cdn_url|cover_url|video_cover|cdn_url_16_9)["']?\s*[:=]\s*(?:JsDecode\()?["']$""", key):
                covers.append(url)
                continue
            if _ext(url, "audio") and re.search("audio_url|voice_url|music_url", key, re.I):
                audio.append(url)
                continue
            if not (u.hostname == "mpvideo.qpic.cn" or re.search(
                r"\b(?:video_url|play_url|mp4_url|playurl)\b", key, re.I
            ) or "mp_video_trans_info" in data[max(0, match.start() - 1024):match.start()]):
                continue
            if _ext(url, "video") or u.hostname == "mpvideo.qpic.cn":
                identity = _stream_key(url)
                streams.setdefault(identity, []).append({"url": url, **_rendition(data, match)})
                if identity not in stream_ids and u.hostname == "mpvideo.qpic.cn":
                    before = data[max(0, match.start() - 20000):match.start()]
                    prefix, sep, records = before.rpartition("mp_video_trans_info")
                    if sep and "]" not in records:
                        ids = re.findall(r"""\bvideo_id["']?\s*:\s*["'](wxv_[\w-]+)""", prefix[-3000:])
                        if ids:
                            stream_ids[identity] = ids[-1]
    for url in rendered:
        stem = _CDN.match(urlsplit(url).path)
        if stem:
            group = streams.setdefault(_stream_key(url), [])
            same = next((item for item in group if urlsplit(item["url"]).path == urlsplit(url).path), {})
            group.insert(0, {**same, "url": url})
    ids = {item["url"]: stream_ids[key] for key, group in streams.items()
           if key in stream_ids for item in group}
    return [_ordered_streams(group) for group in streams.values()], _urls(audio), _urls(covers), ids


def _tencent(page, proxy):
    """Resolve a public v.qq.com video via the installed native extractor, lazily."""
    from app.core import yt

    with yt().YoutubeDL({
        **({"proxy": proxy} if proxy else {}),
        "noplaylist": True, "quiet": True, "no_warnings": True, "socket_timeout": 8,
        "extractor_retries": 1, "logger": _QuietLogger(),
    }) as ydl:
        info = ydl.extract_info(page, download=False)
    sources = _tencent_sources(info.get("formats") or [info], page)
    return list(sources), absolute(info.get("thumbnail"), page), sources


def _tencent_sources(formats, page):
    """Never promote an audio rendition to a video. Respect the extractor's stream pairs."""
    def media_url(fmt):
        # Fragmented DASH needs the MPD, not the base URL of its first fragment.
        url = fmt.get("manifest_url") if fmt.get("protocol") == "http_dash_segments" else fmt.get("url")
        return absolute(url, page) if url else ""

    def source(fmt):
        headers = {k.title(): v for k, v in (fmt.get("http_headers") or {}).items()
                   if k.lower() in {"user-agent", "referer", "origin", "accept"}}
        headers.setdefault("Referer", page)
        return {"url": media_url(fmt), "headers": headers,
                "playlist": fmt.get("protocol") in {"m3u8", "m3u8_native", "http_dash_segments"}}

    def rank(fmt):
        return (fmt.get("height") or 0, fmt.get("width") or 0,
                str(fmt.get("vcodec")).startswith(("avc", "h264")), fmt.get("acodec") != "none",
                fmt.get("tbr") or 0)

    usable = [fmt for fmt in reversed(formats) if not fmt.get("has_drm")
              and fmt.get("protocol") in ("http", "https", "m3u8", "m3u8_native", "http_dash_segments")
              and media_url(fmt)]
    audio = [f for f in usable if f.get("vcodec") == "none" and f.get("acodec") != "none"]
    result = {}
    for fmt in sorted(usable, key=rank, reverse=True):
        if fmt.get("vcodec") == "none":
            continue
        stream = source(fmt)
        if fmt.get("acodec") == "none" and fmt.get("protocol") != "http_dash_segments":
            pairs = [a for a in audio if a.get("protocol") != "http_dash_segments"]
            if not pairs:
                continue
            def audio_rank(a):
                return (bool(fmt.get("manifest_url") and a.get("manifest_url") == fmt["manifest_url"]),
                        str(a.get("acodec")).startswith(("aac", "mp4a")), a.get("abr") or 0)
            stream["audio"] = source(max(pairs, key=audio_rank))
        result.setdefault(stream["url"], stream)
    return result


class _QuietLogger:
    """Avoid logging signed CDN URLs via yt-dlp diagnostics."""
    def debug(self, msg):
        pass
    info = warning = error = debug


def _mpvideo(session, vid, page):
    response = session.get(
        "https://mp.weixin.qq.com/mp/videoplayer?" + urlencode(
            {"action": "get_mp_video_play_url", "vid": vid}
        ), headers={"Referer": page}, timeout=(5, 10),
    )
    response.raise_for_status()
    data = response.json()
    items = data.get("url_info") or data.get("mp_video_trans_info") or []
    if isinstance(items, dict):
        items = [items]
    return _ordered_streams([{**item, "url": absolute(item["url"], page)} for item in items
                             if isinstance(item, dict) and item.get("url")])


class ArticleMedia:
    """Collect resources once, assign stable Markdown slots and preserve every occurrence."""

    def __init__(self, soup: BeautifulSoup, page: str, session, rendered=()):
        self.page = page
        self.session = session
        self.assets = []
        self.warnings = []
        self.by_url = {}
        self.by_id = {}
        self.count = Counter()
        self.players = Counter()
        self.video_groups, self.audio, self.covers, self.stream_ids = script_media(soup, page, rendered)

    def add(self, kind, urls, role, headers=None):
        urls = _urls(urls)
        if not urls:
            return None
        for url in urls:
            if cached := self.by_url.get((kind, url)):
                cached["alternatives"] = _urls(cached["alternatives"] + urls)
                cached["alternatives"] = [u for u in cached["alternatives"] if u != cached["url"]]
                for alias in urls:
                    self.by_url.setdefault((kind, alias), cached)
                if role not in cached["roles"]:
                    cached["roles"].append(role)
                return cached
        url = urls[0]
        ext = _ext(url, kind)
        if not ext or ext in ("m3u8", "mpd"):
            ext = _EXT[kind][0]
        self.count[kind] += 1
        index = self.count[kind]
        prefix = _PREFIX[kind]
        asset = {
            "type": kind, "index": len(self.assets) + 1, "url": url, "alternatives": urls[1:],
            "filename": f"{prefix}-{index:03d}.{ext}", "source": "wechat_article",
            "http_headers": {"Referer": self.page, **(headers or {})}, "roles": [role],
            "placeholder": f"__WX_{prefix.upper()}_{index:03d}__",
            "label": f"{_LABEL[kind]} {index}",
        }
        if kind == "image":
            asset["preview_url"] = urls[-1]
        for item in urls:
            self.by_url[(kind, item)] = asset
        self.assets.append(asset)
        return asset

    def image(self, raw, role="body"):
        src = absolute(raw, self.page)
        return self.add("image", originals(src), role) if src else None

    def _take_stream(self, ident, allow_unlabelled):
        """Prefer an exact ID. A blob player without an ID cannot consume a named group."""
        selected = None
        for group in self.video_groups:
            ids = set(_WX_VIDEO_ID.findall(group[0]))
            if group[0] in self.stream_ids:
                ids.add(self.stream_ids[group[0]])
            if ident and ident in ids:
                selected = group
                break
            if allow_unlabelled and not ids and selected is None:
                selected = group
        if selected:
            self.video_groups.remove(selected)
        return selected or []

    def _resolve(self, node: Tag, kind: str):
        attrs = ("data-video-url", "data-mp4") if kind == "video" else (
            "data-audio-url", "data-audiourl", "audiourl", "musicurl")
        attrs += ("data-playurl", "data-play-url", "data-url", "data-src", "src")
        raw = [item.get(attr) for item in [node, *node.select("source," + kind)] for attr in attrs
               if not (kind == "video" and str(item.get("type", "")).lower().startswith("audio/"))]
        if node.name == "a":
            raw.append(node.get("href"))
        raw = [v for v in raw if v and not re.fullmatch(r"[\w-]+", str(v))]
        urls = _urls(absolute(v, self.page) for v in raw)
        vid = node.get("data-mpvid") or node.get("data-vid") or node.get("vid") or node.get("mpvid")
        voice = (node.get("voice_encode_fileid") or node.get("data-voice_encode_fileid")
                 or node.get("data-voiceid") or node.get("data-mediaid"))
        tencent = ""
        direct = []
        for url in urls:
            u = urlsplit(url)
            query = parse_qs(u.query)
            if u.hostname in ("v.qq.com", "video.qq.com", "imgcache.qq.com", "m.v.qq.com"):
                video = re.search(r"/(?:x/page|x/cover/[^/]+|page/././.)/(\w+)", u.path)
                tencent = (query.get("vid") or [video[1] if video else vid])[0]
                continue
            if u.hostname == "mp.weixin.qq.com" and u.path in ("/mp/readtemplate", "/mp/videoplayer"):
                vid = vid or (query.get("vid") or [""])[0]
                continue
            if kind == "video" and _ext(url, "audio") and not _ext(url, "video"):
                continue
            if _ext(url, kind) or ((kind == "audio" or node.name in ("video", "mpvideo"))
                                   and not _ext(url, "image")) or u.hostname == "mpvideo.qpic.cn":
                direct.append(url)
        ident = str(tencent or vid or voice or "")
        if (kind, ident) in self.by_id:
            cached = self.by_id[kind, ident]
            return self.add(kind, [cached["url"], *direct], "body")
        if kind == "video" and direct:
            # A rendered player may expose only the selected low rendition.
            keys = {_stream_key(url) for url in direct}
            for group in self.video_groups.copy():
                if _stream_key(group[0]) in keys:
                    direct = _urls([*group, *direct])
                    self.video_groups.remove(group)
            if _WX_VIDEO_ID.fullmatch(ident):
                direct = _urls([*self._take_stream(ident, False), *direct])
        if voice and kind == "audio":
            direct.append("https://res.wx.qq.com/voice/getvoice?" + urlencode({"mediaid": voice}))
        headers, sources = {}, {}
        cover = ""
        if not direct and kind == "video":
            wechat_id = (node.name == "mpvideo" or node.has_attr("data-mpvid")) and not tencent
            if _WX_VIDEO_ID.fullmatch(ident) or (wechat_id and re.fullmatch(r"[A-Za-z0-9_=-]{1,100}", ident)):
                direct = self._take_stream(ident, True)
                if not direct:
                    direct = _mpvideo(self.session, ident, self.page)
            elif re.fullmatch(r"[a-zA-Z0-9]{11}", ident):
                page = f"https://v.qq.com/x/page/{ident}.html"
                direct, cover, sources = _tencent(page, self.session.proxies.get("https"))
                headers = sources[direct[0]]["headers"] if sources else {"Referer": page}
            elif self.video_groups and node.name in ("mpvideo", "video"):
                direct = self._take_stream(ident, True)
        if not direct:
            return None
        asset = self.add(kind, direct, "body", headers)
        if sources:
            asset["sources"] = sources
        if cover and (poster := self.image(cover, "poster")):
            asset["poster"] = poster["placeholder"]
        if ident:
            self.by_id[kind, ident] = asset
        return asset

    def replace_player(self, node: Tag, soup: BeautifulSoup):
        is_audio = (node.name in ("audio", "mpvoice", "qqmusic", "mp-common-mpaudio")
                    or "js_audio_area" in node.get("class", ())
                    or node.has_attr("voice_encode_fileid") or node.has_attr("data-voice_encode_fileid"))
        kind = "audio" if is_audio else "video"
        poster_url = (node.get("poster") or node.get("data-cover") or node.get("data-coverurl")
                      or node.get("data-cover-url") or node.get("albumurl"))
        poster = self.image(poster_url, "poster")
        self.players[kind] += 1
        reason = "未提供可用的公开媒体流"
        try:
            asset = self._resolve(node, kind)
        except Exception as exc:
            # One expired player cannot discard unrelated article contents.
            asset = None
            reason = f"解析失败（{type(exc).__name__}）"
        if not asset:
            missing = f"第 {self.players[kind]} 个{_LABEL[kind]}{reason}"
            self.warnings.append(missing)
            if node.name in ("a", "div", "span", "section"):
                node.insert_after(f"（{missing}）")
            else:
                node.replace_with(f"（{missing}）")
            return
        if poster:
            asset["poster"] = poster["placeholder"]
        link = soup.new_tag("a", href=asset["placeholder"])
        link.string = asset["label"]
        if node.name == "a":
            node.insert_after(link)
        else:
            node.replace_with(link)

    def remaining(self):
        for group in self.video_groups:
            self.add("video", group, "embedded")
        for url in self.audio:
            self.add("audio", [url], "embedded")
        for url in self.covers:
            self.image(url, "cover")
