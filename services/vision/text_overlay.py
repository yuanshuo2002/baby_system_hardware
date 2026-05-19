from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


@dataclass(frozen=True)
class TextOverlayCacheKey:
    text: str
    frame_width: int
    frame_height: int
    x: int
    y: int
    font_size: int
    color: tuple[int, int, int]
    max_lines: int


class CachedTextOverlayRenderer:
    """Render recognition text once per change and reuse the raster overlay per frame."""

    def __init__(self, font_path: str | None = None, font_size: int = 40, max_lines: int = 3):
        self.font_path = font_path or resolve_cjk_font_path()
        self.font_size = int(font_size)
        self.max_lines = int(max_lines)
        self._font_cache: dict[int, Any] = {}
        self._cache_key: TextOverlayCacheKey | None = None
        self._cached_rgb: np.ndarray | None = None
        self._cached_alpha: np.ndarray | None = None
        self._cached_bounds: tuple[int, int, int, int] | None = None

    def draw_text(
        self,
        frame: np.ndarray,
        text: str,
        position: tuple[int, int] = (10, 10),
        font_size: int | None = None,
        color: tuple[int, int, int] = (0, 255, 255),
    ) -> np.ndarray:
        if frame is None or not text:
            return frame
        height, width = frame.shape[:2]
        size = int(font_size or self.font_size)
        key = TextOverlayCacheKey(str(text), width, height, int(position[0]), int(position[1]), size, color, self.max_lines)
        if key != self._cache_key:
            self._rebuild_overlay(key)
        if self._cached_rgb is None or self._cached_alpha is None or self._cached_bounds is None:
            return frame

        left, top, right, bottom = self._cached_bounds
        if right <= left or bottom <= top:
            return frame

        roi = frame[top:bottom, left:right]
        alpha = self._cached_alpha
        blended = roi.astype(np.float32) * (1.0 - alpha) + self._cached_rgb.astype(np.float32) * alpha
        roi[:] = blended.astype(np.uint8)
        return frame

    def _font(self, font_size: int):
        cached = self._font_cache.get(font_size)
        if cached is not None:
            return cached
        try:
            font = ImageFont.truetype(self.font_path, font_size)
        except Exception:
            fallback_path = resolve_cjk_font_path()
            try:
                font = ImageFont.truetype(fallback_path, font_size)
            except Exception:
                font = ImageFont.load_default()
        self._font_cache[font_size] = font
        return font

    def _rebuild_overlay(self, key: TextOverlayCacheKey):
        self._cache_key = key
        self._cached_rgb = None
        self._cached_alpha = None
        self._cached_bounds = None

        overlay = Image.new("RGBA", (key.frame_width, key.frame_height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        font = self._font(key.font_size)
        max_width = max(1, key.frame_width - key.x - 10)
        lines = self._wrap_lines(draw, font, key.text, max_width)[: key.max_lines]
        if not lines:
            return

        # Keep the historical overlay color behavior from the old PIL renderer.
        rgb = (key.color[0], key.color[1], key.color[2], 255)
        for index, line in enumerate(lines):
            y_pos = key.y + index * (key.font_size + 6)
            draw.text((key.x, y_pos), line, font=font, fill=rgb)

        bbox = overlay.getbbox()
        if not bbox:
            return
        left, top, right, bottom = bbox
        arr = np.asarray(overlay.crop(bbox), dtype=np.uint8)
        rgb_roi = cv2.cvtColor(arr[:, :, :3], cv2.COLOR_RGB2BGR)
        alpha = (arr[:, :, 3:4].astype(np.float32) / 255.0)
        self._cached_rgb = rgb_roi
        self._cached_alpha = alpha
        self._cached_bounds = (left, top, right, bottom)

    def _wrap_lines(self, draw: ImageDraw.ImageDraw, font, text: str, max_width: int) -> list[str]:
        lines: list[str] = []
        for paragraph in str(text).splitlines():
            current_line = ""
            for ch in paragraph:
                test_line = current_line + ch
                bbox = draw.textbbox((0, 0), test_line, font=font)
                width = bbox[2] - bbox[0]
                if width <= max_width:
                    current_line = test_line
                    continue
                if current_line:
                    lines.append(current_line)
                current_line = ch
            if current_line:
                lines.append(current_line)
        return lines


def resolve_cjk_font_path() -> str:
    """Find a font that can render Chinese text on Linux/Windows."""

    env_path = os.getenv("BABY_CJK_FONT_PATH", "").strip()
    candidates = [
        env_path,
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/arphic/uming.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "simhei.ttf",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return "simhei.ttf"
