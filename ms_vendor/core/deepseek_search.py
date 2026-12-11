"""Optional public-web discovery. Authentication stays in the local process."""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import requests


SEARCH_ENDPOINT = "https://api.deepseek.com/v1/tools/search"


def douyin_identity(url: str) -> str | None:
    """Accept real Douyin work URLs, not search/user pages or lookalike hosts."""
    try:
        parsed = urlsplit(str(url))
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
        return None
    if host not in {"douyin.com", "www.douyin.com", "v.douyin.com", "m.douyin.com", "iesdouyin.com", "www.iesdouyin.com"}:
        return None
    match = re.search(r"/(?:share/)?(?:video|note)/(\d+)(?:/|$)", parsed.path)
    if match:
        return match.group(1)
    if host == "v.douyin.com" and re.fullmatch(r"/[A-Za-z0-9_-]+/?", parsed.path):
        return "short:" + parsed.path.strip("/")
    # Browser search results sometimes use a modal URL rather than /video/id.
    modal_id = (parse_qs(parsed.query).get("modal_id") or [""])[0]
    if modal_id.isdigit():
        return modal_id
    return None


def search_deepseek(query: str, limit: int = 5, *, session: Any = None,
                    cancel_event: Any = None, report: Any = None) -> list[dict[str, Any]]:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise ValueError("尚未配置 DEEPSEEK_API_KEY，请选择抖音站内搜索，或在启动服务前设置环境变量。")
    if cancel_event is not None and cancel_event.is_set():
        return []
    search_query = f"{query} site:douyin.com"
    if len(search_query) > 128:
        raise ValueError("DeepSeek 搜索词过长，请缩短至 112 个字符以内。")
    if report:
        report({"status": "searching", "message": "正在通过 DeepSeek 查找公开的抖音作品链接"})
    client = session or requests
    try:
        response = client.post(
            SEARCH_ENDPOINT,
            headers={"Authorization": f"Bearer {key}"},
            json={"query": search_query, "count": min(50, max(limit * 3, 10))},
            timeout=(10, 40),
        )
        if response.status_code != 200:
            hints = {401: "API Key 无效", 402: "账户余额不足", 429: "搜索请求过于频繁，请稍后重试"}
            raise ValueError(f"DeepSeek 搜索失败：{hints.get(response.status_code, 'HTTP ' + str(response.status_code))}")
        payload = response.json()
    except requests.RequestException as exc:
        # Do not print request objects or headers, which may contain the API key.
        raise ValueError("DeepSeek 搜索网络请求失败，请检查网络后重试。") from exc
    except (TypeError, KeyError) as exc:
        raise ValueError("DeepSeek 搜索返回了无法识别的数据。") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("DeepSeek 搜索返回了无法识别的数据。")
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in payload["results"]:
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or "")
        work_id = douyin_identity(url)
        if not work_id or work_id in seen:
            continue
        seen.add(work_id)
        candidates.append({
            "id": work_id, "work_id": work_id, "url": url,
            "title": str(row.get("title") or "待解析作品"),
            "author": "", "cover": "", "source": "deepseek",
            "snippet": str(row.get("snippet") or ""),
        })
        if len(candidates) >= limit:
            break
    return candidates
