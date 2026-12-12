"""Public video metadata and DASH tracks. The host owns accounts and remuxing."""

from __future__ import annotations

from fractions import Fraction
import re
from urllib.parse import parse_qs, urlsplit

from ms_vendor.core.http import TIMEOUT, USER_AGENT, configure_proxy, metadata_session
from ms_vendor.platform_adapters.base import PlatformAdapter


def _items(value):
    if isinstance(value, dict):
        return [value]
    return value if isinstance(value, list) else []


def _integer(value):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


class BilibiliAdapter(PlatformAdapter):
    platform_id = 'bilibili'
    name = '哔哩哔哩'
    short_name = 'B站'
    _pattern = re.compile(
        r'https?://(?:(?:(?:www|m)\.)?bilibili\.com/video/(?:BV[a-zA-Z0-9]+|av\d+)'
        r'|(?:b23\.tv|bili2233\.cn)/[a-zA-Z0-9]+)[^\s"<>，。；！？]*', re.I)

    def __init__(self):
        self.session = metadata_session()
        self.session.headers.update({
            'Origin': 'https://www.bilibili.com', 'Referer': 'https://www.bilibili.com/',
            'Accept': 'application/json, text/plain, */*',
        })

    def can_handle(self, text):
        return bool(self._pattern.search(text or ''))

    def _data(self, endpoint, **params):
        response = self.session.get('https://api.bilibili.com/x/' + endpoint,
                                    params=params, timeout=TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        if payload.get('code') != 0 or not payload.get('data'):
            raise ValueError(f"B站未返回播放数据（{payload.get('code')}）")
        return payload['data']

    @staticmethod
    def _formats(play, headers):
        """Give the native chooser every video tier, codec and available audio track."""
        dash = play.get('dash') or {}
        names = {_integer(s['quality']): s.get('new_description') or s.get('display_desc')
                 for s in _items(play.get('support_formats')) if isinstance(s, dict) and s.get('quality')}
        formats = []
        ids = set()

        def track(item, audio, default_codec=''):
            if not isinstance(item, dict):
                return
            url = item.get('baseUrl') or item.get('base_url') or item.get('url') or ''
            backups = item.get('backupUrl') or item.get('backup_url') or []
            candidates = [url, *(backups if isinstance(backups, list) else [backups])]
            urls = list(dict.fromkeys(u for u in candidates if isinstance(u, str) and u.startswith(('http://', 'https://'))))
            if not urls:
                return
            url = urls[0]
            q = _integer(item.get('id'))
            codec = str(item.get('codecs') or default_codec or ('mp4a' if audio else 'avc1')).lower()
            # Keep stable native IDs whenever present, including alternate codecs.
            match = re.search(r'-(\d+)\.m4s', urlsplit(url).path)
            fid = match[1] if match else f'{q}-{codec.split(".")[0]}'
            if fid in ids:
                fid = f'{fid}-{len(formats)}'
            ids.add(fid)
            fmt = {
                'format_id': fid, 'url': url, 'protocol': urlsplit(url).scheme,
                'url_candidates': urls[1:],
                'http_headers': headers, 'ext': 'm4a' if audio else 'mp4',
                'vcodec': 'none' if audio else codec, 'acodec': codec if audio else 'none',
                'tbr': _integer(item.get('bandwidth')) / 1000,
                'filesize': _integer(item.get('size')) or None,
            }
            if not audio:
                height = _integer(item.get('height'))
                fps = item.get('frameRate') or item.get('frame_rate') or '0'
                try:
                    fps = float(Fraction(str(fps)))
                except (ValueError, ZeroDivisionError, OverflowError):
                    fps = 0
                fmt.update(quality=q, format=names.get(q) or f'{height}P',
                           width=_integer(item.get('width')), height=height, fps=fps,
                           dynamic_range={126: 'DV', 125: 'HDR10'}.get(q, 'SDR'))
            formats.append(fmt)

        for item in _items(dash.get('audio')):
            track(item, True)
        for name, codec in (('dolby', 'ec-3'), ('flac', 'flac')):
            group = dash.get(name)
            if isinstance(group, dict):
                for item in _items(group.get('audio')):
                    track(item, True, codec)
        if not formats:
            raise ValueError('B站未返回 DASH 音频轨道')
        for item in _items(dash.get('video')):
            track(item, False)
        if not any(f['vcodec'] != 'none' for f in formats):
            # Let the native extractor handle legacy durl (possibly multi-part)
            # rather than reporting the first fragment as a complete video.
            raise ValueError('B站未返回 DASH 视频轨道')
        return formats

    def parse(self, share_text, options=None):
        from app.collection import bilibili_from_view

        configure_proxy(self.session, options)
        match = self._pattern.search(share_text or '')
        if not match:
            raise ValueError('未识别到 B站链接')
        url = match[0].rstrip('.,;!?)]}）')
        if urlsplit(url).hostname in ('b23.tv', 'bili2233.cn'):
            with self.session.get(url, timeout=TIMEOUT, stream=True) as response:
                url = response.url
        parts = urlsplit(url)
        video = re.match(r'/video/(BV[0-9A-Za-z]{10}|av\d+)(?:/|$)', parts.path, re.I)
        if parts.hostname not in ('www.bilibili.com', 'm.bilibili.com', 'bilibili.com') or not video:
            raise ValueError('该链接并非单个 B站视频')
        token = video[1]
        page_no = max(1, int(parse_qs(parts.query).get('p', ['1'])[0]))
        params = {'bvid': token} if token.upper().startswith('BV') else {'aid': token[2:]}
        data = self._data('web-interface/view', **params)
        bvid = data['bvid']
        pages = data.get('pages') or [{'page': 1, 'cid': data.get('cid')}]
        page = next((p for p in pages if int(p['page']) == page_no), None)
        if not page or not page.get('cid'):
            raise ValueError(f'未找到 B站第 {page_no} 分P')
        cid = str(int(page['cid']))
        source = f'https://www.bilibili.com/video/{bvid}/'
        title = data.get('title') or bvid
        ident = bvid
        if len(pages) > 1:
            source += f'?p={page_no}'
            title += f" P{page_no} {page.get('part') or ''}".rstrip()
            ident += f'_p{page_no}'
        self.session.headers['Referer'] = source
        play = self._data('player/playurl', bvid=bvid, cid=cid, qn=80, fnval=4048, fnver=0, fourk=1)
        headers = {'User-Agent': USER_AGENT, 'Referer': source, 'Origin': 'https://www.bilibili.com'}
        formats = self._formats(play, headers)
        author = data.get('owner') or {}
        info = {
            'id': ident, 'bvid': bvid, 'cid': cid, 'title': title,
            'uploader': author.get('name'), 'uploader_id': str(author.get('mid') or ''),
            'description': data.get('desc'), 'timestamp': data.get('pubdate'),
            'thumbnail': data.get('pic'), 'webpage_url': source, 'original_url': url,
            'extractor': 'BiliBili', 'extractor_key': 'BiliBili', 'formats': formats,
            'duration': page.get('duration') or play.get('timelength', 0) / 1000,
            'http_headers': headers,
            'subtitles': {'danmaku': [{'ext': 'xml', 'url': f'https://comment.bilibili.com/{cid}.xml'}]},
        }
        return {'platform': self.platform_id, 'success': True, 'source_url': source,
                'work_id': ident, 'title': title, 'assets': [], '_native_info': info,
                '_collection': bilibili_from_view(data, bvid, source)}

    def download(self, parsed, output_dir, options, task):
        raise RuntimeError('B站音视频轨道应交给原生下载队列合并')
