"""Exercise the packaged offline reader against a local article without copying it into the repo.

Pass only an APK from a trusted build. Runs on CPython 3.13, not on Android.
Creates a transient ZIP with the same entry layout as the Android download bridge.
No URLs, article prose, source paths or media bytes appear in the report.
"""
from collections import Counter
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from imageio_ffmpeg import get_ffmpeg_exe


def check(reader, folder, scratch, ffmpeg):
    archive = scratch / "sample.zip"
    with ZipFile(archive, "w", allowZip64=True) as bundle:
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(folder):
                continue
            with path.open("rb") as src, bundle.open(path.relative_to(folder).as_posix(), "w", force_zip64=True) as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
        entries = bundle.infolist()
    with archive.open("rb") as f:
        book = json.loads(reader.catalog(f.fileno()))
        if not book["article"]:
            raise ValueError("Not an offline article")
        rows = book["rows"]
        types = Counter(item["kind"] for item in rows)
        video_ids = {row["id"] for row in rows if row["kind"] == "video"}
        expected = {i for i, item in enumerate(entries) if item.filename.lower().endswith(".mp4")}
        if not expected or not expected <= video_ids:
            raise ValueError("Not all MP4 files were indexed")
        lengths = []
        for row in rows:
            if row["kind"] != "video":
                continue
            target = scratch / "check.mp4"
            remaining = row["size"]
            f.seek(row["offset"])
            with target.open("wb") as out:
                while remaining:
                    data = f.read(min(remaining, 1 << 20))
                    if not data:
                        raise ValueError("Incomplete video slice")
                    out.write(data)
                    remaining -= len(data)
            with (folder / entries[row["id"]].filename).open("rb") as original, target.open("rb") as video:
                if hashlib.file_digest(original, "sha256").digest() != hashlib.file_digest(video, "sha256").digest():
                    raise ValueError("Archive slice digest mismatch")
            subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-xerror", "-protocol_whitelist", "file",
                            "-threads", "2", "-i", str(target), "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"],
                           check=True, timeout=180)
            lengths.append(row["size"])
    return dict(rows=types, video_bytes=lengths, hash_matches=len(lengths), decoded_both=len(lengths),
                missing=sum(row.get("text") == "此素材未保存在离线包内" for row in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("articles", type=Path, nargs="+")
    args = parser.parse_args()
    with TemporaryDirectory() as home:
        scratch = Path(home)
        module = scratch / "app.imy"
        with ZipFile(args.apk) as apk:
            module.write_bytes(apk.read("assets/chaquopy/app.imy"))
        sys.path.insert(0, str(module))
        import local_reader
        if not local_reader.__file__.startswith(str(module)):
            raise RuntimeError("Reader was not loaded from APK")
        for item in args.articles:
            result = check(local_reader, item.resolve(strict=True), scratch, get_ffmpeg_exe())
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
