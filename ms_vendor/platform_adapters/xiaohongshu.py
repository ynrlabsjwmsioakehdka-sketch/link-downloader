"""Xiaohongshu note extraction (video and image posts) from page data."""
import html
import json
import re
from urllib.parse import parse_qs, quote, urlparse

import requests
from bs4 import BeautifulSoup

from ms_vendor.core.http import TIMEOUT, USER_AGENT, configure_proxy, metadata_session
from ms_vendor.core.media import download_assets
from ms_vendor.platform_adapters.base import ParseRejected, PlatformAdapter


_MOBILE_UA = ('Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/131.0.0.0 Mobile Safari/537.36')


def _as_int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _as_url(value):
    if not isinstance(value, str):
        return ''
    value = html.unescape(value.strip())
    if value.startswith('//'):
        return 'https:' + value
    return value.replace('http://', 'https://', 1) if value.startswith(('https://', 'http://')) else ''


def _object(value):
    """同一字段在两种页面模板里可能是对象，也可能是 JSON 字符串。"""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _renditions(*sources):
    """按分辨率、兼容性、码率排序。同一媒体在多种模板中出现时合并其备选地址。"""
    unique = {}
    for source in sources:
        for codec, items in _object(source).items():
            if isinstance(items, dict):
                items = [items]
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                backups = item.get('backup_urls') or item.get('backupUrls') or []
                if not isinstance(backups, list):
                    backups = [backups]
                urls = [_as_url(u) for u in [item.get('master_url') or item.get('masterUrl'), *backups]]
                urls = list(dict.fromkeys(u for u in urls if u))
                if not urls:
                    continue
                url = urls[0]
                if url in unique:
                    previous = unique[url]
                    previous['backupUrls'] = list(dict.fromkeys(previous['backupUrls'] + urls[1:]))
                    continue
                unique[url] = {
                    **item, 'masterUrl': url, 'backupUrls': urls[1:],
                    'codec': str(item.get('videoCodec') or item.get('video_codec') or codec).lower(),
                    'audioCodec': item.get('audioCodec') or item.get('audio_codec'),
                    'width': _as_int(item.get('width')), 'height': _as_int(item.get('height')),
                    'avgBitrate': _as_int(item.get('avg_bitrate') or item.get('avgBitrate')),
                }
    def rank(item):
        w, h = item['width'], item['height']
        return (min(w, h) if w and h else w or h, item['codec'].startswith(('h264', 'avc')), item['avgBitrate'])
    return sorted(unique.values(), key=rank, reverse=True)


def _caption(note):
    tags = list(dict.fromkeys(item.get('name', '').strip().lstrip('#') for item in note.get('tagList') or []
                             if isinstance(item, dict) and isinstance(item.get('name'), str)))
    desc = str(note.get('desc') or note.get('title') or '').strip()
    # 两种页面中有的把话题放在正文中，有的只放在 tagList。
    missing = ' '.join('#' + t for t in tags if t and '#' + t not in desc)
    return '\n'.join(part for part in (desc, missing) if part), tags


class XiaohongshuAdapter(PlatformAdapter):
    platform_id = 'xiaohongshu'
    name = short_name = folder_name = '小红书'
    accent = '#ff2442'
    description = '粘贴小红书视频或图文笔记链接，保存页面提供的最高可用画质。验证时可选择浏览器模式。'
    placeholder = '粘贴完整分享文案或小红书链接（请保留 xsec_token）'
    # Share links moved from xhslink.com to xhslink.cn (2025+); both stay valid,
    # and the mobile host m.xiaohongshu.com also serves note pages.  A copied
    # share text sometimes loses the scheme ("www.xiaohongshu.com/explore/…"),
    # so it is optional here and restored by extract_url().
    pattern = re.compile(
        r'(?<![A-Za-z0-9.-])(?:https?://)?(?:'
        r'(?:(?:www|m)\.)?xiaohongshu\.com/(?:explore/|discovery/item/|note/|user/profile/[a-z0-9]+/)[^\s<>"\']+'
        r'|(?:(?:www|m)\.)?xhslink\.(?:com|cn)/[^\s<>"\']+'
        r'|(?:(?:www|m)\.)?xiaohongshu\.com/xhs/[^\s<>"\']+'
        r')', re.I)

    _signed_image_pattern = re.compile(
        r'https?://sns-webpic[\w.-]+\.xhscdn\.com/[^"\'\\\s<>]+?!nd_dft[a-z0-9_]*(?:\?[^"\'\\\s<>]*)?', re.I)
    _undefined_pattern = re.compile(r'"(?:\\.|[^"\\])*"|\bundefined\b')
    _note_path_pattern = re.compile(
        r'xiaohongshu\.com/(?:explore|discovery/item|note)/([0-9a-zA-Z]+)', re.I)

    _headers = {'Referer': 'https://www.xiaohongshu.com/', 'User-Agent': USER_AGENT}

    def __init__(self):
        self.session = metadata_session()
        self.session.headers.update({
            'User-Agent': USER_AGENT,
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.7',
        })

    def can_handle(self, text):
        return bool(self.pattern.search(text or ''))

    def extract_url(self, text):
        text = html.unescape(text or '').replace('\\_', '_').replace('\\&', '&')
        match = self.pattern.search(text)
        if not match:
            raise ValueError('没有识别到小红书视频笔记链接')
        url = match.group().rstrip('。，,;；!！)]}）')
        if not url.lower().startswith(('http://', 'https://')):
            url = 'https://' + url.lstrip('/')
        return url

    def parse(self, share_text, options=None):
        url = self.extract_url(share_text)
        configure_proxy(self.session, options)
        ua = _MOBILE_UA if (options or {}).get('mobile') else USER_AGENT
        self.session.headers['User-Agent'] = ua
        self._headers = {**self._headers, 'User-Agent': ua}
        attempts = [url]
        last_error = None
        seen = set()
        while attempts and len(seen) < 5:
            candidate = attempts.pop(0)
            if candidate in seen:
                continue
            seen.add(candidate)
            try:
                text, final_url = self._fetch_page(candidate)
            except requests.RequestException as exc:
                # 只在传输失败或短链失效时更换官方短链域名。保留分享路径大小写。
                last_error = ValueError('小红书页面请求失败，请检查网络后重试')
                last_error.__cause__ = exc
                final_url = candidate
            else:
                try:
                    return self.parse_html(text, url, final_url or candidate)
                except ParseRejected:
                    raise
                except ValueError as exc:
                    last_error = exc
            for alternate in self._alternate_urls(final_url, candidate, url):
                if alternate != final_url and alternate not in attempts and alternate not in seen:
                    attempts.append(alternate)
        if last_error:
            raise last_error
        raise ValueError('无法读取小红书笔记，请从小红书重新复制分享链接')

    @classmethod
    def _alternate_urls(cls, final_url, source_url, original_url):
        """Rebuild the canonical note URLs so one blocked path can be retried."""
        if cls._is_short_link(source_url) and cls._is_short_link(final_url):
            u = urlparse(source_url)
            if re.fullmatch(r'/[a-zA-Z]/[a-zA-Z0-9_-]+/?', u.path):
                host = 'xhslink.cn' if u.hostname.endswith('.com') else 'xhslink.com'
                return [u._replace(scheme='https', netloc=host).geturl()]
        valid = re.compile(r'[0-9a-zA-Z]{16,}')
        note_id = cls._note_id(final_url)
        if not valid.fullmatch(note_id or ''):
            note_id = cls._note_id(source_url)
        if not valid.fullmatch(note_id or ''):
            return []
        token = ''
        origin = ''
        for candidate_url in (final_url, source_url, original_url):
            query = parse_qs(urlparse(candidate_url or '').query)
            token = (query.get('xsec_token') or [''])[0]
            origin = (query.get('xsec_source') or [''])[0]
            if token:
                break
        origin = quote(origin or 'pc_share', safe='')
        suffix = f'?xsec_token={quote(token, safe="")}&xsec_source={origin}' if token else ''
        urls = []
        for host in ('www.xiaohongshu.com', 'm.xiaohongshu.com'):
            for path in ('explore', 'discovery/item'):
                candidate = f'https://{host}/{path}/{note_id}{suffix}'
                if candidate != original_url:
                    urls.append(candidate)
        return urls

    def _fetch_page(self, url, hops=0):
        """Fetch a share link, following JS/meta redirects short links may use."""
        with self.session.get(url, timeout=TIMEOUT) as response:
            status = response.status_code
            text = response.text
            final_url = response.url
            # 短链经笔记地址重定向到缺省的错误页时，原始目标仍在跳转历史中。
            history = [r.url for r in response.history if self._note_path_pattern.search(r.url)]
        path = urlparse(final_url).path.lower()
        if status == 401 or path.startswith(('/login', '/captcha', '/verify')):
            raise ParseRejected('需要登录小红书或完成验证，请在网站登录后重试')
        if status in (403, 429, 451):
            raise ParseRejected(f'小红书限制了当前请求（{status}），请稍后再试')
        if status in (200, 404) and history and not self._note_path_pattern.search(final_url):
            return '', history[0]
        response.raise_for_status()
        if hops < 3 and self._is_short_link(final_url):
            # Some share links answer 200 with a script redirect instead of a 302.
            target = self._short_link_target(text)
            if target and target != url and self.pattern.fullmatch(target):
                return self._fetch_page(target, hops + 1)
        return text, final_url

    @staticmethod
    def _is_short_link(url):
        return (urlparse(url or '').hostname or '') in ('xhslink.com', 'xhslink.cn',
                                                       'www.xhslink.com', 'www.xhslink.cn',
                                                       'm.xhslink.com', 'm.xhslink.cn')

    @staticmethod
    def _short_link_target(text):
        text = re.sub(r'\\u002[fF]', '/', (text or '').replace(r'\/', '/')).replace(r'\u0026', '&')
        for pattern in (
            r'<meta[^>]+http-equiv=["\']refresh["\'][^>]+content=["\'][^"\']*url=([^"\'>\s]+)',
            r'(?:window\.)?location\.(?:replace|href)\s*[=(]\s*["\'](https?://[^"\']+)',
            r'["\'](https?://(?:www|m)\.xiaohongshu\.com/(?:explore|discovery/item|note)/[^"\']+)',
        ):
            match = re.search(pattern, text or '', re.I)
            if match:
                return html.unescape(match.group(1)).replace('\\u002F', '/')
        return ''

    def parse_html(self, text, source_url, final_url=None):
        note_id = self._note_id(final_url or source_url)
        soup = BeautifulSoup(text, 'html.parser')
        for script in soup.find_all('script'):
            raw = script.string or ''
            if 'window.__INITIAL_STATE__' not in raw:
                continue
            assignment = re.search(r'window\.__INITIAL_STATE__\s*=\s*', raw)
            if not assignment:
                continue
            raw = raw[assignment.end():]
            # Replace JavaScript undefined only outside JSON string literals.
            raw = re.sub(self._undefined_pattern,
                         lambda m: 'null' if m.group() == 'undefined' else m.group(), raw)
            try:
                # The script can hold statements after the JSON blob; a plain
                # json.loads() crashes on that trailing data and loses the
                # whole note, so consume only the first JSON value.
                state, _ = json.JSONDecoder().raw_decode(raw)
            except (ValueError, TypeError):
                continue
            if not isinstance(state, dict):
                continue
            short = self._is_short_link(final_url or source_url)
            note = self._find_note(state, note_id, short)
            if not note and (_object(state.get('note')).get('noteDetailMap') or self._mobile_note(state)):
                raise ParseRejected('页面只返回了推荐作品，请重新复制要下载的笔记链接')
            if note:
                try:
                    return self.parse_note(note, source_url, final_url, page_html=text)
                except ValueError:
                    if note.get('type') != 'video':
                        raise
                    # 视频页的 SSR 有时只留封面，公开播放器地址仍在 og:video。
                    rescued = self._parse_page_media(text, source_url, final_url, note_id)
                    if not rescued:
                        raise
                    rescued['description'], rescued['tags'] = _caption(note)
                    rescued['author'] = self._author(note)
                    return rescued
        rescued = self._parse_page_media(text, source_url, final_url, note_id)
        if rescued:
            return rescued
        raise ValueError('未找到目标笔记。请在小红书确认作品仍可访问并重新复制完整分享链接。')

    @classmethod
    def _note_id(cls, url):
        path = urlparse(url or '').path.rstrip('/')
        if '/discovery/item/' in path or '/explore/' in path or '/note/' in path:
            return path.split('/')[-1].split('?')[0]
        match = cls._note_path_pattern.search(url or '')
        return match.group(1) if match else path.split('/')[-1]

    @staticmethod
    def _mobile_note(state):
        # 移动端模板也有推荐、评论与失效页缓存。只读取页面的主笔记。
        obj = state
        for key in ('noteData', 'data', 'noteData'):
            obj = obj.get(key) if isinstance(obj, dict) else None
        return obj if isinstance(obj, dict) else None

    @staticmethod
    def _author(note):
        user = _object(note.get('user'))
        return user.get('nickname') or user.get('nickName') or ''

    @classmethod
    def _find_note(cls, state, note_id, short=False):
        """Locate the note in the SSR state, tolerating a mismatched entry key."""
        details = _object(_object(state.get('note')).get('noteDetailMap'))
        entry = details.get(note_id) if note_id else None
        note = entry.get('note') if isinstance(entry, dict) else None
        if isinstance(note, dict) and note and note.get('noteId', note_id) == note_id:
            return note
        # A short link may keep its own id in the URL; fall back to the note the
        # page actually rendered, identified by noteId rather than by position.
        for value in details.values():
            candidate = value.get('note') if isinstance(value, dict) else None
            if isinstance(candidate, dict) and note_id and candidate.get('noteId') == note_id:
                return candidate
        mobile = cls._mobile_note(state)
        if mobile:
            if mobile.get('noteId') == note_id or (short and mobile.get('noteId')):
                return mobile
            return None
        if short and len(details) == 1:
            only = next(iter(details.values()))
            candidate = only.get('note') if isinstance(only, dict) else None
            if isinstance(candidate, dict) and candidate:
                return candidate
        return None

    def _parse_page_media(self, text, source_url, final_url, note_id):
        """Last-resort rescue when the SSR blob is missing but media tags exist."""
        soup = BeautifulSoup(text, 'html.parser')
        def meta(name):
            node = soup.find('meta', property=name) or soup.find('meta', attrs={'name': name})
            return node.get('content', '') if node else ''

        canonical = meta('og:url')
        if canonical:
            canonical_id = self._note_id(canonical)
            if self._is_short_link(final_url or source_url):
                note_id = canonical_id
            elif canonical_id != note_id:
                return None
        urls = [_as_url(meta(key)) for key in ('og:video:secure_url', 'og:video:url', 'og:video')]
        players = soup.select('video')
        if len(players) == 1:
            urls.extend(_as_url(node.get('src')) for node in (players[0], *players[0].select('source')))
        urls = list(dict.fromkeys(url for url in urls if url))
        if not urls:
            return None
        title = (meta('og:title') or (soup.title.get_text(strip=True) if soup.title else '') or '小红书视频')[:100]
        cover = _as_url(meta('og:image'))
        return {'success': True, 'platform': self.platform_id, 'content_type': 'video',
                'title': title, 'description': meta('og:description'), 'author': '', 'work_id': note_id,
                'source_url': source_url, 'final_url': final_url or source_url,
                'cover': cover, 'asset_count': 1, 'warnings': [],
                '_request_headers': self._headers,
                'assets': [{'type': 'video', 'index': 1, 'url': urls[0],
                            'backup_urls': urls[1:], 'preview_url': cover,
                            'filename': 'video.mp4'}]}

    def parse_note(self, note, source_url, final_url=None, page_html=''):
        video = _object(note.get('video'))
        if note.get('type') == 'video' and not video:
            raise ValueError('小红书视频笔记未提供播放地址')
        if not video or (note.get('type') == 'normal' and note.get('imageList')):
            images = [item for item in note.get('imageList') or []
                      if isinstance(item, dict)]
            if not images:
                raise ValueError('该笔记没有可下载的视频或图片，可能需要登录或作品已失效')
            return self._parse_image_note(note, images, source_url, final_url, page_html)
        media = _object(video.get('media'))
        v2 = _object(video.get('mediaV2') or video.get('media_v2'))
        nested = _object(v2.get('video'))
        candidates = _renditions(media.get('stream'), v2.get('stream'), nested.get('stream'), video.get('stream'))
        urls = []
        # The page can advertise a higher-quality casting stream in mediaV2.
        opaque = _object(nested.get('opaque1'))
        for key in ('hd_screencast_stream', 'default_screencast_stream'):
            stream = opaque.get(key)
            if isinstance(stream, str) and stream.startswith(('http://', 'https://')):
                urls.append(stream)
        for item in candidates:
            urls.extend([item['masterUrl'], *item['backupUrls']])
        urls = list(dict.fromkeys(u.replace('http://', 'https://', 1) for u in urls if u.startswith(('http://', 'https://'))))
        if not urls:
            raise ValueError('该笔记没有提供可下载视频，可能需要登录或作品已失效')
        first = next((i for i in note.get('imageList') or [] if isinstance(i, dict)), {})
        cover = _as_url(first.get('urlDefault') or first.get('urlPre') or first.get('url'))
        if not cover:
            first_frame = _object(video.get('image')).get('firstFrame') or ''
            thumb = video.get('thumbnail') or ''
            cover = _as_url(first_frame) or _as_url(thumb)
        result = {'success': True, 'platform': self.platform_id, 'content_type': 'video',
                'title': note.get('title') or (note.get('desc') or '')[:60] or '小红书视频',
                'author': self._author(note),
                'work_id': note.get('noteId', ''), 'source_url': source_url,
                'final_url': final_url or source_url, 'cover': cover,
                'asset_count': 1, 'warnings': [], 'quality': self._video_quality(candidates),
                '_request_headers': self._headers,
                'assets': [{'type': 'video', 'index': 1, 'url': urls[0],
                            'backup_urls': urls[1:], 'preview_url': cover, 'filename': 'video.mp4'}]}

        result['duration'] = _as_int(_object(video.get('capa')).get('duration'))
        result['description'], result['tags'] = _caption(note)
        formats = {}
        for item in candidates:
            media_url, height = item['masterUrl'], item['height']
            formats[media_url] = {
                'format_id': f"xhs-{height}-{len(formats)}", 'url': media_url,
                'url_candidates': [media_url, *item['backupUrls']], 'protocol': 'https', 'ext': 'mp4',
                'width': item['width'], 'height': height,
                'fps': _as_int(item.get('fps')), 'vcodec': item['codec'],
                'acodec': item['audioCodec'], 'tbr': item['avgBitrate'] / 1000,
                'filesize': _as_int(item.get('size') or 0) or None, 'http_headers': self._headers,
            }
        if formats:
            result['_native_info'] = {
                'id': result['work_id'] or self._note_id(final_url or source_url),
                'title': result['title'], 'uploader': result['author'], 'thumbnail': cover,
                'extractor_key': 'XiaoHongShuNote', 'extractor': 'XiaoHongShuNote',
                'description': result['description'], 'tags': result['tags'], 'duration': result['duration'],
                'webpage_url': final_url or source_url, 'original_url': source_url,
                'formats': list(formats.values()), 'http_headers': self._headers,
            }
        return result

    @staticmethod
    def _video_quality(candidates):
        if not candidates:
            return ''
        w, h = candidates[0]['width'], candidates[0]['height']
        side = min(w, h) if w and h else w or h
        return f'{side}p' if side else ''

    def _parse_image_note(self, note, images, source_url, final_url, page_html):
        signed = self._collect_signed_image_urls(page_html)
        assets = []
        for position, image in enumerate(images, start=1):
            candidates = self._image_candidates(image, signed)
            if not candidates:
                raise ValueError(f'小红书第 {position} 张图片缺少素材地址')
            preview = _as_url(image.get('urlPre') or image.get('urlDefault')) or candidates[0]
            assets.append({
                'type': 'image', 'index': position,
                'url': candidates[0] if candidates else '',
                'fallback_urls': candidates[1:],
                'preview_url': preview,
                'filename': f'{position:02d}.jpg',
                'width': image.get('width'), 'height': image.get('height'),
                'is_original': '!' not in urlparse(candidates[0]).path,
            })
            if image.get('livePhoto'):
                live = [url for stream in _renditions(image.get('stream'))
                        for url in [stream['masterUrl'], *stream['backupUrls']]]
                if live:
                    assets.append({'type': 'live', 'index': position, 'url': live[0],
                                   'backup_urls': live[1:], 'filename': f'{position:02d}.mp4'})
        cover = _as_url(images[0].get('urlPre') or images[0].get('urlDefault') or images[0].get('url'))
        title = note.get('title') or (note.get('desc') or '')[:60] or '小红书图文'
        widths = [_as_int(item.get('width') or 0) for item in images]
        heights = [_as_int(item.get('height') or 0) for item in images]
        best = max(zip(widths, heights), default=(0, 0))
        quality = (f"{len(images)} 张图 · 最高 {best[0]}×{best[1]}"
                   if best[0] else f"{len(images)} 张图")
        desc, tags = _caption(note)
        return {'success': True, 'platform': self.platform_id, 'content_type': 'note',
                'title': title, 'description': desc, 'tags': tags,
                'author': self._author(note),
                'work_id': note.get('noteId', ''), 'source_url': source_url,
                'final_url': final_url or source_url, 'cover': cover or assets[0]['preview_url'],
                'asset_count': len(assets), 'warnings': [], 'quality': quality, '_request_headers': self._headers,
                'assets': assets}

    @classmethod
    def _collect_signed_image_urls(cls, page_html):
        """Fresh ``!nd_dft`` image URLs signed for this exact page response.

        The SSR state sometimes lists unsigned image keys whose CDN signature
        check answers 403, while the same page embeds signed ``!nd_dft`` URLs
        elsewhere (og:image, preload, live-photo data).  Those work for plain
        HTTP downloads, so they are the first choice per image.
        """
        if not page_html:
            return []
        found = re.findall(cls._signed_image_pattern, html.unescape(page_html.replace('\\u002F', '/')))
        ordered = []
        for url in found:
            https_url = url.replace('http://', 'https://', 1)
            if https_url not in ordered:
                ordered.append(https_url)
        return ordered

    @staticmethod
    def _image_key(image):
        source = image.get('urlDefault') or image.get('urlPre') or ''
        segment = urlparse(source).path.rsplit('/', 1)[-1]
        return segment.split('!', 1)[0] or ''

    def _image_candidates(self, image, signed_urls):
        """Ordered download candidates: signed originals first, previews last."""

        key = self._image_key(image)
        urls = [image.get('urlOriginal'), image.get('originUrl')]
        shown = image.get('urlDefault') or image.get('url') or image.get('urlPre') or ''
        parts = urlparse(shown)
        path = parts.path.strip('/').split('/')
        if (parts.hostname or '').endswith('.xhscdn.com') and len(path) >= 3:
            media_id = '/'.join(path[2:]).split('!')[0]
            if re.fullmatch(r'[a-zA-Z0-9/_-]+', media_id):
                urls.append(f'https://sns-img-bd.xhscdn.com/{media_id}')
        urls.extend(url for url in signed_urls if key and self._image_key({'urlDefault': url}) == key)
        scenes = [item for item in image.get('infoList') or [] if isinstance(item, dict)]
        for item in scenes:
            if item.get('imageScene') == 'WB_DFT':
                urls.append(item.get('url'))
        urls.extend((image.get('urlDefault'), image.get('url'), image.get('urlPre')))
        urls.extend(item.get('url') for item in scenes)
        return list(dict.fromkeys(u for u in map(_as_url, urls) if u))

    def download(self, parsed, output_dir, options, task):
        return download_assets(parsed, output_dir, options, task)
