"""Local image watermark detection and cleanup helpers."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

try:                       # 桌面端有 opencv；Android（Chaquopy）上没有，降级成「只存原图」
    import cv2
except Exception:          # noqa: BLE001
    cv2 = None
try:
    import numpy as np
except Exception:          # noqa: BLE001
    np = None
from PIL import Image, ImageOps


@dataclass(frozen=True)
class WatermarkDetection:
    found: bool
    mask: np.ndarray
    component_count: int
    mask_area: int


def open_image_bytes(content: bytes) -> Image.Image:
    """Open image bytes and normalize EXIF orientation."""

    image = Image.open(BytesIO(content))
    return ImageOps.exif_transpose(image)


def detect_douyin_watermark(image: Image.Image) -> WatermarkDetection:
    """Detect a lower-center Douyin image watermark and build a repair mask."""

    if np is None or cv2 is None:
        raise RuntimeError('本地去水印需要 opencv-python 与 numpy；当前环境没有，已跳过')
    rgb = np.array(image.convert("RGB"))
    height, width = rgb.shape[:2]
    full_mask = np.zeros((height, width), dtype=np.uint8)

    if width < 320 or height < 320:
        return WatermarkDetection(False, full_mask, 0, 0)

    x1 = int(width * 0.22)
    x2 = int(width * 0.82)
    y1 = int(height * 0.76)
    y2 = int(height * 0.985)

    roi = rgb[y1:y2, x1:x2]
    hsv = cv2.cvtColor(roi, cv2.COLOR_RGB2HSV)
    gray = cv2.cvtColor(roi, cv2.COLOR_RGB2GRAY)

    bright_low_sat = cv2.inRange(hsv, np.array([0, 0, 178]), np.array([179, 115, 255]))
    edges = cv2.Canny(gray, 35, 120)
    edge_band = cv2.dilate(edges, np.ones((3, 3), dtype=np.uint8), iterations=1)
    candidates = cv2.bitwise_and(bright_low_sat, edge_band)

    component_count, labels, stats, centroids = cv2.connectedComponentsWithStats(candidates, 8)
    filtered = np.zeros_like(candidates)
    kept = 0
    xs: list[int] = []
    total_area = 0
    digit_like = 0
    lower_area = 0

    roi_height, roi_width = candidates.shape[:2]
    for component_id in range(1, component_count):
        left, top, comp_width, comp_height, area = stats[component_id]
        if area < 8 or area > 1800:
            continue
        if comp_width < 3 or comp_height < 5:
            continue
        if comp_width > roi_width * 0.22 or comp_height > roi_height * 0.62:
            continue
        if top < roi_height * 0.18:
            continue

        cx, cy = centroids[component_id]
        if not (roi_width * 0.08 <= cx <= roi_width * 0.92 and cy >= roi_height * 0.28):
            continue

        if (
            roi_width * 0.24 <= cx <= roi_width * 0.86
            and roi_height * 0.65 <= cy <= roi_height * 0.9
            and 15 <= comp_width <= 45
            and 35 <= comp_height <= 82
            and 120 <= area <= 650
        ):
            digit_like += 1
        if cy >= roi_height * 0.58:
            lower_area += int(area)

        filtered[labels == component_id] = 255
        kept += 1
        total_area += int(area)
        xs.extend([int(left), int(left + comp_width)])

    horizontal_span = (max(xs) - min(xs)) if xs else 0
    horizontal_ratio = horizontal_span / max(roi_width, 1)
    digit_signature = digit_like >= 3 and total_area >= 1500 and horizontal_ratio >= 0.25
    band_signature = kept >= 10 and total_area >= 1500 and lower_area >= 1200 and horizontal_ratio >= 0.45
    found = (digit_signature or band_signature) and total_area <= 50000
    if not found:
        return WatermarkDetection(False, full_mask, kept, total_area)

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

    rgb = np.array(image.convert("RGB"))
    repaired = cv2.inpaint(rgb, detection.mask, 5, cv2.INPAINT_TELEA)
    return Image.fromarray(repaired), True


def save_image_as_jpeg(
    content: bytes,
    output_path: str | Path,
    remove_watermark: bool = True,
    quality: int = 95,
) -> tuple[int, int]:
    """Save downloaded image bytes as JPEG, optionally cleaning a detected watermark."""

    image = open_image_bytes(content)
    if remove_watermark:
        try:
            image, _ = remove_douyin_wallpaper_watermark(image)
        except RuntimeError:
            pass          # 没装 opencv 的环境：保留原图，不影响保存

    image = image.convert("RGB")
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path, "JPEG", quality=quality, optimize=True)
    return image.size
