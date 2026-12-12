"""Write a self-contained, movable WeChat article directory; expose no partial files."""

from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
from pathlib import Path
from tempfile import mkdtemp
from urllib.parse import parse_qsl, urlencode, urlsplit

from bs4 import BeautifulSoup

from ms_vendor.core.files import safe_filename
from .wechat_media import _QuietLogger, _ext
from .wechat_video import VideoError, prepare_video

_STYLE = """
:root {color-scheme:light dark; font:17px/1.8 system-ui,sans-serif}
body {max-width:46rem; margin:2rem auto 6rem; padding:0 1.3rem; overflow-wrap:anywhere}
h1 {font-size:1.7rem; line-height:1.35} header {border-bottom:1px solid #8886; margin-bottom:2em}
img, video, audio {display:block; max-width:100%; height:auto; margin:1rem auto}
video,audio {width:100%} video {background:#111} a {color:#b76546}
blockquote {border-left:3px solid #b76546; padding-left:1em; margin-left:0}
table,pre {display:block; overflow:auto} td,th {padding:.3em .6em; border:1px solid #8886}
"""


def _check(task):
    if hasattr(task, "check_cancelled"):
        task.check_cancelled()


def _public_source(url):
    u = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(u.query) if k in {"__biz", "mid", "idx", "sn"}])
    return u._replace(query=query, fragment="").geturl()


def _playlist(url, path, headers, task, kind, *, video_only=False):
    """Resolve HLS or DASH using the native engine, including separate audio groups."""
    from app.core import yt

    selector = "ba/b" if kind == "audio" else "bv/b" if video_only else "bv+ba/b/bv"
    params = {
        "quiet": True, "no_warnings": True, "logger": _QuietLogger(), "noplaylist": True,
        "socket_timeout": 15, "retries": 3, "fragment_retries": 3,
        "skip_unavailable_fragments": False, "http_headers": headers,
        "progress_hooks": [lambda _: _check(task)], "fixup": "never",
        "hls_prefer_native": True, "format": selector,
    }
    if proxy := getattr(getattr(task, "settings", None), "proxy", None):
        params["proxy"] = proxy
    with yt().YoutubeDL(params) as ydl:
        info = ydl.extract_info(url, download=False)
    streams = info.get("requested_formats") or [info]
    if not streams or len(streams) > 2 or any(s.get("has_drm") for s in streams):
        raise VideoError("播放清单没有可用的公开轨道")
    # Download each rendition independently. Windows and Android share selection;
    # only the local muxer differs. No intermediate playlist enters the archive.
    separate = None
    for index, stream in enumerate(streams):
        _check(task)
        target = path
        if index:
            target = separate = path.with_suffix(".m4a")
        descriptor = {k: info[k] for k in ("title", "id", "extractor", "extractor_key", "webpage_url") if k in info}
        descriptor.update(stream)
        tmpl = str(target).replace("%", "%%")
        with yt().YoutubeDL({**params, "outtmpl": tmpl}) as ydl:
            ydl.process_info(descriptor)
        _detect(target, "audio" if index else kind)
    return separate


def _detect(path, kind):
    """Preserve original bytes. A 200 response containing a login page is not a media file."""
    with path.open("rb") as fp:
        data = fp.read(512)
    if kind == "image":
        for magic, suffix in [(b"\xff\xd8\xff", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png"),
                              (b"GIF8", ".gif"), (b"BM", ".bmp")]:
            if data.startswith(magic):
                return suffix
        if data[8:12] == b"WEBP":
            return ".webp"
        if data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis", b"heic", b"heix", b"mif1"):
            return ".avif" if data[8:11] == b"avi" else ".heic"
    if kind in ("video", "audio"):
        if data[4:8] in (b"ftyp", b"styp", b"moov", b"mdat", b"free"):
            return ".m4a" if kind == "audio" else ".mp4"
        if data.startswith(b"\x1a\x45\xdf\xa3"):
            return ".webm"
        if data.startswith(b"G") and data[188:189] == b"G":
            return ".ts"
    if kind == "audio":
        if data.startswith(b"ID3") or (data.startswith(b"\xff") and data[1:2] >= b"\xe0"):
            return ".aac" if data[1:2] in (b"\xf1", b"\xf9") else ".mp3"
        if data[:4] in (b"OggS", b"fLaC", b"RIFF", b"#!AM"):
            return {b"OggS": ".ogg", b"fLaC": ".flac", b"RIFF": ".wav", b"#!AM": ".amr"}[data[:4]]
    raise ValueError("返回内容不是预期的媒体格式")


def _fetch(session, task, url, path, headers, kind, source=None):
    source = source or {}
    headers = {**headers, **source.get("headers", {})}
    separate = None
    if _ext(url, kind) in ("m3u8", "mpd") or source.get("playlist"):
        separate = _playlist(url, path, headers, task, kind, video_only=bool(source.get("audio")))
    elif hasattr(task, "transfer"):
        task.transfer(url, path, headers)
    else:
        # Used by Android and callers that have no desktop download manager.
        with session.get(url, headers=headers, stream=True, timeout=(10, 40)) as response:
            response.raise_for_status()
            with path.open("wb") as fp:
                for chunk in response.iter_content(256 * 1024):
                    _check(task)
                    fp.write(chunk)
            expected = response.headers.get("Content-Length")
            if expected and not response.headers.get("Content-Encoding") and path.stat().st_size != int(expected):
                raise IOError("连接提前中断")
    _check(task)
    ext = _detect(path, kind)
    if pair := source.get("audio"):
        separate = path.with_suffix(".m4a")
        _fetch(session, task, pair["url"], separate, headers, "audio", pair)
    return ext, separate


def _save_asset(session, task, asset, scratch, dest):
    kind = asset["type"]
    filename = Path(asset["filename"]).name
    headers = {"User-Agent": session.headers["User-Agent"], **asset["http_headers"]}
    errors = []
    for attempt, url in enumerate([asset["url"], *asset.get("alternatives", [])]):
        _check(task)
        # Separate candidate files prevent resuming a lower quality URL with other bytes.
        path = scratch / f"{attempt}-{filename}"
        try:
            source = asset.get("sources", {}).get(url)
            ext, audio = _fetch(session, task, url, path, headers, kind, source)
            media = path
            metadata = {}
            if kind == "video":
                media, operation = prepare_video(path, ext, task, audio)
                metadata["playback"] = operation
                if operation == "avc":
                    original = (dest / "original" / filename).with_suffix(ext)
                    original.parent.mkdir(exist_ok=True)
                    path.replace(original)
                    metadata["original"] = original.relative_to(dest.parent).as_posix()
                    if audio:
                        sound = original.with_suffix(_detect(audio, "audio"))
                        if sound == original:
                            sound = sound.with_name(sound.stem + "-audio" + sound.suffix)
                        audio.replace(sound)
                        metadata["original_audio"] = sound.relative_to(dest.parent).as_posix()
                if media != path:
                    ext = ".mp4"
            _check(task)
            final = (dest / filename).with_suffix(ext)
            media.replace(final)
            return {"path": f"{dest.name}/{final.name}", "bytes": final.stat().st_size, **metadata,
                    "status": "fallback" if attempt else "saved"}
        except Exception as exc:
            _check(task)
            # Keep the specific track/decoder error even when the final mirror
            # returns an unrelated HTTP failure. Never persist signed URLs.
            message = str(exc) if isinstance(exc, VideoError) else type(exc).__name__
            if message not in errors:
                errors.append(message)
            path.unlink(missing_ok=True)
    return {"status": "failed", "error": "、".join(errors)}


def _documents(parsed, assets, paths, warnings):
    source = _public_source(parsed.get("source_url") or parsed.get("final_url") or "")
    title, author = parsed["title"], parsed["author"]
    article = parsed["_article"]
    body = BeautifulSoup(article["html"], "html.parser")
    markdown = article["markdown"]
    appendix = []
    # Some articles also list each player's poster as a script "cover".
    # Preserve the poster file but never front-load it as a second lead image.
    posters = {a["poster"] for a in assets if a.get("poster") and paths.get(a["placeholder"])}
    for asset in assets:
        slot, label, kind = asset["placeholder"], asset["label"], asset["type"]
        path = paths.get(slot)
        key = "src" if kind == "image" else "href"
        matches = body.find_all(attrs={key: slot})
        if not path:
            for node in matches:
                node.replace_with(f"（{label}未保存）")
            markdown = re.sub(r"!?\[[^\n\[\]]*\]\(" + re.escape(slot) + r"\)", f"（{label}未保存）", markdown)
            markdown = markdown.replace(slot, "#unavailable")
            continue
        if slot in markdown:
            markdown = markdown.replace(slot, path)
        else:
            appendix.append(("!" if kind == "image" else "") + f"[{label}]({path})")

        for old in matches or [None]:
            if kind == "image":
                new = body.new_tag("img", src=path, alt=old.get("alt", label) if old else label,
                                   loading="lazy", decoding="async")
            else:
                new = body.new_tag(kind, src=path, controls="", preload="none")
                if kind == "video":
                    new["playsinline"] = ""
                if poster := paths.get(asset.get("poster")):
                    new["poster"] = poster
                new.string = label
            if old:
                old.replace_with(new)
            elif slot in posters:
                continue
            elif "cover" in asset["roles"]:
                body.insert(0, new)
            else:
                body.append(new)
    if appendix:
        markdown += "\n\n## 附件\n\n" + "\n\n".join(appendix)
    if warnings:
        markdown += "\n\n## 未保存的资源\n\n" + "\n".join(f"- {s}" for s in warnings)
        detail = body.new_tag("aside", id="unavailable")
        detail.string = "未保存的资源 · " + "、".join(warnings)
        body.append(detail)
    metadata = f"# {html.escape(title)}\n\n> 公众号：{html.escape(author)}  \n> 原文：[{source}]({source})\n\n---\n\n"
    page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; media-src 'self' file:; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><style>{_STYLE}</style></head><body>
<header><h1>{html.escape(title)}</h1><p>{html.escape(author)} · <a rel="noreferrer" href="{html.escape(source)}">原文</a></p></header>
<main>{body}</main></body></html>"""
    return page, metadata + markdown.strip() + "\n"


def _write(session, parsed, staging, task):
    assets = parsed["assets"]
    warnings = list(parsed["_article"].get("missing", []))
    dest = staging / "article-assets"
    dest.mkdir()
    scratch = staging / ".part"
    scratch.mkdir()
    paths, records = {}, []
    task.update(total_items=len(assets) + 1)
    for i, asset in enumerate(assets):
        task.update(current=asset["filename"], current_index=i + 1, percent=i * 100 // (len(assets) + 1))
        item = _save_asset(session, task, asset, scratch, dest)
        records.append({k: asset[k] for k in ("type", "label", "roles")} | item)
        if item["status"] == "failed":
            warnings.append(f"{asset['label']}（{item['error']}）")
        else:
            paths[asset["placeholder"]] = item["path"]
    for message in warnings:
        task.add_warning(f"公众号归档未完整保存 · {message}")
    shutil.rmtree(scratch)
    page, markdown = _documents(parsed, assets, paths, warnings)
    (staging / "index.html").write_text(page, encoding="utf-8")
    (staging / "article.md").write_text(markdown, encoding="utf-8")
    manifest = {"version": 1, "title": parsed["title"], "author": parsed["author"],
                "complete": not warnings, "missing": warnings, "assets": records}
    (staging / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    _check(task)


def save_archive(session, parsed: dict, output_dir: Path, task) -> Path:
    if "html" not in (parsed.get("_article") or {}):
        raise ValueError("请重新解析旧版文章后再保存离线包")
    output_dir = Path(output_dir).expanduser()
    output_dir.mkdir(parents=True, exist_ok=True)
    slug = hashlib.sha256(parsed["work_id"].encode()).hexdigest()[:8]
    base = f"{safe_filename(parsed['title'], limit=64)}-{slug}"
    staging = Path(mkdtemp(prefix=".wx-", dir=output_dir))
    try:
        _write(session, parsed, staging, task)
        index = 0
        while True:
            target = output_dir / (base if not index else f"{base}-{index}")
            try:
                staging.rename(target)
                break
            except OSError:
                if not target.exists():
                    raise
                index += 1
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    for item in target.rglob("*"):
        if item.is_file():
            task.add_file(item)
    task.update(open_path=str(target), percent=100, current="index.html")
    return target
