"""复合任务沿用原生队列、网络配置、分段引擎。Kotlin 桥只需提供回调。"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from .. import core, fastdl
from .bridge import _kind_of, _registry, parse_material


def _workdir(task):
    key = getattr(task, 'material_id', '')
    if not re.fullmatch('[0-9a-f]{32}', key):
        task.material_id = key = uuid.uuid4().hex
    return Path(task.out_dir) / '.wanxiang' / key


def discard(task):
    if getattr(task, 'material_id', ''):
        path = _workdir(task)
        if not path.is_symlink() and not path.is_junction():
            shutil.rmtree(path, ignore_errors=True)
        try:
            path.parent.rmdir()
        except OSError:
            pass


class Transfer:
    """每项作业独立的下载上下文。Adapter 子线程不接触 Qt。"""
    def __init__(self, settings, workspace, cancelled, report, log):
        self.settings, self.workspace = settings, Path(workspace)
        self.cancelled, self.report, self.log = cancelled, report, log
        self.files = []
        self.warnings = []
        self._lock = threading.RLock()
        self._transfers = {}
        self._done = 0
        self._stage = '正在下载'
        self._last = 0.0
        self._percent = 0.0
        self._ydl = None
        # 一个复合任务同一时刻只占用一组分段连接。同地址不会争用续传记录。
        self._slots = threading.BoundedSemaphore(1)
        self._items = 1
        self._index = 0
        self._refresh = None

    def __enter__(self):
        self.workspace.mkdir(parents=True, exist_ok=True)
        return self

    def __exit__(self, *_):
        if self._ydl is not None:
            self._ydl.close()

    def check_cancelled(self):
        if self.cancelled():
            raise fastdl.Cancelled('已停止')

    def _emit(self):
        now = time.monotonic()
        if now - self._last < 0.15:
            return
        self._last = now
        done = self._done + sum(v[0] for v in self._transfers.values())
        total = self._done + sum(v[1] for v in self._transfers.values())
        self.report(done, total, sum(v[2] for v in self._transfers.values()), self._stage, self._percent)

    def update(self, **fields):
        self.check_cancelled()
        with self._lock:
            self._items = max(1, int(fields.get('total_items') or self._items))
            self._index = int(fields.get('current_index') or self._index)
            self._stage = fields.get('current') or self._stage
            self._percent = max(self._percent, min(0.99, float(fields.get('percent') or 0) / 100))
            self._emit()

    def add_warning(self, message):
        with self._lock:
            self.warnings.append(str(message))
            self.log('warning', str(message))

    def add_file(self, path):
        with self._lock:
            self.files.append(Path(path))

    def transfer(self, url, path, headers):
        while not self._slots.acquire(timeout=0.2):
            self.check_cancelled()
        try:
            self.check_cancelled()
            with self._lock:
                if self._ydl is None:
                    opts = core.base_options(self.settings, core._Logger(self.log))
                    self._ydl = core.new_ydl(opts)
                opener = core.ydl_opener(self._ydl)
            try:
                return self._transfer(url, Path(path), headers, opener)
            except Exception as exc:
                self.check_cancelled()
                if fastdl._http_code(exc) not in (401, 403, 410) or not self._refresh:
                    raise
                replacement = self._refresh(url)
                if not replacement:
                    raise
                new_url, new_headers = replacement
                self.check_cancelled()
                return self._transfer(new_url, Path(path), new_headers, opener)
        finally:
            self._slots.release()

    def _transfer(self, url, path, headers, opener):
        if not url.startswith(('http://', 'https://')):
            raise ValueError('资源不是 HTTP 链接')
        path.parent.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(url.encode()).hexdigest()
        part = self.workspace / (key + '.part')
        state = str(part) + '.vdstate'
        headers = {k: str(v) for k, v in headers.items() if k.lower() in (
            'referer', 'origin', 'accept', 'accept-language', 'user-agent')}
        force_single = False

        def open_media(u, h):
            if force_single:
                h = {k: v for k, v in h.items() if k.lower() != 'range'}
            resp = opener(u, h)
            ctype = resp.headers.get('Content-Type', '').lower()
            if ctype.startswith(('text/html', 'application/json', 'application/xhtml')):
                resp.close()
                raise ValueError('资源返回了网页或错误信息，请重新解析')
            return resp

        def progress(done, total, speed):
            with self._lock:
                if total and self._index:
                    self._percent = max(self._percent, min(.99, (self._index - 1 + done / total) / self._items))
                self._transfers[key] = done, total, speed
                self._emit()

        try:
            for attempt in range(3):
                self.check_cancelled()
                try:
                    fastdl.download([url], headers, str(part), open_media, connections=self.settings.connections,
                                    state_path=state, is_cancelled=self.cancelled, on_progress=progress)
                    break
                except (fastdl.Cancelled, ValueError, PermissionError):
                    raise
                except Exception as exc:
                    code = fastdl._http_code(exc)
                    if attempt == 2 or (code and 400 <= code < 500 and code not in (408, 429)):
                        raise
                    if isinstance(exc, fastdl.RangeUnsupported):
                        force_single = True
                    self.log('warning', f'素材传输中断，准备第 {attempt + 1} 次重试')
                    for _ in range(5 * 2**attempt):
                        self.check_cancelled()
                        time.sleep(0.1)
            self.check_cancelled()
            size = part.stat().st_size
            if not size:
                raise ValueError('资源为空')
            os.replace(part, path)
            with self._lock:
                self._transfers.pop(key, None)
                self._done += size
            return path
        finally:
            with self._lock:
                self._transfers.pop(key, None)


def _refresh_links(info, settings):
    """每个任务只重读一次来源。仅替换同作品、同角色和同路径的过期签名。"""
    from urllib.parse import urlsplit
    from .bridge import _headers_for
    cache = None

    def refresh(url):
        nonlocal cache
        if cache is None:
            cache = {}
            page = info.get('original_url') or info.get('webpage_url')
            fresh, _ = parse_material(page, settings=settings)
            if fresh.info.get('id') != info.get('id'):
                return None
            new = fresh.info.get('material_parsed') or {}
            for asset in new.get('assets', ()):
                u = asset['url']
                key = (_kind_of(asset), urlsplit(u).path)
                if key in cache:
                    cache[key] = None  # 相同路径可能由查询参数区分，不能凭顺序替换
                else:
                    cache[key] = (u, _headers_for(new, asset))
        for asset in info['material_parsed']['assets']:
            if asset['url'] == url:
                value = cache.get((_kind_of(asset), urlsplit(url).path))
                if value and value[0] != url:
                    return value
        return None
    return refresh


def download_bundle(info, option, root, ctx):
    platform = info['material_platform']
    parsed = info['material_parsed']
    if option.format in ('material-image', 'material-audio'):
        kind = option.format.split('-')[1]
        parsed = dict(parsed, assets=[a for a in parsed['assets'] if _kind_of(a) == kind])
        if not parsed['assets']:
            raise ValueError('所选素材已变更，请重新解析')
    adapter = _registry().get(platform)
    ctx._refresh = _refresh_links(info, ctx.settings)
    ctx.check_cancelled()
    options = {'remove_watermark': ctx.settings.repair_watermark}
    out = adapter.download(parsed, root, options, ctx)
    ctx.check_cancelled()
    if not out or not Path(out).exists():
        raise ValueError('没有生成可保存的文件')
    return Path(out)


def run_material_download(manager, task):
    from ms_vendor.core.files import safe_filename

    def report(done, total, speed, stage, percent):
        task.downloaded, task.total, task.speed, task.stage = done, total, speed, str(stage)
        task.progress = percent
        manager.on_update(task)

    task.stage = '准备素材'
    try:
        settings = manager.get_settings()
        video = task.video
        info = video.info
        root = Path(task.out_dir)
        if settings.subfolder in ('platform', 'platform_uploader'):
            root /= safe_filename(video.platform)
            if settings.subfolder == 'platform_uploader':
                root /= safe_filename(video.uploader, '未知作者', 40)
        core.site_cookies_fresh(video.url, manager.log)
        if 'material_parsed' not in info or getattr(task, 'refresh_material', False):
            restored, _ = parse_material(video.url, settings=settings)
            if info.get('id') != restored.info.get('id') or not restored.info.get('material_platform'):
                raise ValueError('素材已变更，请重新解析')
            info = task.video.info = restored.info
            task.refresh_material = False
        with Transfer(settings, _workdir(task), lambda: bool(task._stop), report, manager.log) as ctx:
            out = download_bundle(info, task.option, root, ctx)
            task.filepath = str(out)
            task.downloaded = task.total = sum(p.stat().st_size for p in set(ctx.files) if p.is_file())
            task.material_warnings = list(ctx.warnings)
        discard(task)
        manager._finish(task)
    except Exception as exc:
        task.speed, task.eta = 0, None
        if task._stop:
            task.status = core.CANCELED if task._stop == 'cancel' else core.PAUSED
            if task.status == core.CANCELED:
                discard(task)
        else:
            task.status = core.FAILED
            task.error = str(exc) or type(exc).__name__
            task.error_raw = task.error
            manager.log('warning', f'[任务{task.id}] {task.error}')
