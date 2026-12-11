"""下载分支：material_job 的落地执行。

为什么不让 yt-dlp 直接下：
* 视频号给的是加密流 + decodeKey，必须用适配器的解密下载器；
* 公众号要落 Markdown/HTML 离线包，yt-dlp 只会存单文件；
* 豆包图片要带 Referer/UA，否则 CDN 直接 403。

所以这一层把上游的 DownloadTask 当成进度条，把真正的下载交回平台适配器。
"""

from __future__ import annotations

import time
from pathlib import Path

from .. import core as appcore


class _Stopped(Exception):
    pass


class _ProgressTask:
    """喂给平台适配器的 TaskContext 替身：把它的进度翻译成上游 DownloadTask 的字段。"""

    def __init__(self, manager, task):
        self.manager = manager
        self.task = task
        self._last = 0.0
        self._t0 = time.monotonic()

    def update(self, **fields):
        task = self.task
        if getattr(task, '_stop', None):
            raise _Stopped()
        percent = fields.get('percent')
        if percent is not None:
            try:
                task.progress = max(0.0, min(1.0, float(percent) / 100.0))
            except (TypeError, ValueError):
                pass
        current = fields.get('current')
        if current:
            task.stage = str(current)
        downloaded = fields.get('downloaded_bytes')
        if downloaded is not None:
            try:
                task.downloaded = max(int(task.downloaded or 0), int(downloaded))
            except (TypeError, ValueError):
                pass
        total = fields.get('total_bytes')
        if total:
            try:
                task.total = max(int(task.total or 0), int(total))
            except (TypeError, ValueError):
                pass
        now = time.monotonic()
        if now - self._last >= 0.2:
            self._last = now
            elapsed = max(now - self._t0, 0.5)
            task.speed = int((task.downloaded or 0) / elapsed)
            try:
                self.manager.on_update(task)
            except Exception:  # noqa: BLE001 - 界面刷新失败不影响下载
                pass

    # 适配器用到的其余接口
    def add_file(self, path):
        self.task.filepath = str(path)

    def add_warning(self, message):
        self.manager.log('warning', f'[任务{self.task.id}] {message}')


def run_material_download(manager, task) -> None:
    """在下载线程里执行；结束后一定给 task 一个明确状态。"""
    job = getattr(task.video, 'material_job', None) or {}
    info = task.video.info or {}
    platform = job.get('platform') or info.get('material_platform') or ''
    adapter = job.get('adapter')
    parsed = job.get('parsed') or info.get('material_parsed') or {}
    if adapter is None:                       # 历史记录里恢复的任务没有适配器实例：重新建一个
        from .bridge import _registry

        adapter = _registry().get(platform)
    ctx = _ProgressTask(manager, task)
    task.status = appcore.RUNNING
    task.stage = '准备下载'
    try:
        manager.on_update(task)
    except Exception:  # noqa: BLE001
        pass
    try:
        out = adapter.download(parsed, Path(task.out_dir), {'remove_watermark': True}, ctx)
    except _Stopped:
        task.speed, task.eta = 0, None
        if task._stop == 'cancel':
            task.status = appcore.CANCELED
            manager.log('info', f'[任务{task.id}] 已取消')
        else:
            task.status = appcore.PAUSED
        return
    except Exception as exc:  # noqa: BLE001 - 任何失败都要回到界面
        task.status = appcore.FAILED
        task.error = str(exc) or exc.__class__.__name__
        task.error_raw = f'material:{job.get("platform")}: {exc!r}'
        task.speed, task.eta = 0, None
        manager.log('warning', f'[任务{task.id}] 下载失败：{exc}')
        return
    task.filepath = str(out or task.out_dir)
    task._expected_name = task.filepath
    manager._finish(task)
