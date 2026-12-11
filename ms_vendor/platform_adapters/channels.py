"""WeChat Channels official share/preview API adapter."""
import html
import re
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from ms_vendor.core.video_download import USER_AGENT, download_video
from ms_vendor.platform_adapters.base import PlatformAdapter


FEED_API = 'https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info'


class ChannelsAdapter(PlatformAdapter):
    platform_id = 'channels'
    name = '微信视频号'
    short_name = folder_name = '视频号'
    accent = '#ed9c20'
    description = '登录腾讯元宝后解析官方视频号接口，登录一次长期有效；也可用微信播放采集作为备用方式。'
    placeholder = '粘贴视频号分享链接：https://weixin.qq.com/sph/...'
    options = [{'id': 'source_mode', 'type': 'select', 'label': '解析方式', 'default': 'yuanbao',
                'choices': [{'value': 'yuanbao', 'label': '腾讯元宝 · 登录解析（推荐）'},
                            {'value': 'http', 'label': '官方公开接口（仅元数据）'}]}]
    pattern = re.compile(r'https?://(?:weixin\.qq\.com/sph/[a-zA-Z0-9]+|channels\.weixin\.qq\.com/finder-preview/pages/(?:feed|sph)\?[^\s<>"\']+)', re.I)

    def can_handle(self, text):
        return bool(self.pattern.search(text or '') or re.fullmatch(r'capture://[a-f0-9]{20}', text or ''))

    def extract_url(self, text):
        match = self.pattern.search(html.unescape(text or '').replace('\\&', '&').replace('\\_', '_'))
        if not match:
            raise ValueError('没有识别到视频号分享链接')
        return match.group().rstrip('。，,;；!！)]}）')

    def parse(self, share_text, options=None):
        if re.fullmatch(r'capture://[a-f0-9]{20}', share_text):
            from ms_vendor.core.channels_capture import capture_service
            return self.parse_capture(capture_service.get(share_text.split('://')[1]))
        url = self.extract_url(share_text)
        mode = (options or {}).get('source_mode', 'yuanbao')
        if mode == 'yuanbao':
            from ms_vendor.core.video_browser import read_channels_profile
            return self.parse_profile(read_channels_profile(url), url)
        parsed_url = urlparse(url)
        query = parse_qs(parsed_url.query)
        body = {'baseReq': {'generalToken': query.get('token', [''])[0]}}
        if query.get('eid'):
            body['exportId'] = query['eid'][0]
        else:
            body['shortUri'] = query.get('id', [parsed_url.path.rstrip('/').split('/')[-1]])[0]
        referer = url if parsed_url.hostname == 'channels.weixin.qq.com' else (
            'https://channels.weixin.qq.com/finder-preview/pages/sph?' + urlencode({'id': body['shortUri']}))
        try:
            with requests.post(FEED_API, json=body, timeout=(15, 35),
                               headers={'User-Agent': USER_AGENT, 'Referer': referer,
                                        'Origin': 'https://channels.weixin.qq.com'}) as response:
                response.raise_for_status()
                payload = response.json()
            return self.parse_profile(payload, url)
        except (requests.RequestException, ValueError) as exc:
            if isinstance(exc, requests.RequestException):
                raise ValueError('视频号请求失败，请检查网络后重试') from exc
            raise

    def parse_profile(self, payload, source_url):
        if payload.get('errCode') not in (None, 0):
            raise ValueError('视频号接口拒绝访问：请使用默认的“微信扫码 · 官方网页解析”后重试')
        data = payload.get('data') or {}
        feed = data.get('feedInfo') or {}
        codec = feed.get('h264VideoInfo') or feed.get('h265VideoInfo') or {}
        url = codec.get('videoUrl') or feed.get('videoUrl') or feed.get('originVideoUrl')
        if not url:
            # Anonymous feed requests are metadata-only by WeChat's policy: the
            # server still answers errCode 0 with cover/description but omits
            # the video info, signalling the restriction via data.errMsg.
            notice = data.get('errMsg') if isinstance(data.get('errMsg'), dict) else {}
            server_title = str((notice or {}).get('title') or '').strip()
            detail = '，接口提示“' + server_title + '”' if server_title else ''
            raise ValueError('官方接口只返回了封面' + detail +
                             '：匿名请求无法取得视频文件。请使用默认的“腾讯元宝登录解析”'
                             '（在打开的窗口登录一次），或使用“微信播放采集”。')
        if not url.startswith(('https://', 'http://')):
            raise ValueError('视频号返回了无效的视频地址')
        return {'success': True, 'platform': self.platform_id, 'content_type': 'video',
                'title': feed.get('description') or '视频号视频',
                'author': (data.get('authorInfo') or {}).get('nickname', ''),
                'work_id': (data.get('sceneInfo') or {}).get('dynamicExportId', ''),
                'cover': feed.get('coverUrl'), 'source_url': source_url,
                'asset_count': 1, 'warnings': [],
                'assets': [{'type': 'video', 'index': 1, 'url': url,
                            'decode_key': codec.get('decodeKey') or feed.get('decodeKey'),
                            'preview_url': feed.get('coverUrl'), 'filename': 'video.mp4'}]}

    def download(self, parsed, output_dir, options, task):
        return download_video(parsed, output_dir, self.folder_name, task)

    def parse_capture(self, item):
        return {'success': True, 'platform': self.platform_id, 'content_type': 'video',
                'title': item['title'], 'author': '微信播放采集', 'work_id': item['id'],
                'cover': item['cover'], 'source_url': 'https://channels.weixin.qq.com/',
                'asset_count': 1, 'warnings': [],
                'assets': [{'type': 'video', 'index': 1, 'url': item['url'],
                            'decode_key': item['decode_key'], 'preview_url': item['cover'],
                            'filename': 'video.mp4'}]}
