"""Conservative per-frame samples below *verified* ordinary enemy health tracks."""
from __future__ import annotations

from PIL import Image


def read_enemy_shield(frame: Image.Image, bar: dict) -> dict | None:
    """Use one current read_enemy_bars result. None is unknown, never a shield break.

    Only the orange fire fill has a classifier. The percent estimates visible
    horizontal fill, not durability units or the strength of an elemental aura.
    """
    if not isinstance(bar, dict) or bar.get("boss"):
        return None
    x, y, w, h = (bar.get(k) for k in ("x", "y", "width", "height"))
    if (not all(type(v) is int for v in (x, y, w, h)) or h < 4 or not 14*h <= w <= 24*h
            or x < h or y < 0 or x+w+h > frame.width or y+3*h > frame.height):
        return None

    import numpy as np

    # Normalize using the full HP track, never its varying red fill length.
    roi = (x-w/16, y, x+w+w/16, y+3*h)
    tile = frame.resize((252,36), Image.Resampling.BILINEAR, roi).convert("RGB")
    rgb = np.asarray(tile).astype(np.int16)
    r, g, b = rgb.transpose(2, 0, 1)
    # Check that the red parent is still present at the supplied location.
    red = (r >= 210) & (g <= 135) & (b >= 42) & (np.abs(g-b) < 33)
    if red[4:8, 18:26].mean() < .45:
        return None

    # Orange needs a green/blue separation, unlike HP. Avoid yellow/gold
    # damage tails, pale flashes and dark scenery.
    # H.264 capture shifts the orange core to about RGB (255,152,102).
    fire = ((r >= 215) & (g >= 82) & (g <= 167) & (b <= 120)
            & (g-b >= 34) & (r-g >= 78))
    # Find a thin, left-anchored stripe separated vertically from HP.
    rows = np.flatnonzero(fire[12:, 26:45].mean(axis=1) >= .82) + 12
    if (not 3 <= len(rows) <= 11 or rows[0] < 13 or rows[0] > 22
            or np.any(np.diff(rows) != 1)):
        return None
    # Compression and a slightly tilted track affect the top and bottom
    # pixels most. Require a solid interior across the filled length.
    inside = rows[1:-1] if len(rows) >= 5 else rows
    columns = np.flatnonzero(fire[inside].mean(axis=0) >= .65)
    if (not len(columns) or not 12 <= columns[0] <= 26 or columns[-1] > 239
            or np.any(np.diff(columns) > 2)):
        return None
    left, end = int(columns[0]), int(columns[-1])+1
    if end-left < 31:
        return None
    body = slice(left+4, end-3)
    if (fire[inside, body].mean() < .93
            or fire[[rows[0]-2, rows[-1]+2], body].mean() > .25
            or rgb[inside, body].std(axis=(0,1)).max() > 23):
        return None
    # A partial stripe must sit on a visible dark track, not floating text.
    if end < 222:
        track = rgb[rows[len(rows)//2], end+3:228]
        # A short gold damage trail touches the orange fill. Do not count it
        # as shield, and still require a dark remainder beyond the trail.
        tr, tg, tb = track.T
        gold = (tr > 210) & (tg > 170) & (tg-tb > 37) & (tr-tg > 12)
        trail = int(np.cumprod(gold).sum())
        if 0 < trail <= 16 and trail < len(track)-2:
            track = track[trail:]
        if (track.max(axis=1) > 185).mean() > .12:
            return None
    extent = 252-2*left
    return {"shield_element": "火", "shield_percent": min(100, round((end-left)*100/extent))}
