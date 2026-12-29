"""Frame-local, read-only health measurements for combat diagnostics."""
from __future__ import annotations

import re

import numpy as np
from PIL import Image


def _percent(tile, *, active):
    """Estimate the visible green part. A faded or empty track is unknown."""
    colors = np.asarray(tile).astype(np.int16)
    red, green, blue = colors.transpose(2, 0, 1)
    filled = ((red >= 112) & (red <= 186) & (green > 148) & (green <= 243)
              & (blue < 111) & (green-red > 22) & (green-blue > 79))
    if filled[[0, -1]].mean() > .2:
        return None
    if active:
        # The white current/max digits obscure some of the central fill.
        density = filled[5:-5].mean(axis=0)
        columns = np.flatnonzero(density >= .2)
    else:
        # During swaps the side rail becomes translucent. Do not mistake a
        # few surviving saturated pixels for a critically wounded teammate.
        vivid = filled & (green >= 189) & (blue <= 70) & (green-red > 39)
        density = vivid[4:-4].mean(axis=0)
        columns = np.flatnonzero(density >= .5)
    if len(columns) < 9 or columns[0] > 6:
        return None
    end = int(columns[-1])+1
    if active:
        if np.count_nonzero(columns < min(108, end)) < min(108, end)*.86:
            return None
        if end > 307 and np.count_nonzero(columns > 307) < (end-307)*.82:
            return None
        if 100 < end < 310 and np.count_nonzero(density[end-9:end] >= .2) < 6:
            return None
    else:
        if len(columns) < end*.89:
            return None
        if end+5 < tile.width and filled[4:-4, end+2:-2].mean() > .16:
            return None
    if tile.width-end <= (3 if active else 2):
        return 100
    return round(100*end/tile.width)


def _numbers(tile):
    """Use the existing local OCR only on the short numeric strip."""
    from .roster_scan import _recognize
    strip = (tile.width, tile.height, tile.tobytes())
    value = _recognize(None, [strip]).get(strip, "")
    match = re.fullmatch(r"\s*([0-9]{1,6})\s*[/／]\s*([0-9]{1,6})\s*", value)
    if not match:
        return None
    hp, limit = map(int, match.groups())
    return (hp, limit) if 0 < hp <= limit else None


def _stage_clock(frame):
    """Read the countdown below the boss bar, independent of the star limit.

    The upper clock at y=71 counts *up* in ordinary fights and is already
    reported as elapsed time. Never use it to fill a missing countdown.
    """
    try:
        from .combat_progress import _read_line
        clock = _read_line(frame, 1230, 199, 150, 30, ":")
    except ImportError:
        return None
    if not re.fullmatch(r"[0-9]{2}:[0-5][0-9]", clock):
        return None
    return int(clock[:2])*60 + int(clock[3:])


def boss_shield_percent(frame):
    """Raw positive reading only. Missing data does not imply a broken shield."""
    return boss_shield_sample(frame) or None


def boss_shield_sample(frame):
    """Sample below a verified theater boss. Zero means a clear background.

    A missing, ambiguous or obscured track is unknown. The meter confirms
    consecutive samples on the same tracked boss before exposing either state.
    """
    if frame.width < 960 or frame.height < 540:
        return None
    scale = min(frame.width/2560, frame.height/1440)
    mid = frame.width/2
    bounds = (mid-264*scale, 124*scale, mid+264*scale, 144*scale)
    band = frame.resize((528, 20), Image.Resampling.BILINEAR, bounds).convert("RGB")
    pixels = np.asarray(band).astype(np.int16)
    r, g, b = pixels.transpose(2, 0, 1)
    yellow = (r > 215) & (g > 164) & (r-g > 12) & (r-g < 78) & (g-b > 65)
    columns = np.flatnonzero(yellow[8:12].mean(axis=0) >= .75)
    if len(columns) >= 10 and columns[0] <= 6:
        if np.any(np.diff(columns) > 3) or yellow[[1, 18]][:, columns].mean() > .08:
            return None
        return round(100*(int(columns[-1])+1)/band.width)

    # Reject a faint remnant at the origin or a detached strip. Warm scenery
    # extending above and below the track can still be a clear background.
    warm = (r > 184) & (g > 138) & (r-g > 8) & (r-g < 96) & (g-b > 43)
    stripe = warm[8:12].all(axis=0) & ~warm[[1, 18]].any(axis=0)
    if warm[7:13, :20].any() or stripe.sum() >= 3:
        return None
    center = pixels[8:12].mean(axis=0)
    clear = (center.max(axis=1) > 24) & (center.min(axis=1) < 237)
    for border in (pixels[1:4], pixels[16:19]):
        clear &= np.abs(center - border.mean(axis=0)).max(axis=1) < 32
    return 0 if clear.mean() >= .8 and clear[:20].mean() >= .9 else None


def theater_boss(frame):
    """The theater's compact named boss bar differs from the standard HUD."""
    if frame.width < 960 or frame.height < 540:
        return None
    scale = min(frame.width/2560, frame.height/1440)
    def area(x, y, w, h):
        left = frame.width/2 + (x-1280)*scale
        bounds = (left, y*scale, left+w*scale, (y+h)*scale)
        return np.asarray(frame.resize((w, h), Image.Resampling.BILINEAR, bounds).convert("RGB"))

    track = area(1010, 104, 540, 22)
    r, g, b = track.transpose(2, 0, 1)
    red = (r > 216) & (g > 57) & (g < 119) & (b > 57) & (b < 119)
    if red[7:15, 6:16].mean() < .75 or red[[1, -2]].mean() > .04:
        return None
    columns = np.flatnonzero(red[8:14].mean(axis=0) >= .65)
    if not len(columns) or columns[0] > 6 or np.any(np.diff(columns) > 3):
        return None
    # Both a level on the left and a white title must accompany the red.
    level = area(924, 96, 68, 31).min(axis=2) > 208
    title = area(1180, 30, 200, 36).min(axis=2) > 208
    if not (.045 < level.mean() < .45 and .075 < title.mean() < .75):
        return None
    return round(100*(int(columns[-1])+1)/540)


def collect(frame: Image.Image, snapshot, *, enemy_feedback=None, enemy_bars=None,
            read_numbers=False) -> dict:
    """Collect one sample. Pass meter.feedback(now) even when empty to avoid
    another detector pass. Enable optional numeric OCR only on a worker.
    None denotes unknown, percentages are 0..100, and slots run from 1 to 4.
    """
    slot = getattr(snapshot, "active_slot", None)
    if (frame is None or frame.width < 960 or frame.height < 540
            or getattr(snapshot, "scene", "combat") != "combat"
            or type(slot) is not int or not 1 <= slot <= 4):
        return {}

    scale = min(frame.width/2560, frame.height/1440)

    def crop(x, y, width, height, side=False):
        left = frame.width - (2560-x)*scale if side else frame.width/2+(x-1280)*scale
        top = frame.height/2+(y-720)*scale if side else frame.height-(1440-y)*scale
        box = (left, top, left+width*scale, top+height*scale)
        return frame.resize((width, height), Image.Resampling.BILINEAR, box).convert("RGB")

    percent = _percent(crop(1076, 1337, 408, 20), active=True)
    source = "bar" if percent is not None else None
    hp = limit = None
    if read_numbers and percent is not None:
        values = _numbers(crop(1182, 1334, 196, 26))
        if values and abs(100*values[0]/values[1] - percent) <= 2:
            hp, limit = values
            percent = round(100*hp/limit, 1)
            source = "ocr_and_bar"
    party = [
        percent if index == slot else _percent(crop(2254, y-6, 94, 12, True), active=False)
        for index, y in enumerate((387, 509, 630, 752), 1)
    ]
    ratio = getattr(snapshot, "boss_hp_ratio", None)
    boss = theater_boss(frame)
    if boss is None and type(ratio) in (float, int) and 0 <= ratio <= 1:
        boss = round(100*ratio, 1)
    result = dict(active_slot=slot, active_hp=hp, active_hp_max=limit, active_hp_percent=percent,
                  active_hp_source=source, party_hp_percent=party, boss_hp_percent=boss,
                  stage_clock_s=_stage_clock(frame) if read_numbers else None)
    if enemy_bars is None and enemy_feedback is None:
        from .enemy_health import read_enemy_bars
        enemy_bars = read_enemy_bars(frame)
    if enemy_bars is not None:
        result["enemy_bars"] = [
            {key: bar.get(key) for key in ("x", "y", "width", "height", "percent")}
            for bar in enemy_bars if isinstance(bar, dict) and type(bar.get("percent")) is int
            and 0 <= bar["percent"] <= 100
        ]
    if enemy_feedback is not None:
        result["enemy_feedback"] = {key: enemy_feedback[key] for key in
                                    ("visible_count", "lowest_hp", "drop_pp", "compared_count", "age_ms",
                                     "shield_state", "shield_percent")
                                    if key in enemy_feedback}
    return result
