"""Filesystem and download helpers shared by platform adapters."""

from __future__ import annotations

import mimetypes
import re
from pathlib import Path
from urllib.parse import urlparse


INVALID_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def safe_filename(value: str, fallback: str = "download", limit: int = 88) -> str:
    normalized = INVALID_FILENAME.sub("_", value or "")
    normalized = re.sub(r"\s+", " ", normalized).strip(" .")
    name = (normalized or fallback)[:limit].rstrip(" .")
    if re.fullmatch(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", name.split(".")[0]):
        return "_" + name
    return name


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path

    counter = 1
    while True:
        candidate = path.with_name(f"{path.stem}_{counter}{path.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def guess_extension(
    url: str,
    content_type: str | None = None,
    fallback: str = ".bin",
) -> str:
    media_type = (content_type or "").split(";", 1)[0].strip().lower()
    extension = mimetypes.guess_extension(media_type) if media_type else None
    if extension:
        return ".jpg" if extension in {".jpe", ".jpeg"} else extension

    path_suffix = Path(urlparse(url).path).suffix.lower()
    if re.fullmatch(r"\.[a-z0-9]{2,5}", path_suffix):
        return ".jpg" if path_suffix in {".jpe", ".jpeg"} else path_suffix
    return fallback


def platform_output_dir(output_root: Path, folder_name: str) -> Path:
    target = output_root.expanduser() / safe_filename(folder_name, "downloads")
    target.mkdir(parents=True, exist_ok=True)
    return target

