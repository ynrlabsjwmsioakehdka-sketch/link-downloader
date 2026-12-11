"""Persistent, bounded discovery jobs that reuse the existing downloader.

Only source metadata and task receipts are persisted. Browser cookies and media
URLs returned by the resolver stay in memory and never enter the job response.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from ms_vendor.core.deepseek_search import douyin_identity, search_deepseek


ACTIVE_STATES = {"queued", "searching", "waiting_user", "downloading"}
PROVIDERS = {"ego", "browser", "deepseek"}
_URL_RE = re.compile(r"https?://[^\s<>\"'，。；！？、]+", re.IGNORECASE)


def _default_database() -> Path:
    base = os.environ.get("DOWNLOADER_DATA_DIR")
    if base:
        return Path(base).expanduser() / "collections.sqlite3"
    root = Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share"))
    return root / "material-downloader" / "collections.sqlite3"


def _bounded_limit(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("采集数量应为 1 至 20 的整数")
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("采集数量应为 1 至 20 的整数") from exc
    if str(value).strip() != str(number) or not 1 <= number <= 20:
        raise ValueError("采集数量应为 1 至 20 的整数")
    return number


def _public_candidate(row: dict[str, Any], source: str = "douyin_browser") -> dict[str, Any] | None:
    url = str(row.get("url") or row.get("source_url") or "").strip()
    identity = douyin_identity(url)
    if not identity:
        return None
    # Whitelist, rather than copy, input: resolver/network data can contain cookies.
    return {
        "id": identity, "work_id": identity, "url": url,
        "title": str(row.get("title") or "待解析作品")[:1000],
        "author": str(row.get("author") or "")[:200],
        "cover": str(row.get("cover") or ""),
        "source": str(row.get("source") or source),
        "snippet": str(row.get("snippet") or "")[:1000],
        "status": "discovered", "task_id": None, "files": [], "error": None,
    }


class CollectionService:
    def __init__(self, registry: Any, task_manager: Any,
                 resolve_output_dir: Callable[[str | None], Path],
                 data_path: str | Path | None = None, *,
                 search_fn: Callable[..., Any] | None = None,
                 resolve_fn: Callable[..., Any] | None = None,
                 poll_interval: float = 0.3) -> None:
        self.registry = registry
        self.task_manager = task_manager
        self.resolve_output_dir = resolve_output_dir
        self.data_path = Path(data_path) if data_path is not None else _default_database()
        self.search_fn = search_fn
        self.resolve_fn = resolve_fn
        self.poll_interval = poll_interval
        self._lock = threading.RLock()
        self._loaded = False
        self._jobs: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._controls: dict[str, tuple[threading.Event, threading.Event]] = {}

    def _ensure_loaded(self) -> None:
        with self._lock:
            if self._loaded:
                return
            self.data_path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.data_path)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS collection_jobs (id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at REAL NOT NULL)")
                for job_id, payload in db.execute("SELECT id,payload FROM collection_jobs"):
                    try:
                        job = json.loads(payload)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(job, dict):
                        continue
                    if job.get("status") in ACTIVE_STATES:
                        job.update(status="interrupted", message="服务曾中断。点击继续任务；已记录完成的素材不会再次下载。", cancel_requested=False)
                        for candidate in job.get("candidates", []):
                            if candidate.get("status") in {"resolving", "downloading"}:
                                candidate.update(status="interrupted", error="运行曾中断，请检查已有文件后继续。")
                        job["updated_at"] = time.time()
                        db.execute("UPDATE collection_jobs SET payload=?,updated_at=? WHERE id=?", (json.dumps(job, ensure_ascii=False), job["updated_at"], job_id))
                    self._jobs[job_id] = job
            self._loaded = True

    def _save(self, job: dict[str, Any]) -> None:
        job["updated_at"] = time.time()
        with closing(sqlite3.connect(self.data_path, timeout=10)) as db, db:
            db.execute("INSERT OR REPLACE INTO collection_jobs(id,payload,updated_at) VALUES(?,?,?)",
                       (job["id"], json.dumps(job, ensure_ascii=False), job["updated_at"]))

    def _update(self, job_id: str, **values: Any) -> dict[str, Any]:
        with self._lock:
            job = self._jobs[job_id]
            job.update(values)
            self._save(job)
            return copy.deepcopy(job)

    def _candidate_update(self, job_id: str, candidate_id: str, **values: Any) -> None:
        with self._lock:
            job = self._jobs[job_id]
            for candidate in job["candidates"]:
                if candidate["id"] == candidate_id:
                    candidate.update(values)
                    break
            self._save(job)

    def plan(self, text: str, limit: int = 5, provider: str = "ego") -> dict[str, Any]:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("请输入抖音作品链接或搜索需求")
        text = text.strip()
        if len(text) > 4000:
            raise ValueError("输入内容过长，请控制在 4000 字以内")
        limit = _bounded_limit(limit)
        if provider not in PROVIDERS:
            raise ValueError("未知搜索方式")
        links: list[str] = []
        seen: set[str] = set()
        urls = _URL_RE.findall(text)
        for raw_url in urls:
            url = raw_url.rstrip(")）]】}")
            identity = douyin_identity(url)
            if identity and identity not in seen:
                seen.add(identity)
                links.append(url)
        if urls:
            if not links:
                raise ValueError("当前采集演示仅支持抖音作品链接；其他平台请使用原有下载入口。")
            if len(links) > 20:
                raise ValueError("单次最多导入 20 个抖音作品链接")
            warnings = ["部分链接不属于抖音作品，已忽略。"] if len(links) < len(set(urls)) else []
            return {"input_type": "links", "query": "", "limit": len(links), "platform": "douyin", "provider": provider, "warnings": warnings, "links": links}

        query = text
        count_match = re.search(r"(?<!\d)(\d{1,3})\s*(?:条|个|部|篇)(?:抖音)?", query)
        if count_match:
            limit = _bounded_limit(count_match.group(1))
            query = query[:count_match.start()] + query[count_match.end():]
        query = re.sub(r"^(?:请|麻烦)?\s*(?:帮我|给我)?\s*(?:在抖音(?:上)?|从抖音)?\s*(?:搜索|搜一下|搜|找一下|找|查找|下载|采集)\s*", "", query)
        query = re.sub(r"^(?:在)?抖音(?:上)?\s*(?:搜索|搜|找)?\s*", "", query)
        query = re.sub(r"\s*(?:并|然后|再)(?:帮我)?(?:下载|保存|采集)(?:下来|到本地)?[。！!]*$", "", query)
        query = re.sub(r"\s*(?:视频|素材)[。！!]*$", "", query).strip(" ，,。！!")
        if not query:
            raise ValueError("请补充要搜索的主题或关键词，例如：露营教程")
        if len(query) > 128:
            raise ValueError("搜索需求较长，请将搜索词精简至 128 字以内")
        warnings: list[str] = []
        if re.search(r"最近|近[一二三四五六七八九十\d]+[天周月年]|今天|昨天|本周|本月|热门|最新|点赞|播放量|按.*排序|\d{4}[-年/]", text):
            warnings.append("本版只执行关键词搜索和数量限制，时间、热度及排序条件尚未自动应用；请调整搜索词或在浏览器中手动筛选。")
        return {"input_type": "search", "query": query, "limit": limit, "platform": "douyin", "provider": provider, "warnings": warnings, "links": []}

    def _validate_plan(self, plan: Any) -> dict[str, Any]:
        if not isinstance(plan, dict):
            raise ValueError("请先确认采集条件")
        if plan.get("platform", "douyin") != "douyin":
            raise ValueError("当前采集演示仅支持抖音")
        provider = str(plan.get("provider") or "ego")
        kind = plan.get("input_type", "search")
        if kind == "links":
            links = plan.get("links")
            if not isinstance(links, list) or not links or not all(isinstance(x, str) for x in links):
                raise ValueError("请提供有效的抖音作品链接列表")
            return self.plan("\n".join(links), 5, provider)
        if kind != "search":
            raise ValueError("未知采集任务类型")
        query = plan.get("query")
        if not isinstance(query, str) or not query.strip() or len(query.strip()) > 128:
            raise ValueError("搜索词须为 1 至 128 字")
        if provider not in PROVIDERS:
            raise ValueError("未知搜索方式")
        # An edited keyword is literal. Do not reinterpret its numbers a second time.
        result = {"input_type": "search", "query": query.strip(), "limit": _bounded_limit(plan.get("limit", 5)), "platform": "douyin", "provider": provider, "warnings": [], "links": []}
        if isinstance(plan.get("warnings"), list):
            result["warnings"] = [str(item)[:500] for item in plan["warnings"][:5]]
        return result

    def create(self, plan: dict[str, Any], output_dir: str | None = None) -> dict[str, Any]:
        checked = self._validate_plan(plan)
        if checked["input_type"] == "search" and checked["provider"] == "deepseek" and not os.environ.get("DEEPSEEK_API_KEY", "").strip():
            raise ValueError("尚未配置 DEEPSEEK_API_KEY，请先使用抖音站内搜索。")
        output = self.resolve_output_dir(output_dir)
        self._ensure_loaded()
        now = time.time()
        job_id = uuid.uuid4().hex
        job = {"id": job_id, "plan": checked, "status": "queued", "message": "任务已加入队列", "candidates": [], "created_at": now, "updated_at": now, "output_dir": str(output), "error": None, "cancel_requested": False, "action": "search", "selected_ids": []}
        with self._lock:
            self._jobs[job_id] = job
            self._save(job)
            self._start(job_id, self._search)
        return self.get(job_id)  # type: ignore[return-value]

    def get(self, job_id: str) -> dict[str, Any] | None:
        self._ensure_loaded()
        with self._lock:
            job = self._jobs.get(job_id)
            return copy.deepcopy(job) if job else None

    def list_jobs(self) -> list[dict[str, Any]]:
        self._ensure_loaded()
        with self._lock:
            return copy.deepcopy(sorted(self._jobs.values(), key=lambda item: item["updated_at"], reverse=True)[:100])

    def _required(self, job_id: str) -> dict[str, Any]:
        self._ensure_loaded()
        if job_id not in self._jobs:
            raise KeyError("采集任务不存在")
        return self._jobs[job_id]

    def _active(self, job_id: str) -> bool:
        thread = self._threads.get(job_id)
        return bool(thread and thread.is_alive())

    def _start(self, job_id: str, worker: Callable[..., None]) -> None:
        if self._active(job_id):
            return
        cancel, resume = threading.Event(), threading.Event()
        self._controls[job_id] = cancel, resume
        thread = threading.Thread(target=self._run, args=(job_id, worker, cancel, resume), daemon=True, name=f"collect-{job_id[:8]}")
        self._threads[job_id] = thread
        thread.start()

    def _run(self, job_id: str, worker: Callable[..., None], cancel: threading.Event, resume: threading.Event) -> None:
        try:
            worker(job_id, cancel, resume)
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            self._update(job_id, status="cancelled" if cancel.is_set() else "failed", message="任务已取消" if cancel.is_set() else message, error=None if cancel.is_set() else message)
        finally:
            snapshot = self.get(job_id)
            if snapshot and snapshot['status'] in {'completed', 'partial', 'cancelled'} and snapshot['plan']['provider'] != 'browser':
                from ms_vendor.core.ego_douyin import finish_session
                finish_session()
            with self._lock:
                if self._threads.get(job_id) is threading.current_thread():
                    self._threads.pop(job_id, None)
                    self._controls.pop(job_id, None)

    def _reporter(self, job_id: str, phase: str) -> Callable[[dict[str, Any]], None]:
        def report(event: dict[str, Any]) -> None:
            status = "waiting_user" if event.get("status") == "waiting_user" else phase
            self._update(job_id, status=status, message=str(event.get("message") or "正在处理"))
        return report

    def _search(self, job_id: str, cancel: threading.Event, resume: threading.Event) -> None:
        job = self.get(job_id)
        assert job is not None
        plan = job["plan"]
        self._update(job_id, status="searching", message="正在获取抖音候选作品", error=None)
        if plan["input_type"] == "links":
            rows = [{"url": url, "source": "input"} for url in plan["links"]]
        elif plan["provider"] == "deepseek":
            rows = search_deepseek(plan["query"], plan["limit"], report=self._reporter(job_id, "searching"), cancel_event=cancel)
        else:
            search_fn = self.search_fn
            if search_fn is None:
                if plan['provider'] == 'ego':
                    from ms_vendor.core.ego_douyin import search_douyin
                else:
                    from ms_vendor.core.douyin_browser import search_douyin
                search_fn = search_douyin
            rows = search_fn(plan["query"], plan["limit"], report=self._reporter(job_id, "searching"), cancel_event=cancel, resume_event=resume)
        if cancel.is_set():
            self._update(job_id, status="cancelled", message="搜索已取消")
            return
        candidates: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            candidate = _public_candidate(row)
            if candidate and candidate["id"] not in seen:
                seen.add(candidate["id"])
                candidates.append(candidate)
            if len(candidates) >= plan["limit"]:
                break
        message = f"找到 {len(candidates)} 个候选作品，请选择要下载的内容" if candidates else "没有找到可识别的抖音作品链接。可修改关键词，或切换站内搜索后重试。"
        self._update(job_id, status="ready", candidates=candidates, message=message)

    def download(self, job_id: str, candidate_ids: list[str]) -> dict[str, Any]:
        if not isinstance(candidate_ids, list) or not candidate_ids or not all(isinstance(x, str) for x in candidate_ids):
            raise ValueError("请先选择要下载的候选作品")
        selected = list(dict.fromkeys(candidate_ids))
        if len(selected) > 20:
            raise ValueError("单次最多下载 20 个作品")
        with self._lock:
            job = self._required(job_id)
            ids = {row["id"] for row in job["candidates"]}
            if not set(selected).issubset(ids):
                raise ValueError("选择中包含不存在的候选作品")
            if self._active(job_id):
                if job.get("action") == "download" and job.get("selected_ids") == selected:
                    return copy.deepcopy(job)
                raise ValueError("任务正在执行，请等待完成或先取消")
            pending = [row for row in job["candidates"] if row["id"] in selected and row["status"] != "done"]
            if not pending:
                return copy.deepcopy(job)
            self._update(job_id, status="queued", message="正在准备下载所选作品", error=None, cancel_requested=False, selected_ids=selected, action="download")
            self._start(job_id, self._download)
            return copy.deepcopy(self._jobs[job_id])

    def _download(self, job_id: str, cancel: threading.Event, resume: threading.Event) -> None:
        job = self.get(job_id)
        assert job is not None
        output_dir = self.resolve_output_dir(job["output_dir"])
        selected = job["selected_ids"]
        for candidate in job["candidates"]:
            candidate_id = candidate["id"]
            if candidate_id not in selected or candidate["status"] == "done":
                continue
            if cancel.is_set():
                break
            self._update(job_id, status="downloading", message=f"正在解析：{candidate['title']}")
            self._candidate_update(job_id, candidate_id, status="resolving", error=None, task_id=None)
            try:
                resolve_fn = self.resolve_fn
                if resolve_fn is None:
                    if job['plan']['provider'] in {'ego', 'deepseek'}:
                        from ms_vendor.core.ego_douyin import resolve_douyin
                    else:
                        from ms_vendor.core.douyin_browser import resolve_douyin
                    resolve_fn = resolve_douyin
                parsed = resolve_fn(candidate["url"], report=self._reporter(job_id, "downloading"), cancel_event=cancel, resume_event=resume)
                if cancel.is_set():
                    self._candidate_update(job_id, candidate_id, status="discovered")
                    break
                if not isinstance(parsed, dict) or parsed.get("success") is False or not parsed.get("assets"):
                    raise ValueError(str((parsed or {}).get("error") or "作品没有可下载的素材"))
                parsed["platform"] = "douyin"
                actual_id = str(parsed.get('work_id') or parsed.get('aweme_id') or '')
                if candidate['work_id'].isdigit() and actual_id != candidate['work_id']:
                    raise ValueError('解析到的作品与所选链接不一致，已停止下载')
                adapter = self.registry.get("douyin")
                task_id = self.task_manager.create(adapter, parsed, output_dir, {})
                self._candidate_update(job_id, candidate_id, status="downloading", task_id=task_id, title=str(parsed.get("title") or candidate["title"]), author=str(parsed.get("author") or candidate["author"]))
                self._update(job_id, status="downloading", message="正在下载；完成后会检查本地文件")
                last_receipt: tuple[Any, ...] | None = None
                while True:
                    task = self.task_manager.get(task_id)
                    if task is None:
                        raise RuntimeError("底层下载任务已丢失，请检查文件后重试")
                    files = [str(path) for path in task.get("files", [])]
                    receipt = (task.get("status"), tuple(files), int(task.get("percent") or 0))
                    if receipt != last_receipt:
                        self._candidate_update(job_id, candidate_id, files=files, percent=receipt[2])
                        last_receipt = receipt
                    if task.get("status") == "done":
                        media = [Path(path) for path in files if Path(path).suffix.lower() not in {".json", ".txt", ".md"}]
                        if not media or not all(path.is_file() and path.stat().st_size > 0 for path in media):
                            raise RuntimeError("下载器报告完成，但未找到有效的本地素材文件")
                        self._candidate_update(job_id, candidate_id, status="done", files=files, percent=100, error=None)
                        break
                    if task.get("status") == "failed":
                        raise RuntimeError(str(task.get("error") or "下载失败"))
                    # Existing download tasks cannot be force-cancelled. Keep tracking the
                    # current task, then stop before starting the next candidate.
                    time.sleep(self.poll_interval)
            except Exception as exc:
                self._candidate_update(job_id, candidate_id, status="failed", error=str(exc) or exc.__class__.__name__)
                if cancel.is_set():
                    break
        job = self.get(job_id)
        assert job is not None
        chosen = [row for row in job["candidates"] if row["id"] in selected]
        done = sum(row["status"] == "done" for row in chosen)
        if cancel.is_set():
            self._update(job_id, status="cancelled", message=f"已停止后续采集；所选作品中 {done} 个已完成")
        else:
            status = "completed" if done == len(chosen) else "partial" if done else "failed"
            self._update(job_id, status=status, message=f"所选 {len(chosen)} 个作品中，{done} 个下载完成，{len(chosen) - done} 个未完成", error=None if done else "所选作品均未下载成功，请查看各项原因后重试。")

    def resume(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._required(job_id)
            if self._active(job_id):
                if job["status"] == "waiting_user":
                    self._controls[job_id][1].set()
                    return self._update(job_id, message="已请求继续，正在检查浏览器状态")
                return copy.deepcopy(job)
            if job["status"] in {"completed", "ready"}:
                return copy.deepcopy(job)
            self._update(job_id, status="queued", error=None, cancel_requested=False, message="正在继续任务")
            self._start(job_id, self._download if job.get("action") == "download" else self._search)
            return copy.deepcopy(self._jobs[job_id])

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._required(job_id)
            if job["status"] in {"completed", "cancelled"}:
                return copy.deepcopy(job)
            if self._active(job_id):
                self._controls[job_id][0].set()
                self._controls[job_id][1].set()
                downloading = any(row["status"] == "downloading" for row in job["candidates"])
                return self._update(job_id, cancel_requested=True, message="已请求取消；当前文件下载结束后停止后续作品" if downloading else "已请求取消，正在结束当前浏览器操作")
            return self._update(job_id, status="cancelled", cancel_requested=True, message="任务已取消")
