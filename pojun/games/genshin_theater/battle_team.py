"""Read the pre-combat team screen, without guessing the party from text."""
from __future__ import annotations

import re
from weakref import WeakKeyDictionary

from PIL import Image, ImageChops

from ...core.resolution_adapter import ResolutionAdapter
from .battle_detail import _advantages, _read_stage_effect, _recognize
from .roster_scan import _local_ocr, _strip


_last_lines = WeakKeyDictionary()


def _same_line(old, image):
    """Allow a drifting background behind unchanged bright text, never a new stroke."""
    delta = ImageChops.difference(old, image).getextrema()[1]
    if delta <= 16:
        return True
    if delta > 48 or old.getextrema()[1] < 180:
        return False
    # A bright glyph disappearing into the dark panel changes the foreground
    # threshold even when the colors of the surrounding scenery have shifted.
    for before, after in ((old, image), (image, old)):
        highlights = before.point(lambda v: 255 if v > 145 else 0)
        dark = after.point(lambda v: 255 if v < 115 else 0)
        if ImageChops.darker(highlights, dark).getbbox():
            return False
    return True


def _read_lines(frame, boxes, ocr, *, blessing_boxes=()):
    if getattr(ocr, "_custom_fn", None) is not None:
        return [ocr.read_crop(frame.crop(b)) for b in boxes]
    ocr = ocr or _local_ocr()
    previous = _last_lines.get(ocr, {})
    current = {}
    changed = {}
    for b in boxes:
        image = frame.crop(b).convert("L")
        old = previous.get(b)
        # Compare to the actual recognized image, never accumulate small changes.
        if old and _same_line(old[0], image):
            current[b] = old
        else:
            # The recognizer scales every line to 48 px high. At 2560x1440
            # one blessing line otherwise becomes a 1344 px wide model input.
            if b in blessing_boxes and image.width >= 9*image.height and image.height >= 30:
                tile = frame.crop(b).convert("RGB").resize(
                    (round(image.width * .68), image.height), Image.Resampling.LANCZOS)
                changed[b] = image, (tile.width, tile.height, tile.tobytes())
            else:
                changed[b] = image, _strip(frame, b)
    if changed:
        results = _recognize(ocr, [strip for _, strip in changed.values()])
        for b, (image, strip) in changed.items():
            text = results.get(strip)
            if not text and strip[0] != image.width:
                full = _strip(frame, b)
                text = _recognize(ocr, [full]).get(full)
            if text:
                current[b] = (image, text)
    _last_lines[ocr] = current
    return [current[b][1] if b in current else "" for b in boxes]


def _number(text, pattern):
    match = re.search(pattern, text, re.I)
    return int(match[1]) if match else None


def _opponent_title_offset(frame, layout, ocr):
    """Find horizontal strokes first, then OCR only plausible heading lines."""
    import numpy as np
    area = layout.map_ref(1344*.75, 600*.75, 1600*.75, 960*.75).as_tuple()
    band = frame.resize((256,360), Image.Resampling.BILINEAR, area).convert("RGB")
    ink = np.asarray(band.convert("L")) >= 168
    rows = (ink.sum(axis=1) >= 4) & (ink.sum(axis=1) <= 180)
    # Join small gaps within Chinese characters. Reject icons and long blocks.
    spans = re.finditer("1+", "".join("1" if v else "0" for v in
                                      np.convolve(rows, np.ones(5), mode="same")))
    strips = {}
    for span in spans:
        top, bottom = span.span()
        if not 23 <= bottom-top <= 49:
            continue
        cols = np.flatnonzero(ink[top:bottom].any(axis=0))
        if len(cols) < 52 or not 95 <= cols[-1]-cols[0] <= 168:
            continue
        rect = (max(0,int(cols[0])-7), max(0,top-5), min(256,int(cols[-1])+8), min(360,bottom+5))
        strips[_strip(band,rect)] = 600 + (top+bottom)//2 - 750
    if strips:
        values = _recognize(ocr or _local_ocr(), list(strips))
        hits = [dy for key,dy in strips.items() if "".join(values.get(key,"").split())=="对手阵容"]
        if len(hits) == 1:
            return hits[0]
    return None


def opponent_offset(frame: Image.Image, ocr=None) -> int | None:
    """Locate the white info disc on the opponent header, in 1440p units."""
    layout = ResolutionAdapter(*frame.size)
    box = layout.map_ref(2293*.75, 706*.75, 2300*.75, 880*.75).as_tuple()
    stripe = frame.resize((1,174), Image.Resampling.BILINEAR, box).convert("L")
    runs = re.finditer("1+", "".join("1" if v >= 155 else "0" for v in stripe.tobytes()))
    for run in runs:
        if run.start() == 0 or run.end() == 174:
            continue
        center = 706 + round((run.start()+run.end())/2)
        if 736 <= center <= 850 and 30 <= run.end()-run.start() <= 58:
            return 0 if abs(center-750) <= 2 else center-750
    return _opponent_title_offset(frame, layout, ocr)


def read_battle_team(frame: Image.Image, ocr=None, *, on_panel=None) -> dict | None:
    if frame.width < 640 or frame.height < 360:
        return None
    layout = ResolutionAdapter(*frame.size)

    def box(x1, y1, x2, y2, anchor="center"):
        return layout.map_ref(x1*.75, y1*.75, x2*.75, y2*.75, anchor=anchor).as_tuple()

    def light(*rect):
        return frame.crop(box(*rect)).convert("L").resize((1, 1)).getpixel((0, 0))

    # Exactly one of 演出目标 / 舞台效果 is selected in the upper right.
    goals = light(1382, 176, 1501, 209)
    stage = light(1890, 176, 2007, 209)
    if (max(goals, stage) < 166 or min(goals, stage) > 105 or light(430, 477, 700, 510) > 127
            or opponent_offset(frame, ocr) is None):
        return None
    if on_panel is not None:
        on_panel()

    def line(x1, y1, x2, y2, limit):
        # Objectives and bonus values can be longer than the first act's.
        left, top, right, bottom = box(x1, y1, x2, y2)
        end = box(x1, y1, limit, y2)[2]
        tail = frame.crop((right, top, end, bottom)).convert("RGB").getchannel("R")
        ink = tail.point(lambda v: 255 if v > 188 else 0).getbbox()
        if ink:
            right = min(end, right + ink[2] + round((bottom-top) / 4))
        return left, top, right, bottom

    boxes = [box(186, 21, 307, 68, "top_left"), box(185, 68, 403, 106, "top_left"),
             box(183, 169, 332, 214), box(186, 469, 364, 516), box(1368, 986, 1510, 1031),
             line(1381, 902, 1620, 952, 2350), box(186, 336, 1250, 374), line(185, 371, 599, 406, 1250),
             line(185, 405, 713, 443, 1250)]
    boxes.extend(box(x, 256, x+100, 303) for x in (317, 592, 867))
    if goals > stage:
        boxes.extend([line(1501, 255, 1711, 304, 2350), line(1503, 318, 1989, 367, 2350),
                      box(1420, 257, 1475, 299)])
    texts = [re.sub(r"\s+", "", s) for s in _read_lines(frame, boxes, ocr, blessing_boxes=boxes[6:9])]
    act, title, blessing, available, party, advantage = texts[:6]
    if (sum((blessing == "辉彩祝福", available == "可出战角色", party == "参演角色")) < 2
            or not title.startswith("战斗")):
        return None
    effect = "".join(texts[6:9])
    objective, challenge, reward = texts[12:] if goals > stage else ("", "", "")
    star = re.search(r"明星挑战[」】]?(.+)", challenge)
    result = {
        "title": title, "act": _number(act, r"^第([1-9]\d?)幕$"),
        "objective": objective or None, "star_challenge": star[1] if star else None,
        "star_seconds": _number(star[1], r"(\d{1,3})秒") if star else None,
        "advantage": _advantages(advantage),
        "reward": _number(reward, r"^(\d{1,5})$"),
        "blessing_level": _number(effect, r"祝福等级(\d{1,2})"),
        "blessing_levels": [_number(s, r"^Lv\.?(\d{1,2})$") for s in texts[9:12]],
        "blessing_effect": effect or None,
    }
    if stage > goals:
        result["stage_effect"] = _read_stage_effect(frame, box(1350, 238, 2360, 704), ocr, dark=True)
    return result
