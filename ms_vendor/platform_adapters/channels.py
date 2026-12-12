"""WeChat Channels official share and preview response adapter."""

import html
import re
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from ms_vendor.core.http import TIMEOUT, USER_AGENT, configure_proxy, metadata_session
from ms_vendor.core.media import download_assets
from ms_vendor.platform_adapters.base import ParseRejected, PlatformAdapter


FEED_API = 'https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info'
ORIGIN = 'https://channels.weixin.qq.com'


def _playable_url(url, cover):
    if not isinstance(url, str) or not url.startswith(('https://', 'http://')) or url == cover:
        return False
    try:
        parsed = urlparse(url)
        return bool(parsed.hostname and not parsed.username and not parsed.password and
                    not re.search(r'\.(?:jpg|jpeg|png|webp|gif|avif|bmp)$', parsed.path, re.I))
    except ValueError:
        return False


class ChannelsAdapter(PlatformAdapter):
    platform_id = 'channels'
    name = '微信视频号'
    short_name = folder_name = '视频号'
    description = '解析微信官网提供的视频号分享与预览。'
    placeholder = '粘贴视频号分享链接，例如 https://weixin.qq.com/sph/...'
    pattern = re.compile(
        r'https?://(?:weixin\.qq\.com/sph/[a-zA-Z0-9_-]+'
        r'|channels\.weixin\.qq\.com/(?:finder-preview|web)/pages/(?:feed|sph)\?[^\s<>"\']+)', re.I)

    def can_handle(self, text):
        return bool(self.pattern.search(text or ''))

    def extract_url(self, text):
        match = self.pattern.search(html.unescape(text or '').replace('\\&', '&').replace('\\_', '_'))
        if not match:
            raise ValueError('没有识别到视频号分享链接')
        return match.group().rstrip('。，,;；!！)]}）')

    def parse(self, share_text, options=None):
        url = self.extract_url(share_text)
        parsed_url = urlparse(url)
        query = parse_qs(parsed_url.query)
        body = {'baseReq': {}}
        if query.get('eid'):
            body['exportId'] = query['eid'][0]
        elif query.get('id'):
            body['shortUri'] = query['id'][0]
        elif parsed_url.hostname == 'weixin.qq.com':
            body['shortUri'] = parsed_url.path.rstrip('/').split('/')[-1]
        else:
            raise ValueError('分享地址缺少视频号作品编号')
        referer = url if parsed_url.hostname == 'channels.weixin.qq.com' else (
            ORIGIN + '/finder-preview/pages/sph?' + urlencode({'id': body['shortUri']}))
        try:
            with metadata_session() as session:
                configure_proxy(session, options)
                with session.post(FEED_API, json=body, timeout=TIMEOUT,
                                  headers={'Referer': referer, 'Origin': ORIGIN}) as response:
                    if response.status_code in (401, 403):
                        raise ParseRejected('视频号拒绝公开访问，请在微信内确认观看权限')
                    if response.status_code == 429:
                        raise ParseRejected('视频号请求过于频繁，请稍后重试')
                    response.raise_for_status()
                    try:
                        payload = response.json()
                    except ValueError as exc:
                        raise ParseRejected('视频号未返回作品数据，请在微信内确认分享链接是否有效') from exc
        except requests.RequestException as exc:
            raise ValueError('视频号请求失败，请检查网络后重试') from exc
        return self.parse_profile(payload, url)

    def parse_profile(self, payload, source_url):
        if not isinstance(payload, dict) or payload.get('errCode') not in (None, 0, '0'):
            raise ParseRejected('视频号未开放预览，请在微信内确认作品状态与观看权限')
        data = payload.get('data')
        feed = data.get('feedInfo') if isinstance(data, dict) else None
        if not isinstance(feed, dict):
            raise ParseRejected('视频号未返回作品数据，请在微信内确认分享链接是否有效')
        cover = feed.get('coverUrl')
        # A successful preview can be just the cover and description. Only
        # explicit playback fields qualify. Keep AVC ahead of HEVC.
        stream = next(((codec, url) for codec in (feed.get('h264VideoInfo'), feed.get('h265VideoInfo'), feed)
                       if isinstance(codec, dict) for url in (codec.get('videoUrl'), codec.get('originVideoUrl'))
                       if _playable_url(url, cover)), None)
        if not stream:
            reason = '仅返回封面' if cover else '未提供播放地址'
            raise ParseRejected(f'视频号公开预览{reason}，无法下载视频。请在微信内确认播放权限')
        codec, url = stream
        author, scene = data.get('authorInfo'), data.get('sceneInfo')
        return {'success': True, 'platform': self.platform_id, 'content_type': 'video',
                'title': feed.get('description') or '视频号视频',
                'author': author.get('nickname', '') if isinstance(author, dict) else '',
                'work_id': scene.get('dynamicExportId', '') if isinstance(scene, dict) else '',
                'cover': feed.get('coverUrl'), 'source_url': source_url,
                'asset_count': 1, 'warnings': [],
                '_request_headers': {'Referer': ORIGIN + '/', 'Origin': ORIGIN, 'User-Agent': USER_AGENT},
                'assets': [{'type': 'video', 'index': 1, 'url': url,
                            'decode_key': codec.get('decodeKey') or feed.get('decodeKey'),
                            'preview_url': feed.get('coverUrl'), 'filename': 'video.mp4'}]}

    def download(self, parsed, output_dir, options, task):
        return download_assets(parsed, output_dir, options, task)
