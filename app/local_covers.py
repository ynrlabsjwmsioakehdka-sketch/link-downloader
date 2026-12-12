"""Bounded, disposable local thumbnails. All filesystem work runs in a media worker."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile
import threading
import time

from PySide6.QtGui import QImageReader

from .config import DATA
from .local_media import picture

MAX_BYTES = 96 << 20
MAX_ENTRIES = 1200
_LOCK = threading.Lock()
_next_scan = 0
_writes = 0


def _trim(root, force=False):
    global _next_scan, _writes
    with _LOCK:
        now = time.monotonic()
        _writes += 1
        if not force and _writes < 24 and now < _next_scan:
            return
        _writes = 0
        _next_scan = now + 120
        entries = []
        for file in root.glob('*.jpg'):
            try:
                info = file.stat()
                entries.append((info.st_mtime_ns, info.st_size, file))
            except OSError:
                continue
        size = 0
        for idx, (_, length, file) in enumerate(sorted(entries, reverse=True)):
            size += length
            if idx >= MAX_ENTRIES or size > MAX_BYTES:
                try:
                    file.unlink(missing_ok=True)
                except OSError:
                    pass


def thumbnail(filename, edge, stamp, cache=None):
    source = Path(filename)
    root = Path(cache) if cache is not None else Path(DATA) / 'cache' / 'local-v1'
    signature = source.stat()
    ident = (str(source), stamp, signature.st_size, signature.st_mtime_ns, edge)
    name = hashlib.sha256(repr(ident).encode()).hexdigest() + '.jpg'
    target = root / name
    try:
        info = target.stat()
        if 0 < info.st_size <= 2 << 20:
            reader = QImageReader(str(target))
            dims = reader.size()
            if dims.isValid() and max(dims.width(), dims.height()) <= edge:
                image = reader.read()
                if not image.isNull():
                    if time.time() - info.st_mtime > 60:
                        os.utime(target)
                    return image
    except OSError:
        pass
    image = picture(source, edge)
    if image.isNull() or image.hasAlphaChannel():
        return image
    try:
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=root, suffix='.tmp', delete=False) as handle:
            tmp = Path(handle.name)
        try:
            if image.save(str(tmp), 'JPEG', 88):
                os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
        _trim(root)
    except OSError:
        pass  # Disk full/read-only. The in-memory thumbnail is still usable.
    return image


def history_cover(win, row, kind):
    """The page owns the queue. A removed row cannot paint a late worker result."""
    import weakref
    import shiboken6
    from PySide6.QtGui import QPixmap
    from .library import MediaJobs
    from .widgets import CoverView, compose_thumb

    if not hasattr(win, '_history_images'):
        win._history_images = MediaJobs(win)
    view = CoverView(78, 44, radius=6)
    view.set_placeholder(kind)
    view.clicked.connect(lambda: win._open_recent(row))
    ref = weakref.ref(view)
    edge = 192 if view.devicePixelRatioF() <= 2 else 256

    def render():
        image = thumbnail(row['filepath'], edge, row['ts'])
        return compose_thumb(image, edge, edge * 9 // 16) if not image.isNull() else None

    def ready(image):
        target = ref()
        if target is not None and shiboken6.isValid(target) and image is not None and not isinstance(image, Exception):
            target.set_pixmap(QPixmap.fromImage(image))

    job = win._history_images.submit(render, ready)
    if job:
        view.destroyed.connect(lambda: job.cancel())
    return view
