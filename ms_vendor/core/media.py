"""Save only the host's selected assets using its native transfer and queue.

The download worker alone touches task/UI state. The optional pixel worker only
reads validated local fallback files. It never overwrites downloaded bytes.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from ms_vendor.core.files import safe_filename, unique_path
from ms_vendor.core.http import USER_AGENT
from ms_vendor.core.tasks import TaskContext

# No thread, PIL, numpy or cv2 is started by import or ordinary downloads.
# Exactly one worker, shared across jobs, limits simultaneous image buffers.
_repair_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='image-repair')


def _repair(path, stage):
    from ms_vendor.watermark import repair_fallback
    return repair_fallback(path, stage)


def _headers(parsed, asset):
    headers = {'User-Agent': USER_AGENT, 'Referer': parsed.get('referer') or parsed.get('source_url')}
    for source in (parsed.get('_request_headers'), asset.get('http_headers')):
        for key, value in (source or {}).items():
            if key.lower() in ('referer', 'origin', 'user-agent', 'accept', 'accept-language'):
                headers[key] = value
    return {key: str(value) for key, value in headers.items()
            if value and not any(c in str(value) for c in '\r\n')}


def _suffix(path: Path, asset: dict, platform: str):
    with path.open('rb') as stream:
        data = stream.read(64)
    if len(data) < 12:
        raise ValueError('内容过短')
    kind = asset['type']
    if kind == 'image':
        if data.startswith(b'\xff\xd8\xff'):
            return '.jpg'
        if data.startswith(b'\x89PNG\r\n\x1a\n'):
            return '.png'
        if data.startswith((b'GIF87a', b'GIF89a')):
            return '.gif'
        if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
            return '.webp'
        if data[4:8] == b'ftyp':
            if data[8:12] in (b'avif', b'avis'):
                return '.avif'
            if data[8:12] in (b'heic', b'heix', b'mif1'):
                return '.heic'
    elif kind == 'audio':
        if data.startswith(b'ID3') or (data[0] == 255 and data[1] & 0xe0 == 0xe0):
            return '.mp3'
        if data[4:8] == b'ftyp':
            return '.m4a'
        if data.startswith(b'OggS'):
            return '.ogg'
    elif kind in ('live', 'video'):
        if data[4:8] != b'ftyp' and platform == 'channels' and asset.get('decode_key'):
            # Process only media supplied by the official playback response.
            from ms_vendor.core.isaac64 import decrypt_prefix
            with path.open('r+b') as stream:
                data = decrypt_prefix(stream.read(131072), int(asset['decode_key']))
                if data[4:8] == b'ftyp':
                    stream.seek(0)
                    stream.write(data)
        if data[4:8] == b'ftyp':
            return '.mp4'
    raise ValueError('返回的内容与素材类型不符')


def _candidates(asset):
    """Try all official originals before any explicitly marked fallback URL."""
    urls = [asset['url'], *(asset.get('backup_urls') or []), *(asset.get('fallback_urls') or []),
            asset.get('fallback_url'), *(asset.get('watermark_urls') or [])]
    for url in dict.fromkeys(urls):
        if url and urlsplit(url).scheme in ('http', 'https') and urlsplit(url).hostname:
            yield url


def _download_one(parsed, asset, destination, task):
    errors = []
    headers = _headers(parsed, asset)
    for url in _candidates(asset):
        task.check_cancelled()
        # The host's resumable file key includes this basename. Keep it
        # stable across restarts while isolating concurrent tasks.
        workspace = getattr(task, 'workspace', None)
        work = (Path(workspace) / f"asset-{asset.get('index', 1)}{destination.suffix}"
                if workspace else destination.with_name(f'.{uuid4().hex}{destination.suffix}'))
        try:
            task.transfer(url, work, headers)
            task.check_cancelled()
            ext = _suffix(work, asset, parsed['platform'])
            final = unique_path(destination.with_suffix(ext))
            work.replace(final)
            return final, url
        except Exception as exc:
            task.check_cancelled()
            # Never log a signed media URL or headers.
            code = getattr(getattr(exc, 'response', None), 'status_code', None)
            errors.append(f'HTTP {code}' if code else type(exc).__name__)
        finally:
            work.unlink(missing_ok=True)
    raise ValueError(f"全部 {len(errors)} 个地址下载失败（{', '.join(dict.fromkeys(errors)) or '地址无效'}）")


def _new_album(root, name):
    while True:
        directory = unique_path(root / name)
        try:
            directory.mkdir()
            return directory
        except FileExistsError:
            continue


def _needs_repair(platform, asset, url, path, enabled):
    if not enabled or platform != 'douyin' or asset['type'] != 'image':
        return False
    if path.suffix not in ('.png', '.jpg', '.webp'):
        return False
    # A missing "is_original" is not evidence of a watermark. A URL appearing
    # in both lists is an original, even if also offered as a download URL.
    originals = asset.get('original_urls') or []
    marked = asset.get('watermark_urls') or [asset.get('watermark_url')]
    return url not in originals and url in marked


def download_assets(parsed: dict, output_dir: Path, options: dict, task: TaskContext) -> Path:
    assets = [a for a in parsed.get('assets') or []
              if a.get('type') != 'live' or options.get('include_live', True)]
    if not assets:
        raise ValueError('没有选择可下载的素材')
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    title = safe_filename(parsed.get('title') or '素材', limit=64)
    work_id = safe_filename(str(parsed.get('work_id') or ''), fallback='', limit=28)
    name = f'{title}_{work_id}' if work_id else title
    album = len(assets) > 1 or assets[0]['type'] == 'image'
    folder = _new_album(root, name) if album else root
    task.update(open_path=str(folder), total_items=len(assets))
    saved, failed, pending = [], [], []
    try:
        for index, asset in enumerate(assets, start=1):
            filename = safe_filename(asset.get('filename') or f'{index:02d}.bin')
            if not album:
                # A per-task suffix prevents simultaneous identical jobs from
                # replacing each other's finished single-file download.
                filename = f'{name}_{uuid4().hex[:8]}.mp4'
            task.update(current=filename, current_index=index,
                        percent=int((index - 1) / len(assets) * 100))
            try:
                path, url = _download_one(parsed, asset, folder / filename, task)
            except ValueError as exc:
                task.check_cancelled()
                failed.append(filename)
                task.add_warning(f'{filename}：{exc}')
                continue
            task.add_file(path)
            saved.append(path.name)
            if _needs_repair(parsed['platform'], asset, url, path, options.get('remove_watermark', True)):
                stage = Path(getattr(task, 'workspace', folder)) / f'.repair-{uuid4().hex}.part'
                pending.append((path, stage, _repair_pool.submit(_repair, path, stage)))
            elif url != asset['url']:
                task.add_warning(f'{filename} 已使用备用地址')
        if not saved:
            raise RuntimeError('全部素材下载失败，请检查网络或重新解析')
        if not album:
            return folder / saved[0]
        if pending:
            task.update(current='正在检查备用图水印')
        for path, stage, future in pending:
            while not future.done():
                task.check_cancelled()
                wait([future], timeout=0.2)
            task.check_cancelled()
            try:
                result = future.result()
            except Exception as exc:
                task.add_warning(f'{path.name} 无法修复（{type(exc).__name__}），已保留备用图')
            else:
                if result:
                    repaired = unique_path(path.with_name(path.stem + '_clean.png'))
                    stage.replace(repaired)
                    task.add_file(repaired)
                    saved.append(repaired.name)
        task.check_cancelled()
        metadata = {key: parsed.get(key) for key in ('platform', 'title', 'author', 'work_id', 'content_type')}
        metadata.update(saved_files=saved, failed_files=failed, asset_count=len(assets))
        manifest = folder / 'metadata.json'
        manifest.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf-8')
        task.add_file(manifest)
        if failed:
            raise RuntimeError(f'{len(failed)}/{len(assets)} 项未下载，已保存其余文件与失败清单')
        return folder
    finally:
        for _, stage, future in pending:
            future.cancel()
            # A running pixel job may finish after a cancellation. It can
            # only write a private temporary file, never publish a repair.
            future.add_done_callback(lambda _done, p=stage: p.unlink(missing_ok=True))
        if album and not saved:
            try:
                folder.rmdir()
            except OSError:
                pass
