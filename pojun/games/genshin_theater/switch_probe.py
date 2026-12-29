"""Conservative detection of the shared post-switch HUD countdown."""
from __future__ import annotations

import numpy as np
from PIL import Image


# The countdown progresses counterclockwise from the top of each portrait.
_ANGLES = np.deg2rad(np.arange(12, 146, 12))
_RADII = np.array([34, 37, 39, 40, 41, 42, 43, 45])[:, None]
_RING_X = np.rint(50 - _RADII * np.sin(_ANGLES)).astype(int)
_RING_Y = np.rint(50 - _RADII * np.cos(_ANGLES)).astype(int)


def _zero(ink, x):
    """Outline test for the leading 0 or a final, already expired 0.0."""
    return (ink[9:22, x-9:x-5].mean() > .53
            and ink[9:22, x+5:x+9].mean() > .53
            and ink[8:23, x-3:x+3].mean() < .13
            and ink[3:7, x-4:x+4].mean() > .23
            and ink[25:29, x-4:x+4].mean() > .23)


def read_switch_locked(frame: Image.Image, active_slot: int | None) -> bool:
    """Require matching 0.x glyphs and a cooldown arc on multiple inactive slots."""
    if frame.width < 960 or frame.height < 540 or active_slot not in (1, 2, 3, 4):
        return False
    scale = min(frame.width/2560, frame.height/1440)
    cx = frame.width - 160*scale
    radius = 50*scale
    tiles = []
    for index, y in enumerate((368, 489, 610, 732), 1):
        if index == active_slot:
            continue
        cy = frame.height/2 + (y-720)*scale
        box = (cx-radius, cy-radius, cx+radius, cy+radius)
        tile = frame.resize((100, 100), Image.Resampling.BILINEAR, box)
        tiles.append(np.asarray(tile.convert("RGB")))
    neutral = np.asarray(tiles).min(axis=3)
    marks = neutral[:, 34:66, 18:82] >= 220
    # Require a common shape, not three independent bright patches.
    ink = marks.sum(axis=0) >= 2
    if not 218 <= ink.sum() <= 650:
        return False
    if (marks & ink).sum(axis=(1, 2)).min() < .66*ink.sum():
        return False
    if not any(_zero(ink, x) and ink[23:29, x+14:x+20].sum() >= 9
               and ink[6:20, x+14:x+20].mean() < .16 for x in range(14, 22)):
        return False
    if ink[3:29, 39:61].sum() < 74 or any(_zero(ink, x) for x in range(46, 53)):
        return False
    # Downsampling may break the outline of both zeros in an expired "0.0".
    # They still share the same silhouette at a 34-pixel offset.
    if np.count_nonzero(ink[:, 4:27] != ink[:, 38:61]) < 70:
        return False

    # Require a bright rim above the upper-left portion of the icon, with
    # darker pixels on either side. The final fraction has only a small arc.
    sampled = neutral[:, _RING_Y, _RING_X].astype(np.int16)
    peaks = sampled[:, 1:-1].max(axis=1)
    rise = peaks - (sampled[:, 0] + sampled[:, -1]) / 2
    shared = ((rise > 22) & (peaks > 145)).sum(axis=0) >= 2
    return bool(shared[:4].any() and shared.sum() >= 2)
