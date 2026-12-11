"""万象素材台接入自检：不需要界面、不需要联网。

    python tools/selfcheck_material.py

覆盖：六平台识别 → parsed 规范化 → ParsedVideo 构造 → 下载分支可选字段。
任何一步抛错都会打印失败位置并以退出码 1 结束，方便打包前跑一遍。
"""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

SIX = [
    ('douyin', '7.43 复制打开抖音，看看【小明的作品】好看的天空 https://v.douyin.com/iR2abcd/'),
    ('bilibili', '【这个视频值得一看】 https://www.bilibili.com/video/BV1xx411c7mD'),
    ('doubao', 'https://www.doubao.com/thread/abc123?share=1 豆包生成'),
    ('wechat', 'https://mp.weixin.qq.com/s/AbCdEfGhIjKlMn'),
    ('xiaohongshu', '89 小红书，我的笔记 https://www.xiaohongshu.com/explore/64f0ab12cd34ef567890abcd'),
    ('channels', 'https://weixin.qq.com/sph/AbCdEfGh'),
]


def check(name, fn):
    try:
        value = fn()
    except Exception:
        print(f'[FAIL] {name}')
        traceback.print_exc()
        return False
    print(f'[ ok ] {name}' + (f' -> {value}' if value is not None else ''))
    return True


def main() -> int:
    ok = True

    def imports():
        from app.material_studio import (FORCED_PLATFORMS, PREFERRED_PLATFORMS,
                                        PLATFORM_NAMES, parse_material)  # noqa: F401
        from app.material_studio.bridge import _registry, build_video, detect_platform
        from app.material_studio.download import run_material_download  # noqa: F401
        from app.material_studio.router import try_handle  # noqa: F401
        return f'{len(_registry().public_platforms())} 个适配器'

    ok &= check('模块导入 + 适配器注册表', imports)

    from app.material_studio.bridge import PLATFORM_NAMES, _registry, build_video, detect_platform

    for platform, text in SIX:
        def probe(text=text, platform=platform):
            hit = detect_platform(text)
            if hit is None:
                raise AssertionError('未识别')
            if hit[0] != platform:
                raise AssertionError(f'识别成 {hit[0]}')
            return PLATFORM_NAMES[platform]
        ok &= check(f'识别 {platform}', probe)

    def fake_bundle():
        parsed = {
            'success': True,
            'platform': 'douyin',
            'content_type': 'video',
            'title': '自检样本',
            'author': '自检',
            'aweme_id': '1234567890',
            'source_url': 'https://www.douyin.com/video/1234567890',
            'cover': 'https://p3.douyinpic.com/cover.jpg',
            '_request_headers': {'Referer': 'https://www.douyin.com/', 'User-Agent': 'UA'},
            'assets': [
                {'type': 'video', 'index': 1, 'url': 'https://v3.douyinvod.com/a.mp4', 'filename': 'a.mp4'},
                {'type': 'image', 'index': 2, 'url': 'https://p3.douyinpic.com/1.jpg', 'filename': '1.jpg'},
                {'type': 'image', 'index': 3, 'url': 'https://p3.douyinpic.com/2.jpg', 'filename': '2.jpg'},
            ],
        }
        video = build_video(parsed, 'douyin', parsed['source_url'], settings=None,
                            adapter=_registry().get('douyin'))
        opt = video.options[0]
        job = video.material_job
        assert opt.kind == 'gallery', opt.kind
        assert len(video.info['vd_gallery']) == 2, video.info['vd_gallery']
        assert video.info['material_platform'] == 'douyin'
        assert video.info['material_parsed']['aweme_id'] == '1234567890'
        assert job['asset_total'] == 3, job
        assert video.platform == '抖音', video.platform
        return f'{opt.label} / {job["kinds"]}'

    ok &= check('ParsedVideo 构造（图文相册）', fake_bundle)

    def single_video():
        parsed = {
            'success': True, 'platform': 'channels', 'content_type': 'video',
            'title': '视频号样本', 'author': '自检', 'work_id': 'wxv_123',
            'source_url': 'https://channels.weixin.qq.com/web/pages/feed?eid=x',
            'assets': [{'type': 'video', 'index': 1,
                        'url': 'https://finder.video.qq.com/251/20302/stodownload?encfilekey=x',
                        'filename': 'v.mp4', 'decode_key': 123456789}],
        }
        video = build_video(parsed, 'channels', parsed['source_url'], adapter=None)
        opt = video.options[0]
        assert opt.kind == 'video' and opt.format == 'material', (opt.kind, opt.format)
        assert video.info['formats'][0]['http_headers'], '缺少 http_headers'
        return opt.label

    ok &= check('ParsedVideo 构造（视频号 encrypted）', single_video)

    def json_safe():
        from app.material_studio.bridge import _json_safe
        data = _json_safe({'a': {'b': Path('C:/tmp')}, '_cookies': 'x', 'c': (1, 2)})
        assert data == {'a': {'b': 'C:\\tmp'}, 'c': [1, 2]}, data
        return 'ok'

    ok &= check('history 可序列化', json_safe)

    print('RESULT:', 'PASS' if ok else 'FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
