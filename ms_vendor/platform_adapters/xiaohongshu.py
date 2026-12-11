"""Xiaohongshu note extraction (video and image posts) from page data."""
import html
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import requests
from bs4 import BeautifulSoup

from ms_vendor.core.files import guess_extension, platform_output_dir, safe_filename, unique_path
from ms_vendor.core.tasks import TaskContext
from ms_vendor.core.video_download import USER_AGENT, download_video
from ms_vendor.platform_adapters.base import PlatformAdapter


class XiaohongshuAdapter(PlatformAdapter):
    platform_id = 'xiaohongshu'
    name = short_name = folder_name = '小红书'
    accent = '#ff2442'
    description = '粘贴小红书视频或图文笔记链接，保存页面提供的最高可用画质。验证时可选择浏览器模式。'
    placeholder = '粘贴完整分享文案或小红书链接（请保留 xsec_token）'
    options = [{'id': 'source_mode', 'type': 'select', 'label': '解析方式', 'default': 'http',
                'choices': [{'value': 'http', 'label': '直接解析（推荐）'},
                            {'value': 'browser', 'label': '浏览器登录 / 验证'}]}]
    # Share links moved from xhslink.com to xhslink.cn (2025+); both stay valid,
    # and the mobile host m.xiaohongshu.com also serves note pages.  A copied
    # share text sometimes loses the scheme ("www.xiaohongshu.com/explore/…"),
    # so it is optional here and restored by extract_url().
    pattern = re.compile(
        r'(?:https?://)?(?:'
        r'(?:(?:www|m)\.)?xiaohongshu\.com/(?:explore/|discovery/item/|note/)[^\s<>"\']+'
        r'|(?:(?:www|m)\.)?xhslink\.(?:com|cn)/[^\s<>"\']+'
        r'|(?:(?:www|m)\.)?xiaohongshu\.com/xhs/[^\s<>"\']+'
        r')', re.I)

    _signed_image_pattern = re.compile(
        r'https?://sns-webpic[^"\'\\\s]+?!nd_dft[a-z0-9_]*', re.I)
    _undefined_pattern = re.compile(r'"(?:\\.|[^"\\])*"|\bundefined\b')
    _note_path_pattern = re.compile(
        r'xiaohongshu\.com/(?:explore|discovery/item|note)/([0-9a-zA-Z]+)', re.I)

    def __init__(self):
        self.session = requests.Session()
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
        if (options or {}).get('source_mode') == 'browser':
            from ms_vendor.core.video_browser import read_xhs_note
            note, final_url = read_xhs_note(url)
            return self.parse_note(note, url, final_url)
        # A share link can answer with the note on one host/path and fall back
        # to the 404 page on another, so try the alternates derived from the
        # note id + xsec_token before reporting failure.
        attempts = [url]
        last_error = None
        last_final = ''
        while attempts:
            candidate = attempts.pop(0)
            try:
                text, final_url = self._fetch_page(candidate)
            except requests.RequestException as exc:
                last_error = ValueError('小红书页面请求失败，请检查网络或选择浏览器模式')
                last_error.__cause__ = exc
                continue
            except ValueError as exc:
                last_error = exc
                continue
            last_final = final_url or candidate
            try:
                return self.parse_html(text, candidate, last_final)
            except ValueError as exc:
                last_error = exc
            for alternate in self._alternate_urls(last_final, candidate, url):
                if alternate not in attempts:
                    attempts.append(alternate)
            if len(attempts) > 4:
                break
        if last_error is not None and 'xsec_token' in str(last_error):
            raise last_error
        raise ValueError(
            '未找到该笔记的数据：分享链接可能缺少或已过期 xsec_token。'
            '请在 App 内重新「分享 → 复制链接」后重试，或选择「浏览器登录 / 验证」模式。'
        ) from last_error

    @classmethod
    def _alternate_urls(cls, final_url, source_url, original_url):
        """Rebuild the canonical note URLs so one blocked path can be retried."""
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
        origin = origin or 'pc_share'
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
        with self.session.get(url, timeout=(15, 40)) as response:
            status = response.status_code
            text = response.text
            final_url = response.url
        if status in (403, 429, 451):
            raise ValueError('小红书限制了当前网络请求（风控 / 频率限制），请稍后重试，或选择「浏览器登录 / 验证」模式')
        response.raise_for_status()
        if hops < 3 and self._is_short_link(final_url):
            # Some share links answer 200 with a script redirect instead of a 302.
            target = self._short_link_target(text)
            if target and target != url:
                return self._fetch_page(target, hops + 1)
        return text, final_url

    @staticmethod
    def _is_short_link(url):
        return 'xhslink.' in urlparse(url or '').netloc.lower()

    @staticmethod
    def _short_link_target(text):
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
            raw = raw.split('=', 1)[1].strip()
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
            note = self._find_note(state, note_id)
            if note:
                return self.parse_note(note, source_url, final_url, page_html=text)
        rescued = self._parse_page_media(text, source_url, final_url, note_id)
        if rescued:
            return rescued
        raise ValueError('未找到该笔记的数据。请重新复制完整分享链接，或选择浏览器模式完成登录 / 验证。')

    @classmethod
    def _note_id(cls, url):
        path = urlparse(url or '').path.rstrip('/')
        if '/discovery/item/' in path or '/explore/' in path or '/note/' in path:
            return path.split('/')[-1].split('?')[0]
        match = cls._note_path_pattern.search(url or '')
        return match.group(1) if match else path.split('/')[-1]

    @classmethod
    def _find_note(cls, state, note_id):
        """Locate the note in the SSR state, tolerating a mismatched entry key."""
        details = (state.get('note') or {}).get('noteDetailMap') or {}
        entry = details.get(note_id) if note_id else None
        note = entry.get('note') if isinstance(entry, dict) else None
        if isinstance(note, dict) and note:
            return note
        # A short link may keep its own id in the URL; fall back to the note the
        # page actually rendered, identified by noteId rather than by position.
        for value in details.values():
            candidate = value.get('note') if isinstance(value, dict) else None
            if isinstance(candidate, dict) and note_id and candidate.get('noteId') == note_id:
                return candidate
        if len(details) == 1:
            only = next(iter(details.values()))
            candidate = only.get('note') if isinstance(only, dict) else None
            if isinstance(candidate, dict) and candidate:
                return candidate
        return None

    def _parse_page_media(self, text, source_url, final_url, note_id):
        """Last-resort rescue when the SSR blob is missing but media tags exist."""
        urls = []
        for match in re.finditer(
                r'<(?:meta|video|source)[^>]+(?:content|src)=["\']'
                r'(https?://[^"\']+?(?:\.mp4|/stream/[^"\']+))["\']', text or '', re.I):
            urls.append(match.group(1))
        for match in re.finditer(
                r'"(?:masterUrl|master_url|hd_screencast_stream|default_screencast_stream)"'
                r'\s*:\s*"(https?://[^"]+)"', text or ''):
            urls.append(match.group(1))
        urls = list(dict.fromkeys(
            html.unescape(url).replace('http://', 'https://', 1)
            for url in urls if url.startswith(('http://', 'https://'))))
        if not urls:
            return None
        title = '小红书视频'
        for pattern in (r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)',
                        r'<title[^>]*>([^<]+)</title>'):
            match = re.search(pattern, text or '', re.I)
            if match and match.group(1).strip():
                title = html.unescape(match.group(1).strip())[:80]
                break
        cover = ''
        cover_match = re.search(
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', text or '', re.I)
        if cover_match:
            cover = html.unescape(cover_match.group(1))
        return {'success': True, 'platform': self.platform_id, 'content_type': 'video',
                'title': title, 'author': '', 'work_id': note_id,
                'source_url': source_url, 'final_url': final_url or source_url,
                'cover': cover, 'asset_count': 1, 'warnings': [],
                'referer': 'https://www.xiaohongshu.com/',
                'assets': [{'type': 'video', 'index': 1, 'url': urls[0],
                            'backup_urls': urls[1:], 'preview_url': cover,
                            'filename': 'video.mp4'}]}

    def parse_note(self, note, source_url, final_url=None, page_html=''):
        video = note.get('video') or {}
        if not video:
            images = [item for item in note.get('imageList') or []
                      if isinstance(item, dict)]
            if not images:
                raise ValueError('该笔记没有可下载的视频或图片，可能需要登录或作品已失效')
            return self._parse_image_note(note, images, source_url, final_url, page_html)
        media = video.get('media') or {}
        streams = media.get('stream') or {}
        candidates = []
        for codec, items in (streams or {}).items():
            for item in items or []:
                if item.get('masterUrl'):
                    candidates.append((int(item.get('height') or 0), codec == 'h264',
                                       int(item.get('avgBitrate') or 0), item))
        v2 = {}
        if isinstance(video.get('mediaV2'), dict):
            v2 = video['mediaV2']
        else:
            try:
                v2 = json.loads(video.get('mediaV2') or '{}')
            except (ValueError, TypeError):
                v2 = {}
        if not isinstance(v2, dict):
            v2 = {}
        # mediaV2 also mirrors the renditions, but the page keeps them at the
        # top level (``mediaV2.stream``) while ``video.media.stream`` is null on
        # newer notes.  Read both shapes, tolerating either key naming.
        v2_streams = v2.get('stream')
        nested_streams = (v2.get('video') or {}).get('stream')
        for source in (v2_streams, nested_streams):
            if not isinstance(source, dict):
                continue
            for codec, items in source.items():
                for item in items or []:
                    master = item.get('master_url') or item.get('masterUrl')
                    if not master:
                        continue
                    candidates.append((
                        int(item.get('height') or 0),
                        str(codec).lower() in ('h264', 'avc'),
                        int(item.get('avg_bitrate') or item.get('avgBitrate') or 0),
                        {'masterUrl': master,
                         'backupUrls': item.get('backup_urls') or item.get('backupUrls') or [],
                         'height': item.get('height'),
                         'avgBitrate': item.get('avg_bitrate') or item.get('avgBitrate')}))
        candidates.sort(key=lambda x: x[:3], reverse=True)
        urls = []
        # The page can advertise a higher-quality casting stream in mediaV2.
        opaque = (v2.get('video') or {}).get('opaque1') or {}
        for key in ('hd_screencast_stream', 'default_screencast_stream'):
            stream = opaque.get(key)
            if isinstance(stream, str) and stream.startswith(('http://', 'https://')):
                urls.append(stream)
        for _, _, _, item in candidates:
            urls.extend([item['masterUrl'], *(item.get('backupUrls') or [])])
        urls = list(dict.fromkeys(u.replace('http://', 'https://', 1) for u in urls if u.startswith(('http://', 'https://'))))
        if not urls:
            raise ValueError('该笔记没有提供可下载视频，可能需要登录或作品已失效')
        images = note.get('imageList') or [{}]
        cover = images[0].get('urlDefault') or images[0].get('urlPre')
        if not cover:
            first_frame = (video.get('image') or {}).get('firstFrame') or ''
            thumb = video.get('thumbnail') or ''
            cover = first_frame or thumb
        return {'success': True, 'platform': self.platform_id, 'content_type': 'video',
                'title': note.get('title') or note.get('desc', '')[:60] or '小红书视频',
                'author': (note.get('user') or {}).get('nickname', ''),
                'work_id': note.get('noteId', ''), 'source_url': source_url,
                'final_url': final_url or source_url, 'cover': cover,
                'asset_count': 1, 'warnings': [], 'quality': self._video_quality(candidates),
                'referer': 'https://www.xiaohongshu.com/',
                'assets': [{'type': 'video', 'index': 1, 'url': urls[0],
                            'backup_urls': urls[1:], 'preview_url': cover, 'filename': 'video.mp4'}]}

    @staticmethod
    def _video_quality(candidates):
        heights = sorted({int(item[0] or 0) for item in candidates if int(item[0] or 0) > 0},
                         reverse=True)
        return f"{heights[0]}p" if heights else ''

    def _parse_image_note(self, note, images, source_url, final_url, page_html):
        signed = self._collect_signed_image_urls(page_html)
        assets = []
        for position, image in enumerate(images, start=1):
            candidates = self._image_candidates(image, signed)
            preview = image.get('urlPre') or image.get('urlDefault') or ''
            assets.append({
                'type': 'image', 'index': position,
                'url': candidates[0] if candidates else '',
                'fallback_urls': candidates[1:],
                'preview_url': preview.replace('http://', 'https://', 1),
                'filename': f'{position:02d}.jpg',
                'width': image.get('width'), 'height': image.get('height'),
                'is_original': True,
            })
        cover = images[0].get('urlPre') or images[0].get('urlDefault') or ''
        title = note.get('title') or (note.get('desc') or '')[:60] or '小红书图文'
        widths = [int(item.get('width') or 0) for item in images]
        heights = [int(item.get('height') or 0) for item in images]
        best = max(zip(widths, heights), default=(0, 0))
        quality = (f"{len(assets)} 张图 · 最高 {best[0]}×{best[1]}"
                   if best[0] else f"{len(assets)} 张图")
        return {'success': True, 'platform': self.platform_id, 'content_type': 'note',
                'title': title,
                'author': (note.get('user') or {}).get('nickname', ''),
                'work_id': note.get('noteId', ''), 'source_url': source_url,
                'final_url': final_url or source_url, 'cover': cover.replace('http://', 'https://', 1),
                'asset_count': len(assets), 'warnings': [], 'quality': quality,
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
        found = re.findall(cls._signed_image_pattern, page_html or '')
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
        urls = [url for url in signed_urls if key and key in url]
        for source in (image.get('urlDefault'), image.get('urlPre')):
            if source:
                urls.append(source.replace('http://', 'https://', 1))
        scenes = image.get('infoList') or []
        for scene_name in ('WB_DFT', 'WB_PRV'):
            for item in scenes:
                if item.get('imageScene') == scene_name and item.get('url'):
                    urls.append(item['url'].replace('http://', 'https://', 1))
        return list(dict.fromkeys(url for url in urls if url.startswith(('http://', 'https://'))))

    def download(self, parsed, output_dir, options, task):
        if parsed.get('content_type') == 'note':
            return self._download_images(parsed, output_dir, task)
        return download_video(parsed, output_dir, self.folder_name, task)

    def _download_images(self, parsed, output_dir, task):
        assets = parsed.get('assets') or []
        if not assets:
            raise ValueError('解析结果中没有可下载素材')

        target_root = platform_output_dir(Path(output_dir), self.folder_name)
        title = safe_filename(parsed.get('title') or '小红书图文', '小红书图文', 65)
        work_id = safe_filename(str(parsed.get('work_id') or 'note'), 'note')
        album_dir = unique_path(target_root / f'{title}_{work_id}')
        album_dir.mkdir(parents=True, exist_ok=True)
        task.update(open_path=str(album_dir), total_items=len(assets))

        saved_files = []
        for position, asset in enumerate(assets, start=1):
            filename = asset.get('filename') or f'{position:02d}.jpg'
            task.update(current=filename, current_index=position,
                        percent=int((position - 1) / max(len(assets), 1) * 100))
            urls = list(dict.fromkeys(
                url for url in [asset.get('url'), *asset.get('fallback_urls', [])] if url))
            if not urls:
                task.add_warning(f'{filename} 没有可用的图片地址')
                continue
            image_path = None
            last_error = '未尝试下载'
            for url in urls:
                try:
                    data = self._fetch_image(url)
                    extension = self._image_extension(data, url)
                    image_path = unique_path(album_dir / f'{position:02d}{extension}')
                    image_path.write_bytes(data)
                    break
                except (requests.RequestException, ValueError) as exc:
                    last_error = type(exc).__name__ if isinstance(exc, requests.RequestException) else str(exc)
            if image_path:
                saved_files.append(str(image_path))
                task.add_file(image_path)
                task.update(percent=int(position / max(len(assets), 1) * 100))
            else:
                task.add_warning(f'{filename} 下载失败（已尝试全部候选地址）：{last_error}')

        if not saved_files:
            raise RuntimeError(
                '小红书图片全部下载失败：CDN 可能暂时限制了直连，'
                '请稍后重试，或选择「浏览器登录 / 验证」模式重新解析后下载'
            )

        import time
        metadata_path = album_dir / 'metadata.json'
        metadata_path.write_text(
            json.dumps({
                'platform': self.platform_id,
                'content_type': parsed.get('content_type'),
                'work_id': parsed.get('work_id'),
                'title': parsed.get('title'),
                'author': parsed.get('author'),
                'source_url': parsed.get('source_url'),
                'final_url': parsed.get('final_url'),
                'saved_files': saved_files,
                'created_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            }, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        task.add_file(metadata_path)
        task.update(percent=100)
        return album_dir

    def _fetch_image(self, url):
        response = self.session.get(
            url,
            headers={'Referer': 'https://www.xiaohongshu.com/'},
            timeout=(15, 60),
        )
        response.raise_for_status()
        data = response.content
        if not self._image_signature(data):
            raise ValueError('返回内容不是有效图片（可能是风控页）')
        if len(data) < 1024:
            raise ValueError('图片内容过短，疑似失效地址')
        return data

    @staticmethod
    def _image_signature(data):
        if not data or len(data) < 12:
            return None
        if data[:3] == b'\xff\xd8\xff':
            return 'jpg'
        if data[:8] == b'\x89PNG\r\n\x1a\n':
            return 'png'
        if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
            return 'webp'
        if data[:3] in (b'GIF',):
            return 'gif'
        return None

    @classmethod
    def _image_extension(cls, data, url):
        signature = cls._image_signature(data)
        if signature:
            return f'.{signature}'
        return guess_extension(url, '', '.jpg')
