"""Thread-safe background download task management."""

from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from typing import Any


class TaskContext:
    """A small progress reporter passed to every platform adapter."""

    def __init__(self, manager: "TaskManager", task_id: str) -> None:
        self.manager = manager
        self.task_id = task_id

    def update(self, **updates: Any) -> None:
        self.manager.update(self.task_id, **updates)

    def add_file(self, path: Path | str) -> None:
        self.manager.add_file(self.task_id, path)

    def add_warning(self, message: str) -> None:
        self.manager.add_warning(self.task_id, message)


class TaskManager:
    def __init__(self) -> None:
        self._tasks: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def create(
        self,
        adapter: Any,
        parsed: dict[str, Any],
        output_dir: Path,
        options: dict[str, Any] | None = None,
    ) -> str:
        task_id = uuid.uuid4().hex
        now = time.time()
        asset_count = len(parsed.get("assets") or [])

        with self._lock:
            self._tasks[task_id] = {
                "success": True,
                "task_id": task_id,
                "platform": adapter.platform_id,
                "status": "queued",
                "percent": 0,
                "current": "任务已加入队列",
                "current_index": 0,
                "total_items": asset_count,
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "files": [],
                "errors": [],
                "error": None,
                "output_dir": str(output_dir),
                "open_path": None,
                "created_at": now,
                "updated_at": now,
            }

        thread = threading.Thread(
            target=self._run,
            args=(task_id, adapter, parsed, output_dir, options or {}),
            daemon=True,
        )
        thread.start()
        return task_id

    def _run(
        self,
        task_id: str,
        adapter: Any,
        parsed: dict[str, Any],
        output_dir: Path,
        options: dict[str, Any],
    ) -> None:
        context = TaskContext(self, task_id)
        try:
            context.update(status="running", current="正在准备下载")
            open_path = adapter.download(parsed, output_dir, options, context)
            task_snapshot = self.get(task_id) or {}
            context.update(
                status="done",
                percent=100,
                current="下载完成",
                current_index=task_snapshot.get("total_items", 0),
                open_path=str(open_path or output_dir),
            )
        except Exception as exc:
            context.update(
                status="failed",
                current="下载失败",
                error=str(exc) or exc.__class__.__name__,
            )

    def update(self, task_id: str, **updates: Any) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task.update(updates)
            task["updated_at"] = time.time()

    def add_file(self, task_id: str, path: Path | str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task.setdefault("files", []).append(str(path))
            task["updated_at"] = time.time()

    def add_warning(self, task_id: str, message: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task.setdefault("errors", []).append(message)
            task["updated_at"] = time.time()

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            task = self._tasks.get(task_id)
            return dict(task) if task else None
