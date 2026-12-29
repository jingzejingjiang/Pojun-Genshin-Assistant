"""Low-overhead pixel probes, inverse alpha unblending, and ONNX runtime guardrails."""

from __future__ import annotations

import colorsys
import threading
import time
from dataclasses import dataclass
from typing import Callable, TypeVar

from PIL import Image

from .plugin import RelativeRect

T = TypeVar("T")

RECOMMENDED_ONNX_OPSET = 21
FIXED_OCR_WIDTH_BUCKETS = (128, 256, 384, 512, 640)


def bucket_ocr_width(raw_width: int) -> int:
    for bucket in FIXED_OCR_WIDTH_BUCKETS:
        if raw_width <= bucket:
            return bucket
    return FIXED_OCR_WIDTH_BUCKETS[-1]


def unblend_alpha_rgb(
    observed_rgb: tuple[int, int, int],
    bg_rgb: tuple[int, int, int],
    alpha: float,
    eps: float = 0.05,
) -> tuple[int, int, int]:
    a = max(eps, min(1.0, alpha))
    inv_a = 1.0 - a
    out = []
    for c, b in zip(observed_rgb, bg_rgb):
        val = (c - inv_a * b) / a
        out.append(max(0, min(255, int(round(val)))))
    return (out[0], out[1], out[2])


def crop_relative(img: Image.Image, rect: RelativeRect) -> Image.Image:
    w, h = img.size
    return img.crop(rect.to_pixels(w, h))


def bright_pixel_ratio(
    crop: Image.Image,
    min_value: float = 0.80,
    max_saturation: float = 0.35,
    stride: int = 2,
) -> float:
    w, h = crop.size
    if w <= 0 or h <= 0:
        return 0.0
    rgb = crop.convert("RGB")
    px = rgb.load()
    hits = 0
    total = 0
    for y in range(0, h, max(1, stride)):
        for x in range(0, w, max(1, stride)):
            r, g, b = px[x, y]
            _, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            total += 1
            if v >= min_value and s <= max_saturation:
                hits += 1
    return (hits / total) if total else 0.0


def colored_glow_ratio(
    crop: Image.Image,
    min_saturation: float = 0.45,
    min_value: float = 0.65,
    stride: int = 2,
) -> float:
    w, h = crop.size
    if w <= 0 or h <= 0:
        return 0.0
    rgb = crop.convert("RGB")
    px = rgb.load()
    hits = 0
    total = 0
    for y in range(0, h, max(1, stride)):
        for x in range(0, w, max(1, stride)):
            r, g, b = px[x, y]
            _, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            total += 1
            if s >= min_saturation and v >= min_value:
                hits += 1
    return (hits / total) if total else 0.0


@dataclass
class InferenceGuardStats:
    provider: str = "cpu"
    consecutive_slow_calls: int = 0
    downgraded_to_cpu: bool = False
    last_latency_ms: float = 0.0


class SerializedInferenceGuard:
    def __init__(
        self,
        initial_provider: str = "cpu",
        slow_threshold_ms: float = 120.0,
        max_slow_streak: int = 2,
    ) -> None:
        self._lock = threading.Lock()
        self.slow_threshold_ms = slow_threshold_ms
        self.max_slow_streak = max_slow_streak
        self.stats = InferenceGuardStats(provider=initial_provider)

    def run(
        self,
        gpu_fn: Callable[[], T] | None,
        cpu_fn: Callable[[], T],
    ) -> T:
        use_gpu = (
            gpu_fn is not None
            and self.stats.provider != "cpu"
            and not self.stats.downgraded_to_cpu
        )
        t0 = time.perf_counter()
        if use_gpu:
            with self._lock:
                try:
                    result = gpu_fn()
                except Exception:
                    self.stats.downgraded_to_cpu = True
                    self.stats.provider = "cpu"
                    result = cpu_fn()
        else:
            result = cpu_fn()

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.stats.last_latency_ms = elapsed_ms

        if use_gpu and not self.stats.downgraded_to_cpu:
            if elapsed_ms > self.slow_threshold_ms:
                self.stats.consecutive_slow_calls += 1
                if self.stats.consecutive_slow_calls >= self.max_slow_streak:
                    self.stats.downgraded_to_cpu = True
                    self.stats.provider = "cpu"
            else:
                self.stats.consecutive_slow_calls = 0

        return result
