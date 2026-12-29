"""Read combat HUD portraits in slot order without using the suggested team."""
from __future__ import annotations

import json
from collections import Counter
from functools import lru_cache

import numpy as np
from PIL import Image

from .partner_portraits import _ROOT
from .hud_geometry import detect_verdant_dew_shift_px


@lru_cache(maxsize=1)
def _gallery(mapping_stamp, icons_stamp):
    labels = json.loads((_ROOT / "side_to_zh.json").read_text(encoding="utf-8-sig"))
    names, masks, colors = [], [], []
    for path in sorted((_ROOT / "side_icons").glob("*.png")):
        if not labels.get(path.stem):
            continue
        try:
            with Image.open(path) as source:
                rgba = source.convert("RGBA").resize((64, 64), Image.Resampling.BILINEAR)
        except OSError:
            continue
        tile = np.asarray(rgba)[20:56, 12:52]
        mask = tile[:, :, 3] >= 239
        mask[:15, 24:] = False  # the trial badge covers this corner
        if mask.sum() < 300:
            continue
        names.append(labels[path.stem])
        masks.append(mask.ravel())
        colors.append(tile[:, :, :3].reshape(-1, 3))
    if not names:
        return None
    weights = np.asarray(masks, np.float32)
    weights /= weights.sum(axis=1, keepdims=True)
    rgb = np.asarray(colors, np.float32)
    template = rgb * weights[:, :, None]
    energy = (template * rgb).sum(axis=(1, 2))
    return names, weights, template.reshape(len(names), -1), energy


def _scores(frame, gallery, *, width_anchored: bool = False):
    # The active avatar is smaller and shifted left. Test both placements
    # independently rather than trusting the active-character indicator.
    sx, sy = frame.width / 2560, frame.height / 1440
    scale = sx if width_anchored else min(sx, sy)
    shift = round(detect_verdant_dew_shift_px(frame) * 1440 / 1080 * scale)
    tiles = []
    for y in (336, 458, 579, 701):
        for x, cy, size in ((2403, y, 144), (2384, y+4, 124)):
            center = frame.width - (2560-x)*scale
            top = (cy*scale if width_anchored else frame.height/2 + (cy-720)*scale) + shift
            unit = scale * size / 128
            box = (center-40*unit, top-24*unit, center+40*unit, top+48*unit)
            tile = frame.resize((40, 36), Image.Resampling.BILINEAR, box)
            tiles.append(np.asarray(tile.convert("RGB")))
    names, weights, template, energy = gallery
    rgb = np.asarray(tiles, np.float32).reshape(8, -1, 3)
    power = np.einsum("ik,jk->ij", (rgb**2).sum(axis=2), weights)
    cross = np.einsum("ik,jk->ij", rgb.reshape(8, -1), template)
    rms = np.sqrt(np.maximum((power + energy - 2*cross) / 3, 0))
    return rms.reshape(4, 2, len(names)).min(axis=1)


def _match_slots(scores, names) -> dict[int, str]:
    result = {}
    for slot, errors in enumerate(scores, 1):
        order = np.argsort(errors)
        best = order[0]
        other = next((j for j in order if names[j] != names[best]), None)
        # A plain cream menu background can resemble a pale-haired character
        # to within 21 gray levels RMS despite an apparently clear lead.
        if other is not None and errors[best] < 16 and errors[other]-errors[best] > 9:
            result[slot] = names[best]
    counts = Counter(result.values())
    return {i: name for i, name in result.items() if counts[name] == 1}


def read_combat_portraits(frame: Image.Image) -> dict[int, str]:
    """Return only high-confidence, unique 1-based slots from the current frame."""
    if frame.width < 640 or frame.height < 360:
        return {}
    try:
        gallery = _gallery((_ROOT / "side_to_zh.json").stat().st_mtime_ns,
                           (_ROOT / "side_icons").stat().st_mtime_ns)
    except (OSError, ValueError):
        return {}
    if not gallery:
        return {}
    names = gallery[0]
    result = _match_slots(_scores(frame, gallery), names)
    # Maximized/borderless windowed frames slightly wider than 16:9 (e.g.
    # 2560x1368) scale UI by width with origin (0, 0) rather than min(sx, sy).
    if not result and 1.79 <= (frame.width / frame.height) < 2.1:
        result = _match_slots(_scores(frame, gallery, width_anchored=True), names)
    return result
