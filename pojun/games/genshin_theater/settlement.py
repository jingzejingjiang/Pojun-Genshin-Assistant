"""Read a successful performance's visible reward choices, without changing run state."""

from __future__ import annotations

import re

from PIL import Image

from ...core.resolution_adapter import ResolutionAdapter
from .roster_scan import _identify, _level, _recognize, _strip


def _available(frame, box):
    import numpy as np

    from .partner_portraits import _identify as identify_sides, _vigor

    bolts = np.asarray(frame.resize((2560, 28), Image.Resampling.BILINEAR,
                                    box(0, 684, 2560, 712)).convert("RGB"))
    phases = []
    for offset in (0, 48):
        found = {}
        for i in range(-10, 11):
            x = 1280 + offset + 96 * i
            # A half-pitch misalignment can see a bolt from each neighbour.
            local = bolts[:, x - 44:x + 44].copy()
            local[:, :18] = local[:, -18:] = 0
            count = int(_vigor(local, 44))
            if count:
                found[x] = count
        phases.append(found)
    found = max(phases, key=len)
    while found and min(found) + max(found) != 2560:
        found.pop(max(found, key=lambda x: abs(x - 1280)))
    if not found:
        return []
    xs = range(min(found), max(found) + 1, 96)
    # Reuse the masked battle gallery, normalizing each small circle separately
    # to avoid drifting across a long row and to ignore the overlaid bolts.
    row = np.concatenate([
        np.asarray(frame.resize((132, 132), Image.Resampling.BILINEAR,
                                box(x - 58, 582, x + 58, 698)).convert("RGB"))
        for x in xs
    ], axis=1)
    names = identify_sides(row[1:], [66 + 132 * i for i in range(len(xs))], "battle")
    return [dict(name=name, vigor=found.get(x)) for x, name in zip(xs, names)]


def read_settlement(frame: Image.Image, ocr=None) -> dict | None:
    """Return information for display only; the run's result gate owns progression."""
    if frame.width < 640 or frame.height < 360:
        return None
    layout = ResolutionAdapter(*frame.size)

    def box(x1, y1, x2, y2):
        return layout.map_ref(x1 * .75, y1 * .75, x2 * .75, y2 * .75).as_tuple()

    low, high = frame.crop(box(1084, 223, 1476, 338)).convert("L").getextrema()
    if low > 125 or high < 208:
        return None
    import numpy as np

    # White title glyphs should span all four quarters of the centered heading.
    heading = np.asarray(frame.resize((96, 30), Image.Resampling.BILINEAR,
                                      box(1084, 223, 1476, 338)).convert("L"))
    if any((part > 187).mean() < .065 for part in np.hsplit(heading, 4)):
        return None
    band = frame.resize((1920, 26), Image.Resampling.BILINEAR,
                        box(320, 991, 2240, 1017)).convert("L")
    lit = np.asarray(band).mean(axis=0) > 145
    edges = np.flatnonzero(np.diff(np.r_[False, lit, False])).reshape(-1, 2)
    runs = []
    for a, b in edges:
        if runs and a - runs[-1][1] < 12:
            runs[-1][1] = b
        else:
            runs.append([a, b])
    xs = [320 + int((a + b) // 2) for a, b in runs if 128 <= b - a <= 148]
    regions = [box(1084, 223, 1476, 338), box(1118, 351, 1436, 407),
               box(970, 742, 1586, 790)]
    if xs:
        regions.extend(box(x - 43, 989, x + 43, 1019) for x in xs)
    else:
        # The recruitment transition can have zero visible level labels too.
        # Require both first-screen buttons and the performed-party heading.
        regions.extend([box(1200, 530, 1360, 582), box(964, 1160, 1140, 1220),
                        box(1480, 1160, 1620, 1220)])
    if getattr(ocr, "_custom_fn", None) is not None:
        results = [ocr.read_crop(frame.crop(r)) for r in regions]
    else:
        strips = [_strip(frame, r) for r in regions]
        texts = _recognize(ocr, strips)
        results = [texts.get(s, "") for s in strips]
    title, timing, rule, *labels = [re.sub(r"\s+", "", v) for v in results]
    if title != "演出成功" or "消耗时间" not in timing:
        return None
    elapsed = re.search(r"(\d{1,3})[:：]([0-5]\d)", timing)
    count = re.search(r"选择(一|两|二|三|\d+)名待命角色", rule)
    choose = None
    if count:
        token = count[1]
        choose = int(token) if token.isdigit() else {"一": 1, "两": 2, "二": 2, "三": 3}[token]
    cards = []
    for x, level in zip(xs, labels):
        tile = frame.resize((115, 115), Image.Resampling.BILINEAR, box(x-70, 847, x+71, 988))
        cards.append(dict(name=_identify(tile.convert("RGB").tobytes()), level=_level(level)))
    result = dict(title=title, time=f"{elapsed[1]}:{elapsed[2]}" if elapsed else None,
                  cards=cards, available_cards=_available(frame, box), choose=choose,
                  complete=bool(cards) and abs(xs[0] + xs[-1] - 2560) < 20
                  and all(149 <= b-a <= 169 for a, b in zip(xs, xs[1:])))
    if not xs and "待命角色" not in rule and labels == ["演出阵容", "重新演出", "下一步"]:
        result["next_only"] = True
    return result
