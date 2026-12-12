"""Read downloaded archives without opening a WebView or loading network resources.

A MediaStore file descriptor is shared only for the duration of the bridge call.
No archive entry names are used as local output paths.
"""
from __future__ import annotations

import json
import os
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zipfile import ZIP_STORED, ZipFile

_TYPES = {
    "image": "jpg jpeg jfif webp png gif bmp avif heic heif",
    "video": "mp4 mov ts webm m4v mkv 3gp",
    "audio": "mp3 m4a wav flac amr ogg opus aac",
}
_EXT = {ext: kind for kind, exts in _TYPES.items() for ext in exts.split()}
_MAX_TEXT = 3 << 20
_MAX_FILES = 4096


def _kind(name):
    if not name or name.startswith("/") or "\\" in name or ":" in name or ".." in name.split("/"):
        return ""
    return _EXT.get(name.rsplit(".", 1)[-1].lower(), "")


class _Article(HTMLParser):
    def __init__(self, assets, root="main"):
        super().__init__()
        self.assets = assets
        self.rows, self.parts = [], []
        self.root = root
        self.active = not root
        self.skip = None
        self.media = None
        self.heading = False

    def asset(self, src, kind):
        try:
            url = urlsplit(src or "")
            name = unquote(url.path).removeprefix("./")
            item = self.assets.get(name)
            if not (url.scheme or url.netloc) and item and item["kind"] == kind:
                return dict(item)
        except ValueError:
            pass
        return None

    def emit(self, row):
        if len(self.rows) >= _MAX_FILES:
            raise ValueError("正文段落过多")
        self.rows.append(row or {"kind": "text", "text": "此素材未保存在离线包内"})

    def finish_media(self):
        if self.media is not None:
            kind, asset, poster = self.media
            if asset and poster and kind == "video":
                asset["poster"] = poster
            self.emit(asset)
            self.media = None

    def flush(self):
        text = " ".join("".join(self.parts).split())
        if text:
            self.emit({"kind": "heading" if self.heading else "text", "text": text})
        self.parts.clear()

    def handle_data(self, data):
        if self.active and not self.skip and self.media is None:
            self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == self.root:
            self.active = True
        if self.skip or not self.active:
            return
        if tag in ("script", "iframe", "style", "noscript", "template", "object", "head"):
            self.skip = tag
            return
        if tag == "source" and self.media:
            kind, asset, poster = self.media
            self.media = kind, asset or self.asset(dict(attrs).get("src"), kind), poster
            return
        if tag in ("img", "video", "audio"):
            self.finish_media()
            self.flush()
            a = dict(attrs)
            if tag == "img":
                self.emit(self.asset(a.get("src"), "image"))
            else:
                self.media = tag, self.asset(a.get("src"), tag), self.asset(a.get("poster"), "image")
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.flush()
            self.heading = True
        elif tag in ("p", "section", "div", "br", "li", "pre", "aside", "blockquote", "tr"):
            self.flush()
        elif tag in ("th", "td"):
            self.parts.append("  ")

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip == tag:
                self.skip = None
            return
        if self.media and (tag == self.media[0] or tag == self.root):
            self.finish_media()
        if tag in ("p", "section", "div", "li", "pre", "aside", "blockquote", "tr", self.root):
            self.flush()
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.flush()
            self.heading = False
        if tag == self.root:
            self.active = False


def catalog(fd):
    """Only materialize the index. The viewer asks for each visible attachment separately."""
    with os.fdopen(os.dup(fd), "rb") as source, ZipFile(source) as bundle:
        files = bundle.infolist()
        if len(files) > _MAX_FILES:
            raise ValueError("离线包条目过多")
        assets = {}
        for i, item in enumerate(files):
            name = item.filename
            kind = _kind(name)
            if kind and item.file_size and not item.flag_bits & 1:
                assets[name] = {"id": i, "kind": kind, "name": name.split("/")[-1], "size": item.file_size}
                # New mobile archives store existing AV bytes without compression. Validate
                # the local header using ZipFile itself (including ZIP64), then expose the
                # exact slice for Android's seekable AssetFileDescriptor. No video copy.
                if kind in ("video", "audio") and item.compress_type == ZIP_STORED and item.compress_size == item.file_size:
                    with bundle.open(item):
                        start = source.tell()
                        if 0 < start <= os.fstat(source.fileno()).st_size - item.file_size:
                            assets[name]["offset"] = start
        if "index.html" in bundle.namelist():
            index = bundle.getinfo("index.html")
            if index.file_size > _MAX_TEXT:
                raise ValueError("文章正文超过 3 MiB")
            html = bundle.read(index).decode("utf-8-sig", "replace")
            root = next((tag for tag in ("main", "article", "body") if re.search(fr"<{tag}\b", html, re.I)), "")
            parser = _Article(assets, root)
            parser.feed(html)
            parser.close()
            parser.finish_media()
            parser.flush()
            if parser.rows:
                # Older archives can contain locally downloaded attachments which were
                # never inserted in the HTML (e.g. an iframe was removed upstream).
                seen = {r.get("id") for r in parser.rows}
                seen.update(r["poster"]["id"] for r in parser.rows if r.get("poster"))
                extra = [a for a in assets.values() if a["id"] not in seen]
                if extra:
                    parser.emit({"kind": "heading", "text": "其他离线附件"})
                    for asset in extra:
                        parser.emit(asset)
                return json.dumps({"article": True, "rows": parser.rows}, ensure_ascii=False)
        if not assets:
            raise ValueError("没有可查看的离线内容")
        return json.dumps({"article": False, "rows": list(assets.values())}, ensure_ascii=False)


def materialize(fd, entry_id, expected, dest, cancellation):
    """Copy a single member with CRC verification. Destination is a private, generated scratch file."""
    path = Path(dest)
    try:
        with os.fdopen(os.dup(fd), "rb") as source, ZipFile(source) as bundle:
            item = bundle.infolist()[entry_id]
            if not _kind(item.filename) or item.file_size != expected or entry_id < 0:
                raise ValueError("离线包已发生变化，请重新打开")
            count = 0
            with bundle.open(item) as src, path.open("wb") as target:
                while data := src.read(256 << 10):
                    if cancellation.cancelled():
                        raise InterruptedError("已取消读取")
                    count += len(data)
                    if count > expected:
                        raise ValueError("离线内容长度异常")
                    target.write(data)
            if count != expected:
                raise ValueError("离线内容不完整")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
