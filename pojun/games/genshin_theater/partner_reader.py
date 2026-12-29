"""Read the open partner event page, never the menu behind it."""
from __future__ import annotations

import re

from PIL import Image

from ...core.resolution_adapter import ResolutionAdapter
from .roster_scan import _recognize, _strip


def _number(text, pattern):
    m = re.search(pattern, text)
    return int(m.group(1)) if m else None


def _element_icons(frame, box):
    """Locate colored element icons before reading their neighboring multipliers."""
    import numpy as np

    region = frame.resize((950, 45), Image.Resampling.BILINEAR,
                          box(1450, 1110, 2400, 1155)).convert("HSV")
    a = np.asarray(region)
    mask = a[:, :, 1] > 115
    bands = mask.sum(axis=0) >= 10
    edges = np.flatnonzero(np.diff(np.r_[False, bands, False])).reshape(-1, 2)
    for left, right in edges:
        if not 25 <= right - left <= 39:
            continue
        hue = a[:, left:right, 0][mask[:, left:right]]
        key = next((k for lo, hi, k in ((0, 19, "火"), (23, 37, "岩"), (46, 78, "草"),
                                       (91, 117, "风"), (120, 136, "冰"), (138, 161, "水"),
                                       (174, 207, "雷")) if lo <= np.median(hue) <= hi), None)
        if key:
            yield key, 1450 + int((left + right) // 2)


def read_partner_detail(frame: Image.Image, ocr=None) -> dict | None:
    if frame.width < 640 or frame.height < 360:
        return None
    layout = ResolutionAdapter(*frame.size)

    def box(x1, y1, x2, y2, anchor="center"):
        return layout.map_ref(x1*.75, y1*.75, x2*.75, y2*.75, anchor=anchor).as_tuple()

    # Top-right currency emblem and the dark confirmation button. Check these
    # cheap cues before initializing OCR on a combat or ordinary menu frame.
    rose = frame.crop(box(2212, 47, 2242, 76, "top_right")).convert("RGB").resize((1, 1)).getpixel((0, 0))
    if rose[2] - rose[1] < 36 or rose[2] - rose[0] < 20:
        return None
    button = frame.crop(box(1710, 1261, 1795, 1310)).convert("L").resize((1, 1))
    if button.getpixel((0, 0)) > 120:
        return None
    icons = list(_element_icons(frame, box))
    start = icons[0][1] - 347 if icons else 1560
    boxes = [box(1720, 545, 2052, 616), box(1434, 646, 1637, 697), box(1930, 646, 2060, 697),
             box(start, 1109, start+136, 1159), box(2255, 41, 2341, 85, "top_right"),
             box(1882, 1181, 1957, 1228), box(1373, 921, 1572, 968)]
    boxes.extend(box(x+23, 1110, x+70, 1155) for _, x in icons)
    def read(boxes):
        if getattr(ocr, "_custom_fn", None) is not None:
            return [ocr.read_crop(frame.crop(b)) for b in boxes]
        strips = [_strip(frame, b) for b in boxes]
        batch = _recognize(ocr, strips)
        return [batch.get(s, "") for s in strips]

    title, draw, choose, count, amount, price, label, *counts = [re.sub(r"\s+", "", s) for s in read(boxes)]
    if "伙伴" not in title:
        return None
    rule = draw + choose
    if ("待命角色" not in label or not re.search(r"随机的?\d+名", draw)
            or not re.search(r"选择\d+名", choose)):
        rule = re.sub(r"\s+", "", read([box(1434, 644, 2347, 697)])[0])
    if "待命角色" not in label and "待命角色" not in rule:
        return None
    if not re.search(r"剩余\d+名", count):
        count = re.sub(r"\s+", "", read([box(start-20, 1109, start+315, 1159)])[0])
    elements = {key: _number(text, r"^[xX×✕](\d{1,2})$") for (key, _), text in zip(icons, counts)}
    return {
        "title": title, "draw": _number(rule, r"随机的?(\d{1,2})名"),
        "choose": _number(rule, r"选择(\d{1,2})名"),
        "available": _number(count, r"剩余(\d{1,2})名"),
        "flowers": _number(amount, r"^(\d{1,5})$"),
        "cost": _number(price, r"^[－−-]?(\d{1,4})$"),
        "elements": elements or None,
    }
