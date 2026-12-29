"""Read the active 演出详情 or 舞台效果 tab of a theater battle card."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from PIL import Image

from ...core.resolution_adapter import ResolutionAdapter
from .roster_scan import _local_ocr, _recognize as _recognize_batch, _strip


@lru_cache(maxsize=4)
def _parallel_lines(ocr, lines):
    # Initialize once before concurrent inference. Each _recognize_batch call
    # copies the recognizer and uses the same single-threaded ONNX session.
    ocr._ensure_rapid()
    if ocr._rapid is None:
        return {}

    def read_one(line):
        return _recognize_batch(ocr, [line]).get(line, "")

    # Do not pad short labels to the width of the entire blessing paragraph.
    # Start the longest lines first to overlap them with the shorter labels.
    with ThreadPoolExecutor(max_workers=min(4, len(lines)), thread_name_prefix="battle-ocr") as pool:
        return dict(zip(lines, pool.map(read_one, lines)))


def _recognize(ocr, strips):
    lines = tuple(sorted(dict.fromkeys(strips), key=lambda s: s[0] / s[1], reverse=True))
    if len(lines) < 2:
        return _recognize_batch(ocr, lines)
    return _parallel_lines(ocr or _local_ocr(), lines)


def _pages(frame, box):
    """The active diamond is dark. Inactive diamonds are light with a gold rim."""
    band = frame.crop(box(1100, 60, 1460, 68)).convert("L").resize((360, 1))
    row = bytes(1 if value < 214 else 0 for value in band.tobytes())
    # Animated decorations can touch the crop edges while changing tabs.
    marks = [(m.start() + m.end()) // 2 for m in re.finditer(b"\x01+", row)
             if m.start() > 0 and m.end() < len(row) and 15 <= m.end() - m.start() <= 32]
    marks = [x for x in marks if abs((x - 180 + 12) % 24 - 12) <= 4]
    if (not marks or abs(marks[0] + marks[-1] - 360) > 6
            or any(abs(b - a - 48) > 4 for a, b in zip(marks, marks[1:]))):
        return None, None
    active = [i for i, x in enumerate(marks, 1) if band.getpixel((x, 0)) < 115]
    return active[0] if len(active) == 1 else None, len(marks)


def _number(text):
    return int(text) if re.fullmatch(r"\d{1,5}", text) else None


def _read_stage_effect(frame, rect, ocr, *, dark):
    """Return '' for a visibly blank panel, None for unreadable ink, or observed lines."""
    panel = frame.crop(rect).convert("RGB")
    # Light text on the dark team panel, dark text on a light detail panel.
    # Include orange highlights, which differ most in their red/green channels.
    if dark:
        ink = panel.getchannel("R").point(lambda v: 255 if v > 175 else 0)
    else:
        ink = panel.getchannel("G").point(lambda v: 255 if v < 199 else 0)
    if ink.getbbox() is None:
        return ""
    scale = min(frame.width / 2560, frame.height / 1440)
    boxes = []
    for run in re.finditer(b"\x01+", bytes(ink.getprojection()[1])):
        y1, y2 = run.span()
        if y2 - y1 < 10 * scale:
            continue
        if y2 - y1 > 60 * scale:
            return None
        x1, _, x2, _ = ink.crop((0, y1, ink.width, y2)).getbbox()
        pad = max(2, round(7 * scale))
        boxes.append((max(0, x1-pad), max(0, y1-pad), min(panel.width, x2+pad),
                      min(panel.height, y2+pad)))
    if not boxes:
        return None
    if getattr(ocr, "_custom_fn", None) is not None:
        texts = [ocr.read_crop(panel.crop(b)) for b in boxes]
    else:
        strips = [_strip(panel, b) for b in boxes]
        batch = _recognize(ocr, strips)
        texts = [batch.get(s, "") for s in strips]
    return "\n".join(texts) if all(texts) else None


def _advantages(text):
    """Preserve adjacent badges even when OCR joins them without spaces."""
    labels = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]+?(?:优势|有利)", text)
    return "、".join(dict.fromkeys(labels)) or None


def read_battle_detail(frame: Image.Image, ocr=None) -> dict | None:
    if frame.width < 640 or frame.height < 360:
        return None
    layout = ResolutionAdapter(*frame.size)

    def box(x1, y1, x2, y2, anchor="center"):
        return layout.map_ref(x1*.75, y1*.75, x2*.75, y2*.75, anchor=anchor).as_tuple()

    def light(*rect):
        return frame.crop(box(*rect)).convert("L").resize((1, 1)).getpixel((0, 0))

    # The selected tab is dark. Confirm the active label via OCR below.
    left_tab = light(1360, 314, 1500, 347)
    right_tab = light(1930, 314, 2070, 347)
    stage = right_tab < left_tab
    if (min(left_tab, right_tab) > 108 or max(left_tab, right_tab) < 170
            or light(1690, 545, 2100, 598) < 193):
        return None

    def line(y1, y2, start=1472, end=2390):
        # Keep all visible text without feeding hundreds of empty pixels to OCR.
        left, top, right, bottom = box(start, y1, end, y2)
        crop = frame.crop((left, top, right, bottom)).convert("L")
        ink = crop.point(lambda v: 255 if v < 193 else 0).getbbox()
        if ink:
            right = min(right, left + ink[2] + round(crop.height / 4))
        return left, top, right, bottom

    # Titles of different lengths share a center, with small decorative
    # symbols on either side. The short-title crop clips both ends of a
    # longer heading, causing the subsequent screen check to fail.
    title_box = box(1760, 209, 2018, 273)
    heading = frame.resize((600, 64), Image.Resampling.BILINEAR,
                           box(1588, 209, 2188, 273)).convert("L")
    ink = bytes(heading.point(lambda v: 255 if v < 132 else 0).getprojection()[0])
    spans = []
    for match in re.finditer(b"\x01+", ink):
        if spans and match.start()-spans[-1][1] <= 28:
            spans[-1][1] = match.end()
        else:
            spans.append(list(match.span()))
    for start, stop in spans:
        if stop-start > 100 and abs(start+stop-600) < 18:
            title_box = box(1588+start-13, 209, 1588+stop+13, 273)
            break
    boxes = [title_box]
    badges = line(983, 1032, 1348, 2350)
    if stage:
        boxes.extend([box(2098, 306, 2247, 354), badges])
    else:
        boxes.extend([box(1530, 306, 1677, 353), line(387, 436), line(447, 497),
                      badges, box(1390, 389, 1449, 433)])
    boxes.append(box(2264, 40, 2342, 86, "top_right"))
    if getattr(ocr, "_custom_fn", None) is not None:
        texts = [ocr.read_crop(frame.crop(b)) for b in boxes]
    else:
        strips = [_strip(frame, b) for b in boxes]
        batch = _recognize(ocr, strips)
        texts = [batch.get(s, "") for s in strips]
    texts = [re.sub(r"\s+", "", s) for s in texts]
    if stage:
        title, detail, advantage, flowers = texts
        objective = challenge = reward = ""
    else:
        title, detail, objective, challenge, advantage, reward, flowers = texts
    if not title.startswith("战斗") or detail != ("舞台效果" if stage else "演出详情"):
        return None
    star = re.search(r"明星挑战[」】]?(.+)", challenge)
    seconds = re.search(r"(\d{1,3})秒", star[1]) if star else None
    page, pages = _pages(frame, box)
    result = {
        "title": title, "detail": detail, "objective": objective or None,
        "star_challenge": star[1] if star else None, "star_seconds": int(seconds[1]) if seconds else None,
        "advantage": _advantages(advantage),
        "reward": _number(reward), "flowers": _number(flowers), "page": page, "pages": pages,
    }
    if stage:
        result["stage_effect"] = _read_stage_effect(frame, box(1325, 380, 2450, 794), ocr, dark=False)
    return result
