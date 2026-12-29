"""Event-Gated Card-Selection ROI & Lightweight OCR Bridge (v0.4.0).

Designed for the Nightreign-style Imaginarium Theater lookup:
- Never runs continuously during combat (0 FPS overhead in combat).
- Only fires once when `NonCombatEventGate` settles on a card-selection screen.
- Extracts 2/3/4 card title strips at canonical 1920x1080 coordinates (auto-scaled
  for 1280x720 fallback), applies static width bucketing, and runs whichever
  lightweight local OCR backend is available (`rapidocr_onnxruntime` -> custom
  callable -> graceful empty fallback so the system never crashes).
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable

from PIL import Image

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int


THEATER_3CARD_TITLE_RECTS_1080P: tuple[Rect, ...] = (
    Rect(290, 295, 360, 72),
    Rect(780, 295, 360, 72),
    Rect(1270, 295, 360, 72),
)

THEATER_4CARD_TITLE_RECTS_1080P: tuple[Rect, ...] = (
    Rect(185, 295, 330, 72),
    Rect(585, 295, 330, 72),
    Rect(995, 295, 330, 72),
    Rect(1395, 295, 330, 72),
)

OCR_WIDTH_BUCKETS = (128, 256, 384, 512)


def bucket_ocr_crop(img: Image.Image, target_height: int = 48) -> Image.Image:
    """Resize crop to fixed height and pad right to the nearest static width bucket."""
    w, h = img.size
    if h <= 0 or w <= 0:
        return Image.new("RGB", (OCR_WIDTH_BUCKETS[0], target_height), (20, 20, 24))
    new_w = max(16, int(round(w * (target_height / h))))
    resized = img.convert("RGB").resize((new_w, target_height), Image.Resampling.BILINEAR)
    bucket_w = next((b for b in OCR_WIDTH_BUCKETS if b >= new_w), OCR_WIDTH_BUCKETS[-1])
    if new_w > bucket_w:
        resized = resized.resize((bucket_w, target_height), Image.Resampling.BILINEAR)
        return resized
    canvas = Image.new("RGB", (bucket_w, target_height), (20, 20, 24))
    canvas.paste(resized, (0, 0))
    return canvas


def _scale_rect(rect: Rect, width: int, height: int) -> tuple[int, int, int, int]:
    sx = width / 1920.0
    sy = height / 1080.0
    x1 = max(0, int(round(rect.x * sx)))
    y1 = max(0, int(round(rect.y * sy)))
    x2 = min(width, int(round((rect.x + rect.w) * sx)))
    y2 = min(height, int(round((rect.y + rect.h) * sy)))
    return (x1, y1, max(x1 + 1, x2), max(y1 + 1, y2))


def detect_card_screen_heuristic(rgb_image: Image.Image) -> bool:
    """Fast pure-CPU heuristic detecting whether a frame looks like a Theater card-select screen.

    Requires BOTH:
    1. A darker top header bar than the middle card band (typical Theater card-selection overlay).
    2. Distinct brighter vertical card columns separated by darker inter-card gutters,
       filtering out uniform prep/star-rating or dark-fade frames.
    """
    w, h = rgb_image.size
    if w < 640 or h < 360:
        return False
    small = rgb_image.resize((96, 54), Image.Resampling.BILINEAR)
    px = small.load()

    def _luma(x: int, y: int) -> float:
        r, g, b = px[x, y]
        return 0.299 * r + 0.587 * g + 0.114 * b

    top_luma = [_luma(x, y) for y in range(2, 6) for x in range(16, 80, 2)]
    avg_top = sum(top_luma) / max(1, len(top_luma))

    card_cols = (range(16, 32, 2), range(41, 57, 2), range(65, 81, 2))
    card_luma = [_luma(x, y) for y in range(16, 38, 2) for col in card_cols for x in col]
    avg_cards = sum(card_luma) / max(1, len(card_luma))

    gutter_cols = (range(34, 38), range(59, 63))
    gutter_luma = [_luma(x, y) for y in range(16, 38, 2) for col in gutter_cols for x in col]
    avg_gutters = sum(gutter_luma) / max(1, len(gutter_luma))

    return (
        (avg_top < 95.0)
        and (avg_cards > avg_top + 18.0)
        and (avg_cards > avg_gutters + 15.0)
    )


@dataclass
class CardOcrResult:
    texts: list[str] = field(default_factory=list)
    backend: str = "none"
    card_count: int = 0


class LightweightCardOcr:
    """Pluggable card-title OCR wrapper (auto-uses rapidocr_onnxruntime lazily if installed)."""

    def __init__(self, ocr_fn: Callable[[Image.Image], str] | None = None, *, lazy: bool = True) -> None:
        self._custom_fn = ocr_fn
        self._load_lock = threading.Lock()
        self._rapid = None
        self._init_attempted = False
        self._init_error: str | None = None
        self.backend_name = "custom" if ocr_fn is not None else "none"
        if ocr_fn is None and not lazy:
            self._ensure_rapid()

    def _ensure_rapid(self) -> None:
        # The first frame can arrive while startup is loading the ONNX session.
        # Do not expose a half-initialized recognizer as an OCR miss.
        if self._rapid is None:
            with self._load_lock:
                self._load_rapid()

    def _load_rapid(self) -> None:
        if (
            self._custom_fn is not None
            or self._rapid is not None
            or self._init_attempted
            or self._init_error is not None
        ):
            return
        self._init_attempted = True
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            self._rapid = RapidOCR(
                # This detector only sees 48px-high title strips. The default
                # 736px short side inflates a 512px strip to 7840px wide.
                det_limit_type="min",
                det_limit_side_len=96,
                det_use_cuda=False,
                cls_use_cuda=False,
                rec_use_cuda=False,
                intra_op_num_threads=1,
                inter_op_num_threads=1,
                use_cls=False,
            )
            self._init_error = None
            self.backend_name = "rapidocr_onnxruntime"
        except Exception as exc:
            self._rapid = None
            self._init_error = repr(exc)
            self.backend_name = "none"
            logger.warning("Failed to initialize rapidocr_onnxruntime: %s", self._init_error)

    def is_loaded(self) -> bool:
        return self._rapid is not None

    def release(self) -> bool:
        """Release RapidOCR ONNXRuntime sessions to free memory when idle."""
        with self._load_lock:
            return self._release_rapid()

    def _release_rapid(self) -> bool:
        if self._rapid is None:
            return False
        self._rapid = None
        self._init_attempted = False
        self._init_error = None
        self.backend_name = "custom" if self._custom_fn is not None else "none"
        import gc

        gc.collect()
        return True

    def read_crop(self, crop: Image.Image) -> str:
        bucketed = bucket_ocr_crop(crop)
        if self._custom_fn is not None:
            return (self._custom_fn(bucketed) or "").strip()
        self._ensure_rapid()
        if self._rapid is not None:
            try:
                import re
                import numpy as np  # type: ignore

                # Horizontal game UI titles never need 180-deg angle classification -> faster CPU inference
                res, _ = self._rapid(np.array(bucketed), use_det=True, use_cls=False, use_rec=True)
                if not res:
                    return ""
                raw = " ".join(str(item[1]).strip() for item in res if len(item) >= 2).strip()
                cleaned = re.sub(r"[★☆✦✧•·]+", "", raw).strip()
                return cleaned
            except Exception:
                return ""
        return ""

    def read_event_cards(
        self,
        rgb_image: Image.Image,
        *,
        num_cards: int = 3,
    ) -> CardOcrResult:
        rects = (
            THEATER_4CARD_TITLE_RECTS_1080P
            if num_cards == 4
            else THEATER_3CARD_TITLE_RECTS_1080P[: max(2, min(3, num_cards))]
        )
        w, h = rgb_image.size
        texts: list[str] = []
        for rect in rects:
            box = _scale_rect(rect, w, h)
            crop = rgb_image.crop(box)
            texts.append(self.read_crop(crop))
        return CardOcrResult(
            texts=texts,
            backend=self.backend_name,
            card_count=len(rects),
        )
