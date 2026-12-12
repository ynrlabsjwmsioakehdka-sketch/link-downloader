"""Local image watermark detection and cleanup helpers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

# Imported only by the shared image-repair worker.
cv2.setNumThreads(1)


@dataclass(frozen=True)
class WatermarkDetection:
    found: bool
    mask: np.ndarray
    component_count: int
    mask_area: int


def detect_douyin_watermark(image: Image.Image) -> WatermarkDetection:
    """Detect a lower-center Douyin image watermark and build a repair mask."""

    width, height = image.size
    full_mask = np.zeros((height, width), dtype=np.uint8)

    if width < 320 or height < 320:
        return WatermarkDetection(False, full_mask, 0, 0)

    x1 = int(width * 0.22)
    x2 = int(width * 0.82)
    y1 = int(height * 0.76)
    y2 = int(height * 0.985)

    roi = np.asarray(image.crop((x1, y1, x2, y2)).convert("RGB"))
    hsv = cv2.cvtColor(roi, cv2.COLOR_RGB2HSV)
    gray = cv2.cvtColor(roi, cv2.COLOR_RGB2GRAY)

    bright_low_sat = cv2.inRange(hsv, np.array([0, 0, 178]), np.array([179, 115, 255]))
    edges = cv2.Canny(gray, 35, 120)
    edge_band = cv2.dilate(edges, np.ones((3, 3), dtype=np.uint8), iterations=1)
    candidates = cv2.bitwise_and(bright_low_sat, edge_band)

    _, labels, stats, centroids = cv2.connectedComponentsWithStats(candidates, 8)
    roi_height, roi_width = candidates.shape
    # One pass over the component table, then a vectorized label lookup.
    # Avoid rescanning an entire image for each component on textured images.
    left, top, w, h, area = stats.T
    cx, cy = centroids.T
    valid = ((area >= 8) & (area <= 1800)
             & (w >= 3) & (w <= roi_width * 0.22)
             & (h >= 5) & (h <= roi_height * 0.62) & (top >= roi_height * 0.18)
             & (cx >= roi_width * 0.08) & (cx <= roi_width * 0.92) & (cy >= roi_height * 0.28))
    valid[0] = False  # Background.
    digit_like = np.count_nonzero(valid
                                  & (cx >= roi_width * 0.24) & (cx <= roi_width * 0.86)
                                  & (cy >= roi_height * 0.65) & (cy <= roi_height * 0.9)
                                  & (w >= 15) & (w <= 45) & (h >= 35) & (h <= 82)
                                  & (area >= 120) & (area <= 650))
    kept = int(np.count_nonzero(valid))
    total_area = int(area[valid].sum())
    lower_area = int(area[valid & (cy >= roi_height * 0.58)].sum())
    horizontal_span = int((left + w)[valid].max() - left[valid].min()) if kept else 0
    horizontal_ratio = horizontal_span / max(roi_width, 1)
    digit_signature = digit_like >= 3 and total_area >= 1500 and horizontal_ratio >= 0.25
    band_signature = kept >= 10 and total_area >= 1500 and lower_area >= 1200 and horizontal_ratio >= 0.45
    found = digit_signature and band_signature and total_area <= 50000
    if not found:
        return WatermarkDetection(False, full_mask, kept, total_area)

    filtered = valid[labels].astype(np.uint8) * 255
    close_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 3))
    filtered = cv2.morphologyEx(filtered, cv2.MORPH_CLOSE, close_kernel, iterations=1)
    dilate_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    repair_mask = cv2.dilate(filtered, dilate_kernel, iterations=2)

    full_mask[y1:y2, x1:x2] = repair_mask
    return WatermarkDetection(True, full_mask, kept, int(np.count_nonzero(repair_mask)))


def remove_douyin_wallpaper_watermark(image: Image.Image) -> tuple[Image.Image, bool]:
    """Inpaint the detected lower-center Douyin watermark only when present."""

    detection = detect_douyin_watermark(image)
    if not detection.found:
        return image.convert("RGB"), False

    x, y, width, height = cv2.boundingRect(detection.mask)
    left, top = max(0, x - 12), max(0, y - 12)
    right = min(image.width, x + width + 12)
    bottom = min(image.height, y + height + 12)
    result = image.convert("RGB")
    roi = np.asarray(result.crop((left, top, right, bottom)))
    mask = detection.mask[top:bottom, left:right]
    repaired = cv2.inpaint(roi, mask, 5, cv2.INPAINT_TELEA)
    result.paste(Image.fromarray(repaired), (left, top))
    return result, True


def repair_fallback(path: Path, stage: Path) -> bool:
    """Keep the original unchanged. Emit a separate, lossless copy only on detection."""
    with Image.open(path) as source:
        width, height = source.size
        if min(width, height) < 320 or getattr(source, "is_animated", False):
            return False
        if width * height > 16_000_000:
            raise ValueError("图片分辨率过高")
        image = ImageOps.exif_transpose(source)
        repaired, changed = remove_douyin_wallpaper_watermark(image)
        if not changed:
            return False
        repaired.save(stage, "PNG")
        return True
