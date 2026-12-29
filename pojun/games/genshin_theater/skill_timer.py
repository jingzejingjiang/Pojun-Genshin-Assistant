"""Single-frame reading of white D.D / DD.D cooldowns on the E and Q tiles."""
from __future__ import annotations

from functools import lru_cache

import cv2
import numpy as np

from .combat_progress import _templates


def _features(mask):
    v = cv2.resize(mask, (16, 24), interpolation=cv2.INTER_AREA).astype(np.float32).ravel()
    v -= v.mean()
    return v / max(1e-6, float(np.linalg.norm(v)))


@lru_cache(maxsize=1)
def _bank():
    glyphs = _templates(30, "")
    return np.stack([_features(glyphs[str(i)][1:-1, 2:-2]) for i in range(10)])


def read_remaining_ms(tile: np.ndarray) -> int | None:
    """Read the displayed tenths in ms. None means unknown, never 'skill ready'."""
    if not isinstance(tile, np.ndarray) or tile.dtype != np.uint8 or tile.ndim != 3 or tile.shape[2] != 3:
        return None
    h, w = tile.shape[:2]
    if h < 15 or not 1.85*h <= w <= 2.55*h:
        return None
    white = cv2.inRange(tile, (232, 232, 232), (255, 255, 255))
    if not cv2.countNonZero(white):
        return None
    value = _read_mask(white)
    if value is None and h < 40:
        # Area resampling at 720p/1080p can erode the one-pixel decimal point.
        value = _read_mask(cv2.inRange(tile, (212, 212, 212), (255, 255, 255)))
    return value


def _read_mask(white):
    h, w = white.shape
    _, components, stats, _ = cv2.connectedComponentsWithStats(white)
    digits, dots = [], []
    for label, (x, y, width, height, area) in enumerate(stats[1:].tolist(), 1):
        base = y + height
        if not .60*h <= base <= .84*h:
            continue
        if .42*h <= height <= .65*h and .22*height <= width <= .98*height:
            digits.append((x, y, width, height, label))
        elif (.055*h <= height <= .19*h and .5*height <= width <= 1.7*height
              and area >= max(2, width*height*.48)):
            dots.append((x, width, base))
    if len(digits) not in (2, 3):
        return None
    digits.sort()
    left, right = digits[0][0], digits[-1][0] + digits[-1][2]
    # Do not interpret a partly obscured tens column as a shorter cooldown.
    if abs(left+right-w) > .10*w or min(left, w-right) < 1:
        return None
    bases = [y+d for _, y, _, d, _ in digits]
    if max(bases)-min(bases) > max(1, .07*h):
        return None
    a, b = digits[-2][0]+digits[-2][2], digits[-1][0]
    if not .18*h <= b-a <= .45*h:
        return None
    if len(digits) == 3 and not 0 < digits[1][0]-left-digits[0][2] <= .23*h:
        return None
    if sum(a <= x and x+width <= b and abs(2*x+width-a-b) <= .13*h
           and abs(base-bases[-1]) <= max(1, .07*h) for x,width,base in dots) != 1:
        return None
    value = 0
    for x, y, width, height, label in digits:
        mask = (components[y:y+height, x:x+width] == label).astype(np.uint8)*255
        scores = _bank() @ _features(mask)
        second, best = np.argsort(scores)[-2:]
        if scores[best] < .66 or scores[best]-scores[second] < .105:
            return None
        if (best == 1 and width/height > .50) or (best != 1 and width/height < .50):
            return None
        value = value*10 + int(best)
    if value == 0 or (len(digits) == 3 and value < 100):
        return None
    return value*100
