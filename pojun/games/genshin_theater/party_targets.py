"""Read a team setup frame. No input dispatch, state retention or team selection."""
from __future__ import annotations

from PIL import Image

from ...core.resolution_adapter import ResolutionAdapter
from .roster_scan import _battle_vigor, _identify
from .battle_team import opponent_offset


def _slot(frame, box, x):
    import numpy as np

    level = frame.resize((82, 18), Image.Resampling.BILINEAR, box(x, 1228, x+164, 1264))
    hist = level.convert("L").histogram()
    if sum(hist[196:]) < 1000:
        return None
    portrait = box(x, 1063, x+164, 1227)
    if sum(hist[:160]) >= 52:
        tile = frame.resize((115, 115), Image.Resampling.BILINEAR, portrait)
        return _identify(tile.convert("RGB").tobytes()) or None

    # An empty slot needs both the "--" marker and the gray person icon.
    marker = np.asarray(level.convert("L")) < 180
    if not 4 <= marker[7:15, 33:49].sum() <= 46 or marker.sum() > 50:
        return None
    tile = np.asarray(frame.resize((82, 82), Image.Resampling.BILINEAR, portrait).convert("L"))
    head = tile[23:30, 38:44].mean()
    chest = tile[40:49, 38:44].mean()
    sides = max(tile[23:53, 9:23].mean(), tile[23:53, 59:73].mean())
    if min(head, chest) > sides + 36 and 12 < tile.std() < 34:
        return ""
    return None


def _grid(frame, box):
    import numpy as np

    # Locate pale level bands independently in each column. A scroll changes
    # their actual row centers. Never derive a coordinate from the name index.
    rows = []
    for col in range(6):
        x = round(268 + col * 180.8)
        roi = box(x-65, 480, x+65, 1440)
        stripe = frame.resize((65, 960), Image.Resampling.BILINEAR, roi)
        values = np.asarray(stripe.convert("RGB"))
        bright = (values > 195).all(axis=2).mean(axis=1) > .61
        gaps = np.flatnonzero(np.diff(np.r_[False, ~bright, False]))
        for a, b in gaps.reshape(-1, 2):
            if b-a <= 3:
                bright[a:b] = True
        edges = np.flatnonzero(np.diff(np.r_[False, bright, False]))
        for a, b in edges.reshape(-1, 2):
            end = int(a)+512
            if 22 <= b-a <= 40 and 730 <= end <= 1380:
                rows.append((end, x))

    centers = {}
    ambiguous = set()
    for end, x in sorted(rows):
        bottom = round(float(np.median([y for y, _ in rows if abs(y-end) <= 12])))
        bolts = frame.resize((60, 28), Image.Resampling.BILINEAR,
                             box(x-30, bottom-62, x+30, bottom-34))
        if not _battle_vigor(np.asarray(bolts.convert("RGB"))):
            continue
        area = box(x-77, bottom-191, x+77, bottom-36)
        for shift, half in ((0, 77), (-5, 77), (-4, 72)):
            top = bottom-191+shift
            tile = frame.resize((115, 115), Image.Resampling.BILINEAR,
                                box(x-half, top, x+half, top+2*half+1))
            name = _identify(tile.convert("RGB").tobytes())
            if name:
                if name in centers:
                    ambiguous.add(name)
                centers[name] = ((area[0]+area[2])//2, (area[1]+area[3])//2)
                break
    ordered = sorted(centers, key=lambda name: centers[name][::-1])
    return {name: centers[name] for name in ordered if name not in ambiguous}


def party_targets(frame: Image.Image) -> tuple[list[str | None], dict[str, tuple[int, int]]]:
    """Return four slots ('' empty, None unknown) and visible portrait centers in pixels."""
    unknown = [None] * 4
    if frame.width < 640 or frame.height < 360:
        return unknown, {}
    layout = ResolutionAdapter(*frame.size)

    def box(x1, y1, x2, y2):
        return layout.map_ref(x1*.75, y1*.75, x2*.75, y2*.75).as_tuple()

    def light(*rect):
        return frame.crop(box(*rect)).convert("L").resize((1, 1)).getpixel((0, 0))

    # Same target/effect tabs, available-character header and opponent
    # information icon as the team reader, with no OCR or stale scene state.
    tabs = light(1382, 176, 1501, 209), light(1890, 176, 2007, 209)
    if (max(tabs) < 166 or min(tabs) > 105 or light(430, 477, 700, 510) > 127
            or opponent_offset(frame) is None):
        return unknown, {}
    try:
        slots = [_slot(frame, box, x) for x in (1466, 1671, 1876, 2081)]
        slots = [None if name and slots.count(name) > 1 else name for name in slots]
        return slots, _grid(frame, box)
    except (ImportError, OSError, RuntimeError, ValueError):
        return unknown, {}
