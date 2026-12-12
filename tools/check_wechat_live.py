"""Download a public article into a disposable workspace and verify the resulting archive."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def verify(url, root):
    from app.config import Settings
    from app.local_media import catalog
    from app.material_studio.bridge import parse_material
    from app.material_studio.download import Transfer, download_bundle
    from ms_vendor.platform_adapters.wechat import WechatAdapter
    from tools.check_wechat_playback import check

    if not WechatAdapter().can_handle(url):
        raise ValueError("请提供公众号文章链接")
    start = time.monotonic()
    settings = Settings(connections=8)
    video, _ = parse_material(url, settings=settings)
    with Transfer(settings, root / "parts", lambda: False, lambda *_: None, lambda *_: None) as ctx:
        folder = download_bundle(video.info, video.options[0], root / "output", ctx).resolve(strict=True)
    elapsed = round(time.monotonic() - start, 2)
    manifest = json.loads((folder / "manifest.json").read_text("utf8"))
    html = (folder / "index.html").read_text("utf8")
    markdown = (folder / "article.md").read_text("utf8")
    body = BeautifulSoup(html, "html.parser")
    files = {a["path"]: a["bytes"] for a in manifest["assets"] if a.get("path")}
    refs = {tag[attr] for attr in ("src", "poster") for tag in body.select(f"[{attr}]")}
    print(json.dumps({
        "seconds": elapsed, "complete": manifest["complete"], "missing": len(manifest["missing"]),
        "files": len(files), "bytes": sum(files.values()), "posters": len(body.select("video[poster]")),
        "items": Counter(i.kind for i in catalog(folder).items),
        "transfer": Counter(a["status"] for a in manifest["assets"]),
    }, ensure_ascii=False), flush=True)
    if not manifest["complete"] or set(files) != refs or "__WX_" in html + markdown:
        raise RuntimeError("清单、页面引用或归档完整性检查失败")
    for name, size in files.items():
        path = (folder / name).resolve(strict=True)
        if not path.is_relative_to(folder) or path.stat().st_size != size or name not in markdown:
            raise RuntimeError("本地文件、大小或 Markdown 引用检查失败")
    if body.find("video") and not check(folder):
        raise RuntimeError("本地视频没有可显示的画面")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("urls", nargs="+")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="wanxiang-live-") as directory:
        # Run independently of any existing application profile.
        os.environ["APPDATA"] = directory
        for article in args.urls:
            verify(article, Path(directory))
