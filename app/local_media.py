"""Local, read-only material index. No HTML renderer, network requests or shell launch."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .config import ffmpeg_dir

TYPES = {'视频': 'mp4 m4v mkv mov avi ts m2ts webm flv mpg wmv mpeg 3gp',
         '音频': 'mp3 mp2 m4a mka flac ogg wav aac amr opus wma oga',
         '图文': 'jpg jpeg webp png gif bmp avif heic heif jfif tif tiff jxl',
         '文本': 'txt md srt vtt lrc ass json csv log xml'}
EXT = {'.' + ext: kind for kind, names in TYPES.items() for ext in names.split()}
MAX_TEXT = 4 << 20


def kind_of(path):
    return EXT.get(path.suffix.lower(), '文件')


def desktop_kind(filepath, platform, quality, count):
    """SQLite projection. Do not stat a removable disk on every search keystroke."""
    if platform == '微信公众号' or '离线图文' in (quality or ''):
        return '文章'
    ext = os.path.splitext(filepath or '')[1].lower()
    name = EXT.get(ext)
    if not name:
        if ext == '.html' or '离线图文' in (quality or '') or platform == '微信公众号':
            return '文章'
        name = '图文' if count or not ext or '素材' in (quality or '') else '文件'
    return 'AI 生图' if name == '图文' and platform == '豆包' else name


def category(record):
    path = Path(record.get('filepath') or '')
    kind = kind_of(path)
    if kind != '文件':
        return kind
    if path.name.lower() == 'index.html' or record.get('platform') == '微信公众号' or (path / 'index.html').is_file():
        return '文章'
    if record.get('count') or path.is_dir():
        return '图文'
    return kind


@dataclass
class Item:
    kind: str
    path: Path | None = None
    text: str = ''
    poster: Path | None = None
    clean: Path | None = None
    live: Path | None = None
    ratio: float = 0


@dataclass
class Material:
    source: Path
    items: list[Item] = field(default_factory=list)
    article: bool = False
    caption: str = ''
    # Only a recognized local archive may export siblings of a selected HTML file.
    members: tuple[Path, ...] = ()


def _asset(root, url):
    if not url:
        return None
    try:
        u = urlsplit(url)
        name = unquote(u.path)
        if u.scheme or u.netloc or ':' in name or '\\' in name or name.startswith('/') or '..' in name.split('/'):
            return None
        path = (root / name).resolve()
        if path.is_relative_to(root) and path.is_file():
            return path
    except (RuntimeError, OSError, ValueError):
        return None


def _archive_members(index):
    """Recognize our archive even when opened via index.html, never copy its parent wholesale."""
    if index.name.lower() != 'index.html':
        return ()
    root = index.parent
    manifest = root / 'manifest.json'
    try:
        if (not manifest.is_file() or manifest.resolve() != manifest or manifest.stat().st_size > MAX_TEXT
                or not (root / 'article.md').is_file()):
            return ()
        spec = json.loads(manifest.read_text('utf-8-sig'))
    except (ValueError, OSError, RuntimeError):
        return ()
    if not isinstance(spec, dict) or spec.get('version') != 1 or not isinstance(spec.get('assets'), list):
        return ()
    members = {Path(index.name), Path('manifest.json'), Path('article.md')}
    for asset in spec['assets']:
        if not isinstance(asset, dict) or asset.get('type') not in ('image', 'audio', 'video'):
            return ()
        if asset.get('status') == 'failed':
            continue
        if not asset.get('path'):
            return ()
        for key in ('path', 'original', 'original_audio'):
            name = asset.get(key)
            if not name:
                continue
            if not isinstance(name, str) or not re.fullmatch(r'article-assets/(?:original/)?[^/:\\\x00]+', name):
                return ()
            path = Path(name)
            if not path.suffix or '..' in path.parts:
                return ()
            members.add(path)
    return tuple(sorted(members))


def _article(path):
    from bs4 import BeautifulSoup, Comment, NavigableString
    if path.stat().st_size > MAX_TEXT:
        raise ValueError('离线正文过大，请使用导出功能查看')
    soup = BeautifulSoup(path.read_text('utf-8-sig', errors='replace'), 'html.parser')
    main = soup.find('main') or soup.find('article') or soup.body or soup
    doc = Material(path.parent, article=True)
    parts = []

    def append_text(kind, value):
        for offset in range(0, len(value), 8192):
            if len(doc.items) >= 4096:
                raise ValueError('文章层级或素材数量超出阅读器上限')
            doc.items.append(Item(kind, text=value[offset:offset + 8192]))

    def flush():
        line = re.sub(r'\s+', ' ', ''.join(parts)).strip()
        if line:
            append_text('文字', line)
        parts.clear()

    def visit(tag, depth=0):
        if depth > 128 or len(doc.items) >= 4096:
            raise ValueError('文章层级或素材数量超出阅读器上限')
        if isinstance(tag, Comment):
            return
        if isinstance(tag, NavigableString):
            parts.append(str(tag))
            return
        name = tag.name
        if name in ('script', 'style', 'iframe', 'object', 'noscript', 'head', 'template'):
            return
        if name in ('img', 'audio', 'video'):
            flush()
            kind = {'img': '图文', 'audio': '音频', 'video': '视频'}[name]
            sources = [tag.get('src')] + [s.get('src') for s in tag.find_all('source')]
            file = next((p for src in sources if (p := _asset(path.parent, src)) and kind_of(p) == kind), None)
            poster = _asset(path.parent, tag.get('poster'))
            if file:
                preview = poster if poster and kind_of(poster) == '图文' else None
                ratio = 0
                if kind == '图文':
                    from PySide6.QtGui import QImageReader
                    size = QImageReader(str(file)).size()
                    if size.isValid() and size.width():
                        ratio = size.height() / size.width()
                doc.items.append(Item(kind, file, poster=preview, ratio=ratio))
            else:
                doc.items.append(Item('文字', text=f'〔本地缺少{kind}附件〕'))
            return
        if name in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6') and not tag.find(['img', 'video', 'audio']):
            flush()
            append_text('标题', tag.get_text(strip=True))
            return
        block = name in ('p', 'div', 'section', 'tr', 'li', 'pre', 'aside', 'br', 'blockquote', 'figure', 'figcaption')
        if block:
            flush()
        for child in tag.children:
            visit(child, depth + 1)
        if block:
            flush()
    visit(main)
    flush()
    # Old packages inserted all posters before the article, then repeated them on the players.
    posters = {i.poster for i in doc.items if i.poster}
    first_text = next((j for j, item in enumerate(doc.items) if item.text), 0)
    doc.items = [item for j, item in enumerate(doc.items)
                 if not (j < first_text and item.kind == '图文' and item.path in posters)]
    doc.caption = '\n\n'.join(i.text for i in doc.items if i.text)
    return doc


def _listed(folder):
    def order(path):
        return [int(x) if x.isdigit() else x for x in re.split(r'(\d+)', path.name.casefold())]
    return sorted((p for p in folder.iterdir() if p.suffix.lower() in EXT and p.is_file()
                   and not p.is_symlink() and p.resolve().is_relative_to(folder)), key=order)


def catalog(source):
    if not source:
        raise FileNotFoundError('未找到下载路径')
    path = Path(source).resolve(strict=True)
    index = path / 'index.html' if path.is_dir() else path
    if (index.suffix.lower() in ('.html', '.htm') and index.is_file() and not index.is_symlink()):
        doc = _article(index)
        doc.members = _archive_members(index)
        if not path.is_dir() and not doc.members:
            doc.source = path
        return doc
    result = Material(path)
    files = _listed(path) if path.is_dir() else [path]
    paired = {p: p.with_name(p.stem + '_clean.png') for p in files if kind_of(p) == '图文'}
    names = set(files)
    cleaned = set(paired.values()) & names
    clips = {p.stem: p for p in files if kind_of(p) == '视频'}
    live = {p: clips[p.stem] for p in paired if p.stem in clips and p not in cleaned}
    motion = set(live.values())
    for p in files:
        if p in cleaned or p in motion or (len(files) > 1 and p.name in ('metadata.json', 'manifest.json')):
            continue
        kind = kind_of(p)
        row = Item(kind, p, clean=paired.get(p) if paired.get(p) in names else None, live=live.get(p))
        if kind == '文本':
            if not result.caption and p.suffix.lower() in ('.md', '.txt'):
                result.caption = read_text(p)
        elif kind == '文件':
            row.text = f'{p.name}\n{p.stat().st_size:,} 字节\n此格式暂不支持预览，仍可导出原文件。'
        result.items.append(row)
    return result


def read_text(path):
    with path.open('rb') as f:
        raw = f.read(MAX_TEXT + 1)
    return raw[:MAX_TEXT].decode('utf-8-sig', 'replace') + ('\n〔仅预览前 4 MiB〕' if len(raw) > MAX_TEXT else '')


def cut(source, target, start, end, audio, cancel):
    """Publish a complete, independently playable local extract only on success."""
    binary = ffmpeg()
    if not binary:
        raise RuntimeError('未找到 FFmpeg，请检查安装目录')
    if target.exists():
        raise FileExistsError('目标文件已存在，请使用新的文件名')
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='.wanxiang-') as stage:
        out = Path(stage) / ('audio.mp3' if audio else 'clip.mp4')
        args = clip_args(source, out, start, end, audio)
        with subprocess.Popen([binary, '-abort_on', 'empty_output', *args],
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            while proc.poll() is None:
                if cancel.wait(.15):
                    proc.kill()
                    raise InterruptedError('已取消导出')
            if proc.returncode or not out.exists() or not out.stat().st_size:
                raise ValueError('提取失败，请检查是否含音轨和有效时段' if audio else '截取失败，请检查视频轨和时间范围')
        if cancel.is_set():
            raise InterruptedError('已取消导出')
        if target.exists():
            raise FileExistsError('已有同名文件')
        out.rename(target)
    return target


def ffmpeg():
    base = ffmpeg_dir()
    return str(Path(base) / 'ffmpeg.exe') if base else shutil.which('ffmpeg')


def clip_args(source, dest, start, end, audio=False):
    if start < 0 or end <= start:
        raise ValueError('结束位置必须晚于起点')
    codec = (['-map', '0:a:0', '-vn', '-c:a', 'libmp3lame', '-q:a', '2'] if audio else
             ['-map', '0:V:0', '-map', '0:a:0?', '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2',
              '-c:v', 'libx264', '-preset', 'veryfast', '-threads', '2', '-pix_fmt', 'yuv420p',
              '-c:a', 'aac', '-movflags', '+faststart'])
    return ['-v', 'error', '-nostdin', '-n', '-protocol_whitelist', 'file', '-ss', f'{start/1000:.3f}',
            '-i', str(source), '-t', f'{(end-start)/1000:.3f}', *codec, str(dest)]


def export_copy(source, folder, *, members=()):
    source, folder = Path(source).resolve(strict=True), Path(folder).resolve(strict=True)
    if folder.is_relative_to(source):
        raise ValueError('请选择素材目录以外的位置')
    dest = folder / source.name
    if dest.exists():
        raise FileExistsError('目标位置已有同名文件，请换一个目录')
    with tempfile.TemporaryDirectory(dir=folder, prefix='.wanxiang-') as temp:
        stage = Path(temp) / source.name
        if members:
            stage.mkdir()
            for name in members:
                path = source / name
                if (name.anchor or '..' in name.parts or not path.is_relative_to(source)
                        or path.resolve(strict=True) != path or not path.is_file()):
                    raise ValueError('归档成员位置无效，已中止导出')
                dst = stage / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dst)
        elif source.is_dir():
            def ignore(parent, names):
                return [n for n in names if (Path(parent)/n).is_symlink()
                        or getattr(Path(parent)/n, 'is_junction', lambda: False)()
                        or not (Path(parent)/n).resolve().is_relative_to(source)]
            shutil.copytree(source, stage, ignore=ignore)
        else:
            shutil.copy2(source, stage)
        if dest.exists():
            raise FileExistsError('同名文件已存在')
        stage.rename(dest)
    return dest


def _frame(path, edge):
    from PySide6.QtGui import QImage
    exe = ffmpeg()
    if not exe:
        return QImage()
    args = [exe, '-nostdin', '-v', 'error', '-protocol_whitelist', 'file', '-threads', '1', '-i', str(path),
            '-frames:v', '1', '-vf', f'scale={edge}:{edge}:force_original_aspect_ratio=decrease',
            '-f', 'image2pipe', '-vcodec', 'mjpeg', '-']
    out = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12,
                         creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return QImage.fromData(out.stdout)


def picture(path, edge=384):
    """Run off the UI thread. Return a bounded QImage, never a QPixmap."""
    from PySide6.QtCore import QSize, Qt
    from PySide6.QtGui import QImageReader, QImage
    if not path:
        return QImage()
    path = Path(path)
    if path.is_dir() or path.name.lower() == 'index.html':
        home = path if path.is_dir() else path.parent
        assets = home / 'article-assets'
        files = _listed(assets.resolve() if assets.is_dir() and assets.resolve().is_relative_to(home.resolve()) else home.resolve())
        path = next((p for p in files if kind_of(p) == '图文'), next((p for p in files if kind_of(p) == '视频'), None))
    if not path or kind_of(path) not in ('图文', '视频'):
        return QImage()
    if kind_of(path) == '图文':
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        size = reader.size()
        if size.isValid():
            if size.width() * size.height() > 100_000_000:
                return QImage()
            if max(size.width(), size.height()) > edge:
                reader.setScaledSize(size.scaled(QSize(edge, edge), Qt.KeepAspectRatio))
        image = reader.read()
        if not image.isNull():
            return image.scaled(edge, edge, Qt.KeepAspectRatio, Qt.SmoothTransformation) if max(image.width(), image.height()) > edge else image
    return _frame(path, edge) if path.is_file() else QImage()
