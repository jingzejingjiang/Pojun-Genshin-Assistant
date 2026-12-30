"""Local event-card OCR. Preserve the original horizontal choice positions."""
from __future__ import annotations

import re

from PIL import Image

from ...core.resolution_adapter import ResolutionAdapter
from .roster_scan import _recognize, _strip


_ACT = re.compile(r"第([0-9]{1,2}|[一二三四五六七八九十]|十一|十二)幕")
_NUMBERS = ("", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二")
_EVENT = ("战斗事件", "伙伴事件", "辉彩祝福", "奇妙助益", "神秘收获", "精英事件", "首领事件")
_HEADER = ("选择事件", "事件选择", "演出事件", "演出选择")


def _parse_act(header):
    match = _ACT.search(header)
    if not match:
        return None
    word = match[1]
    value = int(word) if word.isdigit() else _NUMBERS.index(word)
    return value if 1 <= value <= 12 else None


def _card_columns(frame, layout):
    """Find two to four separated, similarly sized card faces in the center."""
    import numpy as np

    area = layout.map_ref(0, 0, 1920, 1080).as_tuple()
    gray = np.asarray(frame.resize((320, 180), Image.Resampling.BOX, area).convert("L"))
    for y1, y2 in ((48, 128), (80, 125), (43, 77)):
        line = np.median(gray[y1:y2], axis=0)
        lo, hi = np.percentile(line, (12, 85))
        if hi - lo < 32:
            continue
        mask = np.convolve((line > (lo + hi) / 2).astype(int), np.ones(5), "same") >= 3
        edges = np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)
        columns = [(int(a)*6, int(b)*6) for a, b in edges if 34 <= b-a <= 88]
        if not 2 <= len(columns) <= 4:
            continue
        widths = [b-a for a, b in columns]
        if max(widths) > min(widths)*1.32 or abs(columns[0][0]+columns[-1][1]-1920) > 260:
            continue
        pitches = np.diff([a+b for a, b in columns])
        if max(pitches) <= min(pitches)*1.16:
            return columns
    return []


def _text_strip(frame, box):
    """Trim blank side margins: long blank prefixes produce spurious glyphs."""
    import numpy as np

    left, top, right, bottom = box.as_tuple()
    data = np.asarray(frame.crop(box.as_tuple()).convert("L"), dtype=np.int16)
    xs = np.flatnonzero(np.ptp(data, axis=0) > 50)
    pad = round((bottom-top)*.16)
    if len(xs) > 4:
        right = min(right, left+int(xs[-1])+1+pad)
        left = max(left, left+int(xs[0])-pad)
    return _strip(frame, (left, top, right, bottom))


def _read(frame, layout, columns, ocr):
    boxes = [
        layout.map_ref(130, 15, 480, 75, anchor="top_left"),
        layout.map_ref(725, 32, 1195, 94),
        layout.map_ref(780, 95, 1140, 152),
    ]
    for y in (330, 290, 402, 564, 640):
        boxes.extend(layout.map_ref(left+8, y-27, right-8, y+27) for left, right in columns)
    strips = [_text_strip(frame, b) for b in boxes]
    if getattr(ocr, "_custom_fn", None) is not None:
        texts = [ocr.read_crop(frame.crop(b.as_tuple())) for b in boxes]
    else:
        result = _recognize(ocr, strips)
        texts = [result.get(s, "") for s in strips]
    return [re.sub(r"\s+", "", text).strip("·•|") for text in texts]


def _price_row(frame, layout):
    """The field layout has rose emblems on a light ground above each title."""
    import cv2
    import numpy as np

    def has_rose(x):
        b = layout.map_ref(x-35, 640, x-10, 665)
        a = np.asarray(frame.crop(b.as_tuple()).convert("RGB"), dtype=np.int16)
        r, g, blue = (a[:, :, i] for i in range(3))
        return ((blue-g > 45) & (blue > 130) & (blue-r > 30)).mean() > .25

    def has_face(x):
        # The card art and dark frame are present even when the hover
        # animation hides the price icon. Empty page margins are pale.
        b = layout.map_ref(x-115, 280, x+115, 765)
        pixels = np.asarray(frame.resize((48, 96), Image.Resampling.BOX, b.as_tuple()).convert("L"))
        return pixels.std() > 32 and (pixels < 145).mean() > .06

    # A side entrance can shift the entire row. Locate the small currency
    # emblems rather than counting the entrance artwork as a selectable card.
    area = layout.map_ref(0, 629, 1920, 671)
    row = frame.resize((1920, 42), Image.Resampling.BOX, area.as_tuple())
    r, g, blue = np.asarray(row.convert("RGB"), dtype=np.int16).transpose(2,0,1)
    mask = ((blue-g > 45) & (blue > 130) & (blue-r > 30)).astype("uint8")
    marks = sorted(float(x+w/2+24) for x,y,w,h,size in cv2.connectedComponentsWithStats(mask)[2][1:]
                   if 18 <= w <= 34 and 17 <= h <= 32 and 13 <= y+h/2 <= 29 and size >= 180)
    pitch = 345
    if 4 <= len(marks) <= 8:
        # Animated art in a side portal can add another purple component.
        # Accept only a unique, full set of four regularly spaced rose marks.
        from itertools import combinations
        rows = [list(row) for row in combinations(marks,4)
                if all(abs(x-row[0]-i*pitch)<12 for i,x in enumerate(row))]
        if len(rows)==1:
            marks = rows[0]
    if 2 <= len(marks) <= 4:
        indices = [round((x-marks[0])/pitch) for x in marks]
        origin = float(np.median([x-i*pitch for x,i in zip(marks,indices)]))
        if (len(set(indices)) == len(indices) and indices[-1] < 4
                and abs(origin+indices[-1]*pitch/2-960) > 12
                and all(abs(x-origin-i*pitch) < 12 for x,i in zip(marks,indices))):
            centers = [origin+i*pitch for i in range(indices[-1]+1)]
            def extra_face(x):
                if not 130 <= x <= 1790 or not has_face(x):
                    return False
                # A free/hovered card still has a pale label with dark text.
                box = layout.map_ref(x-95, 679, x+95, 716)
                label = np.asarray(frame.crop(box.as_tuple()).convert("L"))
                return (label > 160).mean() > .50 and (label < 105).mean() > .015
            if all(i in indices or extra_face(x) for i,x in enumerate(centers)):
                if len(centers) < 4 and extra_face(centers[0]-pitch):
                    centers.insert(0,centers[0]-pitch)
                if len(centers) < 4 and extra_face(centers[-1]+pitch):
                    centers.append(centers[-1]+pitch)
                if all(has_face(x) for x in centers):
                    return centers

    for count in (4, 3, 2):
        centers = [960 + (i-(count-1)/2)*345 for i in range(count)]
        # Hovering floods one emblem with gold. The two inner slots of a
        # four-card row coincide with a two-card row, so prefer 3/4 evidence.
        hits = sum(has_rose(x) for x in centers)
        if hits >= (3 if count == 4 else count):
            return centers
        if count == 4 and hits == 2 and any(has_face(x) for x in centers[::3]):
            # Try all four or reject the whole frame. Never convert the two
            # interior positions to 1 and 2 while another card is visible.
            return centers
    return []


def _blessing_boxes(layout):
    return [layout.map_ref(x-32,83,x+36,119) for x in (707,899,1091,1283)]


def _field_events(frame, layout, centers, ocr):
    boxes = [layout.map_ref(x-103, 679, x+103, 716) for x in centers]
    # Keep the sign but exclude the purple rose. Its left edge can otherwise
    # be recognized as an extra glyph and invalidate a perfectly legible cost.
    boxes += [layout.map_ref(x-8, 635, x+58, 670) for x in centers]
    boxes += [layout.map_ref(925, 882, 995, 918),
              layout.map_ref(1639, 81, 1699, 122, anchor="top_right")]
    extra = {}
    if getattr(ocr, "_custom_fn", None) is not None:
        texts = [ocr.read_crop(frame.crop(b.as_tuple())) for b in boxes]
    else:
        from .battle_detail import _recognize as parallel_lines
        strips = [_text_strip(frame, b) for b in boxes]
        ranks = [_text_strip(frame, b) for b in _blessing_boxes(layout)]
        result = parallel_lines(ocr, strips + ranks)
        levels = [re.fullmatch(r"Lv\.?([0-9]{1,2})",result.get(s,"").replace(" ",""),re.I) for s in ranks]
        if all(levels):
            total, *tracks = [int(m[1]) for m in levels]
            extra.update(blessing_level=total, blessing_levels=tracks)
        texts = [result.get(s, "") for s in strips]
    texts = [re.sub(r"\s+", "", s).strip("、，。|,.") for s in texts]
    n = len(centers)
    options = [re.sub(r"[^一-鿿a-zA-Z0-9]+$", "", t) for t in texts[:n]]
    if any(len(re.findall(r"[一-鿿]", s)) < 2 for s in options):
        return None
    costs = []
    for s in texts[n:2*n]:
        s = s.translate(str.maketrans("＋－−", "+--"))
        costs.append(int(s) if re.fullmatch(r"[+-]\d{1,4}", s) else None)
    if None in costs and getattr(ocr, "_custom_fn", None) is None:
        # Centered text replaces the rose and number on zero-cost cards.
        missing = {i:_text_strip(frame,layout.map_ref(x-43,634,x+43,670))
                   for i,x in enumerate(centers) if costs[i] is None}
        retry = _recognize(ocr, missing.values())
        for i, strip in missing.items():
            if retry.get(strip,"").replace(" ","") == "免费":
                costs[i] = 0
    act = _parse_act(texts[-2])
    if not act and sum(c is not None for c in costs) < 2:
        return None
    return {"options": options, "act": act, "costs": costs,
            "flowers": int(texts[-1]) if re.fullmatch(r"\d{1,5}", texts[-1]) else None,
            "header": texts[-2], "backend": "local-event-batch", **extra}


def _width_anchored_layout(frame: Image.Image, layout: ResolutionAdapter):
    """Fallback layout for width-scaled windowed frames slightly wider than 16:9.

    For example, a maximized/borderless 2560x1368 window on a 1440p monitor
    scales UI by ``width / 1920`` with origin ``(0, 0)`` rather than shrinking
    by ``height / 1080`` with horizontal letterboxing.
    """
    if not (1.79 <= layout.aspect < 2.1):
        return None
    sx = frame.width / 1920.0
    virtual = ResolutionAdapter(frame.width, round(1080.0 * sx))

    class _ClampedLayout:
        def map_ref(self, rx1, ry1, rx2, ry2, *, anchor="center"):
            box = virtual.map_ref(rx1, ry1, rx2, ry2, anchor=anchor)
            return layout._clamp(box.x1, box.y1, box.x2, box.y2)

    return _ClampedLayout()


def _resolve_price_layout(frame: Image.Image, layout: ResolutionAdapter):
    """Return ``(effective_layout, card_centers)`` trying standard then width-scaled layout."""
    centers = _price_row(frame, layout)
    if centers:
        return layout, centers
    alt = _width_anchored_layout(frame, layout)
    if alt is not None:
        centers = _price_row(frame, alt)
        if centers:
            return alt, centers
    return layout, []


def visible_events(frame, layout, ocr, cache, force=False):
    """Check the labels, icons, prices, act and balance, ignoring animated art."""
    from PIL import ImageChops
    layout, centers = _resolve_price_layout(frame, layout)
    if not centers:
        return None
    regions = [layout.map_ref(x-116, 535, x+116, 716) for x in centers]
    regions += _blessing_boxes(layout)
    regions += [layout.map_ref(925,882,995,918),layout.map_ref(1639,81,1699,122,anchor="top_right")]
    tiles = [frame.crop(r.as_tuple()).convert("L") for r in regions]
    old = cache.get("tiles", ())
    same_layout = (len(old)==len(tiles) and len(cache.get("centers",()))==len(centers)
                   and all(abs(a-b)<2 for a,b in zip(cache["centers"],centers)))
    if not force and same_layout and all(
            a.size==b.size and ImageChops.difference(a,b).getextrema()[1] < 18
            for a,b in zip(old,tiles)):
        return cache["events"].copy()
    result = _field_events(frame,layout,centers,ocr)
    if not force and same_layout and result and old[-1].size == tiles[-1].size:
        # The flower graphic pulses independently of the balance. Retain a
        # confirmed number only when the digit ink itself is unchanged.
        import numpy as np
        before, after = (np.asarray(t)<105 for t in (old[-1],tiles[-1]))
        if before.any() and (before != after).mean() < .009:
            result["flowers"] = cache["events"]["flowers"]
    if result and result["act"] and result["flowers"] is not None and None not in result["costs"]:
        cache.update(tiles=tiles,events=result.copy(),centers=centers)
    return result


def blessing_changes(previous, current):
    """Infer a purchase only when both the balance and one branch agree."""
    if not previous or not current.get("act") or previous.get("act") != current["act"]:
        return None
    a,b = previous.get("blessing_levels"),current.get("blessing_levels")
    if not a or not b or len(a)!=len(b) or not all(type(x) is int for x in [*a,*b]):
        return None
    delta = [y-x for x,y in zip(a,b)]
    if delta.count(1)!=1 or sum(abs(x) for x in delta)!=1:
        return None
    if any(type(s.get("flowers")) is not int for s in (previous,current)):
        return None
    change = current["flowers"] - previous["flowers"]
    if change>=0:
        return None
    options = [label for label,cost in zip(previous.get("options",[]),previous.get("costs",[]))
               if cost==change and label not in current.get("options",[]) and "·" in label
               and not label.startswith(("伙伴","战斗"))]
    if len(options)==1:
        return dict(branch=delta.index(1)+1,level=b[delta.index(1)],card=options[0])


def needs_event_recheck(previous, current):
    """A noisy single field is not yet a new decision. Entire new pages pass immediately."""
    if not previous or previous.get("act") != current.get("act"):
        return False
    old, new = previous["options"], current["options"]
    if len(new) != len(old):
        return len(new) < len(old)
    if new == old:
        return any(previous.get(k) != current.get(k) for k in ("costs","flowers","enemies","blessing_level","blessing_levels"))
    if any(previous.get(k) != current.get(k) for k in ("costs","enemies")):
        return False
    return sum(a!=b for a,b in zip(old,new)) == 1


def read_event_screen(frame: Image.Image, ocr=None) -> dict | None:
    if frame.width < 640 or frame.height < 360:
        return None
    layout = ResolutionAdapter(*frame.size)
    price_layout, centers = _resolve_price_layout(frame, layout)
    if centers:
        return _field_events(frame, price_layout, centers, ocr)
    columns = _card_columns(frame, layout)
    if not columns:
        return None
    texts = _read(frame, layout, columns, ocr)
    header = " ".join(texts[:3])
    if any(k in header for k in ("队伍配置", "难度选择", "助演阵容", "演出回顾", "演出结算")):
        return None
    count = len(columns)
    rows = [texts[i:i+count] for i in range(3, len(texts), count)]
    act = _parse_act(header)
    for row in rows:
        if any(len(re.findall(r"[一-鿿]", s)) < 2 or len(s) > 25 for s in row):
            continue
        hits = sum(any(word in s for word in _EVENT) for s in row)
        if hits < 2 and not any(word in header for word in _HEADER):
            continue
        if not hits and len(set(row)) < 2:
            continue
        return {"options": row, "act": act, "header": header, "backend": "local-event-batch",
                "costs": [None]*count, "flowers": None}
    return None
