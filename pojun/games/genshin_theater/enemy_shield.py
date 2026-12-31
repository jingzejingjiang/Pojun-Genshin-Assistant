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


def clear_under_bar(frame, bar):
    """Positive evidence of continuous background, not a failed color match."""
    import numpy as np
    if not isinstance(frame, Image.Image):
        return False
    x,y,w,h = (bar.get(k) for k in ("x","y","width","height"))
    if (not all(type(v) is int for v in (x,y,w,h)) or h<4 or not 14*h<=w<=24*h
            or x<0 or y<0 or x+w>frame.width or y+3*h>frame.height):
        return False
    pixels = np.asarray(frame.resize((192,36), Image.Resampling.BILINEAR,
                                     (x,y,x+w,y+3*h)).convert("RGB"),dtype=np.int16)
    r,g,b = pixels[4:8,8:14].transpose(2,0,1)
    if ((r>=210) & (g<=135) & (b>=42) & (np.abs(g-b)<33)).mean()<.45:
        return False
    center = pixels[16:24,6:-6].mean(axis=0)
    clear = (center.max(axis=1)>24) & (center.min(axis=1)<237)
    for band in (pixels[13:15,6:-6],pixels[28:32,6:-6]):
        clear &= np.abs(center-band.mean(axis=0)).max(axis=1)<24
    return bool(clear.mean()>.88 and clear[:24].mean()>.9)


class ElementBreak:
    """One uninterrupted track, previously shielded, now visibly losing HP."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.track = self.last = self.hp = None
        self.clear_count = 0
        self.broken = False

    def observe(self, frame, rows, stamp, confirmed_bar):
        if len(rows)!=1 or rows[0].get("boss") or rows[0].get("track_id") is None:
            self.reset()
            return None
        row = rows[0]
        track = row["track_id"]
        if track!=self.track or self.last is None or not 0 < stamp-self.last <= 300:
            self.reset()
        if row.get("shield_element"):
            self.reset()
            if confirmed_bar and confirmed_bar["track"] == track:
                self.track, self.last, self.hp = track, stamp, row["percent"]
            return None
        if track != self.track:
            return None
        self.last = stamp
        if not clear_under_bar(frame,row):
            self.clear_count = 0
            return None
        self.clear_count += 1
        if self.clear_count>=3 and self.hp-row["percent"]>2:
            self.broken = True
        return track if self.broken and self.clear_count>=3 else None
