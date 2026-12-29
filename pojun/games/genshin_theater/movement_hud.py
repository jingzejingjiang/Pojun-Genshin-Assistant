"""Recognize paired descend/ascend prompts on the PC combat HUD."""

import cv2
import numpy as np
from PIL import Image


def _arrow():
    # A pointed arch over a diagonal curved stroke. Descend is its half-turn.
    mask = np.zeros((36, 24), np.uint8)
    for stroke, width in (
        ([(4, 17), (7, 9), (12, 3), (17, 8), (20, 14)], 2),
        ([(4, 17), (11, 13), (12, 10)], 1),
        ([(20, 16), (14, 19), (9, 23), (9, 27), (12, 32), (14, 31)], 2),
    ):
        cv2.polylines(mask, [np.array(stroke, np.int32)], False, 255, width, cv2.LINE_AA)
    return mask


_UP = _arrow()
_DOWN = cv2.rotate(_UP, cv2.ROTATE_180)


def flight_controls(frame) -> bool:
    """Require both opposite glyphs and their aligned, wide keycaps."""
    if not isinstance(frame, Image.Image):
        return False
    w, h = frame.size
    unit = min(h / 20, w * 9 / 320)
    if unit < 16:
        return False
    # Anchor the pair to the lower-right edge in units of one HUD glyph.
    crop = frame.crop((round(w - 8.75 * unit), round(h - 2.4 * unit),
                       round(w - 5.25 * unit), round(h - .25 * unit)))
    tile = cv2.resize(np.asarray(crop.convert("L")), (126, 77), interpolation=cv2.INTER_AREA)
    for x, target in ((27, _DOWN), (99, _UP)):
        key = tile[53:69, x-19:x+19]
        if (key > 200).mean() < .35 or (key < 145).mean() < .05:
            return False
        glyph = tile[5:51, x-19:x+19]
        if glyph.std() < 15:
            return False
        score = cv2.matchTemplate(glyph, target, cv2.TM_CCOEFF_NORMED)
        if score.max() < .58:
            return False
    return True
