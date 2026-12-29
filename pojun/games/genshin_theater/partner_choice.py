"""Read front-facing partner cards separately from the active side portraits."""
import re
from PIL import Image

from ...core.resolution_adapter import ResolutionAdapter
from .roster_scan import _strip, _identify, _recognize, _level


def _level_centers(band):
    """Separate pale strips even when a hover border lights up the gutter."""
    import numpy as np
    rgb = np.asarray(band.convert("RGB"))
    bright = (rgb.min(axis=2) > 160) & (np.ptp(rgb, axis=2) < 48)
    lit = bright.mean(axis=0) > .35
    edges = np.flatnonzero(np.diff(np.r_[False, lit, False])).reshape(-1, 2)
    runs = []
    for a, b in edges:
        if runs and a-runs[-1][1] <= 12 and b-runs[-1][0] <= 181:
            runs[-1][1] = b
        else:
            runs.append([a, b])
    return [int((a+b)//2)+320 for a,b in runs if 146 <= b-a <= 181]


def choice_samples(frame, count):
    """Fingerprint card interiors in slot order, heading, rule and active team.

    Ignore the outer border, the selection tick and the animated backdrop.
    Compare each patch individually so one swapped card invalidates reuse.
    """
    import numpy as np
    layout = ResolutionAdapter(*frame.size)
    def sample(x, y, w, h, size):
        rect = layout.map_ref(x*.75, y*.75, (x+w)*.75, (y+h)*.75).as_tuple()
        return np.asarray(frame.resize(size, Image.Resampling.BILINEAR, rect).convert("RGB"))
    regions = [sample(1190,346,180,54,(52,16)), sample(1060,698,440,44,(100,12))]
    for i in range(count):
        cx = 1280 + (i-(count-1)/2)*192
        regions.extend((sample(cx-54,819,108,110,(30,30)),sample(cx-42,949,84,26,(42,13))))
    for x in range(128,2433,128):
        regions.append(sample(x-64,550,128,126,(24,24)))
    return regions


def same_choice(samples, frame, count):
    import numpy as np
    current = choice_samples(frame,count)
    if len(samples) != len(current):
        return False
    for i, (prior, patch) in enumerate(zip(samples, current)):
        diff = np.abs(prior.astype(np.int16)-patch).mean(axis=2)
        if i >= 2+2*count:
            # Small changes in the vigor sparks also matter.
            if diff.mean() > 8 or (diff[-6:] > 55).sum() > 7:
                return False
        elif i >= 2 and i%2:
            if diff.mean() > 10 or (diff > 75).sum() > 10:
                return False
        elif diff.mean() > 13:
            return False
    return True


def read_partner_choice(frame, ocr=None):
    if frame.width < 640 or frame.height < 360:
        return None
    layout = ResolutionAdapter(*frame.size)

    def box(x, y, w, h):
        return layout.map_ref(x*.75, y*.75, (x+w)*.75, (y+h)*.75).as_tuple()

    low, high = frame.crop(box(1180, 344, 200, 63)).convert("L").getextrema()
    if low > 110 or high < 170:
        return None
    band = frame.resize((1920, 16), Image.Resampling.BILINEAR,
                        box(320, 949, 1920, 26))
    xs = [cx-82 for cx in _level_centers(band)]
    if not xs:
        return None
    regions = [box(1180,344,200,63), box(1056,698,444,44), box(1190,470,180,50)]
    strips = [_strip(frame, r) for r in regions + [box(x+32,943,100,38) for x in xs]]
    texts = _recognize(ocr, strips)
    head, rule, active, *levels = [texts.get(s, "").replace(" ", "") for s in strips]
    if "伙伴事件" not in head or "可出战" not in (rule+active):
        return None
    cards = []
    for x, level in zip(xs, levels):
        tile = frame.resize((115,115), Image.Resampling.BILINEAR, box(x,779,164,164))
        cards.append(dict(name=_identify(tile.convert("RGB").tobytes()), level=_level(level)))
    m = re.search(r"选择(\d+)名", rule)
    return dict(cards=cards, choose=int(m[1]) if m else None,
                complete=len(xs) >= 2 and abs((xs[0]+xs[-1])/2+82-1280)<18 and
                all(181 <= b-a <= 203 for a,b in zip(xs, xs[1:])))


def card_label(card):
    return (card["name"] or "待识别") + (f' Lv.{card["level"]}' if card["level"] else "")
