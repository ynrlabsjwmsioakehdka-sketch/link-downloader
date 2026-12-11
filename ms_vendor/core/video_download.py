"""Atomic MP4 downloads with validation, progress and CDN fallback."""
from pathlib import Path
from uuid import uuid4

import requests

from ms_vendor.core.files import platform_output_dir, safe_filename


USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
              'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36')


def download_video(parsed, output_dir, folder_name, task):
    asset = parsed['assets'][0]
    root = platform_output_dir(Path(output_dir), folder_name)
    target = root / f"{safe_filename(parsed.get('title'), 'video', 65)}_{uuid4().hex[:8]}.mp4"
    partial = target.with_suffix('.mp4.part')
    urls = list(dict.fromkeys([asset['url'], *asset.get('backup_urls', [])]))
    errors = []
    with requests.Session() as session:
        # Some CDNs (Xiaohongshu) reject the share-link host and need the site
        # referer, so an adapter may pin one on the parsed result.
        session.headers.update({'User-Agent': USER_AGENT,
                                'Referer': parsed.get('referer') or parsed['source_url']})
        for url in urls:
            try:
                if not url.startswith(('https://', 'http://')):
                    raise ValueError('视频地址不是 HTTP 链接')
                downloaded = 0
                task.update(total_items=1, current_index=1, current=target.name,
                            downloaded_bytes=0, percent=0, open_path=str(root))
                with session.get(url, stream=True, timeout=(15, 90)) as response:
                    response.raise_for_status()
                    if 'text/' in response.headers.get('Content-Type', ''):
                        raise ValueError('服务器返回了网页，视频地址可能已过期，请重新解析')
                    total = int(response.headers.get('Content-Length') or 0)
                    with partial.open('wb') as stream:
                        for chunk in response.iter_content(256 * 1024):
                            if not chunk:
                                continue
                            stream.write(chunk)
                            downloaded += len(chunk)
                            task.update(downloaded_bytes=downloaded, total_bytes=total,
                                        percent=min(99, int(downloaded / total * 100)) if total else 0)
                    if not downloaded or (total and downloaded != total):
                        raise ValueError('视频下载不完整，请重试')
                with partial.open('r+b') as stream:
                    prefix = stream.read(131072)
                    if prefix[4:8] != b'ftyp' and asset.get('decode_key'):
                        from ms_vendor.core.isaac64 import decrypt_prefix
                        prefix = decrypt_prefix(prefix, int(asset['decode_key']))
                        stream.seek(0)
                        stream.write(prefix)
                    if prefix[4:8] != b'ftyp':
                        raise ValueError('文件不是有效 MP4，可能缺少视频号解密信息；请重新解析')
                partial.replace(target)
                task.add_file(target)
                return root
            except (requests.RequestException, OSError, ValueError) as exc:
                partial.unlink(missing_ok=True)
                # Do not expose signed CDN URLs in user-facing errors.
                errors.append(type(exc).__name__ if isinstance(exc, requests.RequestException) else str(exc))
    raise ValueError('视频下载失败：' + errors[-1])
