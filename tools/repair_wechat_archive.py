"""Create a compatible sibling of a 2.9+ WeChat archive without changing the source."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ms_vendor.platform_adapters.wechat_video import prepare_video


def repair(source):
    root = Path(source).resolve(strict=True)
    if root.name == "index.html" and root.is_file():
        root = root.parent
    target = root.with_name(root.name + "-兼容播放")
    if target.exists():
        raise FileExistsError(f"已存在 {target.name}，未覆盖")
    manifest = json.loads((root / "manifest.json").read_text("utf8"))
    videos = [record for record in manifest["assets"] if record.get("type") == "video" and record.get("path")]
    if not videos:
        raise ValueError("未找到归档中的视频")
    html = (root / "index.html").read_text("utf8")
    markdown = (root / "article.md").read_text("utf8")
    with TemporaryDirectory(dir=root.parent, prefix=".wx-repair-") as temp:
        out = Path(temp) / "article"
        out.mkdir()
        for p in root.rglob("*"):
            if p.is_symlink() or p.is_junction():
                raise ValueError("归档包含链接，请使用原始离线包")
            dest = out / p.relative_to(root)
            if p.is_dir():
                dest.mkdir(exist_ok=True, parents=True)
            elif p.is_file() and p.name != "manifest.json":
                dest.parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(p, dest)
        for item in videos:
            old = (out / item["path"]).resolve(strict=True)
            if old.parent != (out / "article-assets").resolve() or not old.is_file():
                raise ValueError("归档中的视频路径无效")
            new, operation = prepare_video(old, old.suffix.lower())
            if new != old:
                final = old.with_suffix(".mp4")
                if old != final:
                    if final.exists():
                        raise FileExistsError(final.name)
                    old.unlink()
                    relative = final.relative_to(out).as_posix()
                    html = html.replace(item["path"], relative)
                    markdown = markdown.replace(item["path"], relative)
                    item["path"] = relative
                new.replace(final)
                item.update(bytes=final.stat().st_size, playback=operation)
        (out / "index.html").write_text(html, encoding="utf8")
        (out / "article.md").write_text(markdown, encoding="utf8")
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf8")
        out.rename(target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("article", type=Path, help="公众号离线包目录或 index.html 文件")
    print(repair(parser.parse_args().article))
