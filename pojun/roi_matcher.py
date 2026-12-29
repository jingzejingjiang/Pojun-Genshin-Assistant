"""Layer-1 Native-Resolution (>=720p) ROI Extractor & Portrait/HUD Matcher.

Unlike Layer 0 (`fast_vision.py`, 160x90 @ 0.39ms for scene gating), Layer 1 operates on
uncompressed native >=720p crops so fine details (character faces, skill CD icons, Boss HP
bars) are never lost to downscaling:
- Extracts tight inner-face portrait patches for right-side party slots 1..4 (ok-ww style).
- Scans 1-pixel horizontal strip across the top Boss HP/shield bar (BetterGI #3977 style).
- Matches portraits against a local template bank (`models/portrait_bank/*.png` or `.json`)
  using normalized grayscale correlation so character recognition works immediately offline.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
from typing import Any

from PIL import Image

from .fast_vision import NormalizedBox


# Tight inner portrait boxes for 16:9 Genshin Impact right-side 4-slot party rail
# (excludes outer frame & background bleed, inspired by ok-ww tight inner-symbol cropping).
PARTY_PORTRAIT_BOXES: tuple[NormalizedBox, ...] = (
    NormalizedBox(0.925, 0.245, 0.972, 0.322),
    NormalizedBox(0.925, 0.345, 0.972, 0.422),
    NormalizedBox(0.925, 0.445, 0.972, 0.522),
    NormalizedBox(0.925, 0.545, 0.972, 0.622),
)

BOSS_HP_BAR_BOX = NormalizedBox(0.32, 0.048, 0.68, 0.062)
SKILL_E_CD_BOX = NormalizedBox(0.835, 0.835, 0.885, 0.915)
SKILL_Q_CD_BOX = NormalizedBox(0.905, 0.805, 0.965, 0.925)


@dataclass
class PortraitMatch:
    slot: int
    character: str
    score: float


@dataclass
class Layer1HudDetails:
    resolution: tuple[int, int]
    quality_ok: bool
    sharpness_score: float
    boss_hp_ratio: float | None
    party_matches: list[PortraitMatch]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_sharpness(img: Image.Image) -> float:
    """Fast gradient-energy sharpness metric on center crop to reject motion-blur frames."""
    w, h = img.size
    crop = img.crop((int(w * 0.2), int(h * 0.2), int(w * 0.8), int(h * 0.8))).convert("L")
    sample = crop.resize((160, 90), Image.Resampling.BILINEAR)
    data = sample.tobytes()
    sw, sh = sample.size
    energy = 0.0
    count = 0
    for y in range(1, sh - 1):
        row = y * sw
        for x in range(1, sw - 1):
            gx = data[row + x + 1] - data[row + x - 1]
            gy = data[row + sw + x] - data[row - sw + x]
            energy += gx * gx + gy * gy
            count += 1
    return round(energy / max(1, count), 2)


def scan_boss_hp_ratio(img: Image.Image) -> float | None:
    """1-row horizontal pixel scan of the top Boss HP bar (BetterGI #3977 style).

    Returns estimated HP ratio in [0.0, 1.0] if a red Boss HP bar is visible, else None.
    """
    w, h = img.size
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    box = BOSS_HP_BAR_BOX.to_pixels(w, h)
    strip = rgb.crop(box).resize((100, 3), Image.Resampling.BILINEAR)
    data = strip.tobytes()
    # Check middle row (y=1) for crimson/red Boss HP pixels (R >> G and R >> B)
    red_cols = 0
    last_red = -1
    row_off = 100 * 3
    for x in range(100):
        r = data[row_off + x * 3]
        g = data[row_off + x * 3 + 1]
        b = data[row_off + x * 3 + 2]
        if r > 155 and r > g + 55 and r > b + 55:
            red_cols += 1
            last_red = x
    if red_cols < 8:
        return None
    return round((last_red + 1) / 100.0, 3)


def _patch_vector(img: Image.Image, size: int = 24) -> list[float]:
    """Normalize a native portrait crop to a zero-mean unit-norm 24x24 RGB vector."""
    small = img.convert("RGB").resize((size, size), Image.Resampling.BILINEAR)
    raw = small.tobytes()
    n = len(raw)
    mean = sum(raw) / max(1, n)
    centered = [v - mean for v in raw]
    norm = math.sqrt(sum(v * v for v in centered))
    if norm < 1e-6:
        return [0.0] * n
    inv = 1.0 / norm
    return [v * inv for v in centered]


class PortraitTemplateBank:
    """Zero-dependency normalized cross-correlation matcher for party portraits."""

    def __init__(self, templates: dict[str, list[float]] | None = None) -> None:
        self.templates: dict[str, list[float]] = templates or {}

    @classmethod
    def from_directory(cls, bank_dir: Path) -> "PortraitTemplateBank":
        templates: dict[str, list[float]] = {}
        if bank_dir.is_dir():
            for p in sorted(bank_dir.glob("*.png")) + sorted(bank_dir.glob("*.jpg")):
                with Image.open(p) as im:
                    templates[p.stem] = _patch_vector(im)
        return cls(templates)

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"size": 24, "templates": self.templates}, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def from_json(cls, path: Path) -> "PortraitTemplateBank":
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(templates=dict(data.get("templates", {})))

    def match(self, crop: Image.Image, min_score: float = 0.65) -> tuple[str, float]:
        if not self.templates:
            return ("unknown", 0.0)
        vec = _patch_vector(crop)
        best_name = "unknown"
        best_score = -1.0
        for name, ref in self.templates.items():
            if len(ref) != len(vec):
                continue
            score = sum(a * b for a, b in zip(vec, ref))
            if score > best_score:
                best_score = score
                best_name = name
        if best_score < min_score:
            return ("unknown", round(max(0.0, best_score), 3))
        return (best_name, round(best_score, 3))


def extract_layer1_details(
    img: Image.Image,
    bank: PortraitTemplateBank | None = None,
    min_height: int = 720,
) -> Layer1HudDetails:
    """Inspect native >=720p frame for sharpness, Boss HP bar, and 4-slot character portraits."""
    w, h = img.size
    quality_ok = h >= min_height
    sharpness = compute_sharpness(img)
    boss_hp = scan_boss_hp_ratio(img)
    matches: list[PortraitMatch] = []
    if bank is not None and bank.templates:
        rgb = img if img.mode == "RGB" else img.convert("RGB")
        for idx, box in enumerate(PARTY_PORTRAIT_BOXES, start=1):
            crop = rgb.crop(box.to_pixels(w, h))
            char_name, score = bank.match(crop)
            matches.append(PortraitMatch(slot=idx, character=char_name, score=score))
    return Layer1HudDetails(
        resolution=(w, h),
        quality_ok=quality_ok,
        sharpness_score=sharpness,
        boss_hp_ratio=boss_hp,
        party_matches=matches,
    )
