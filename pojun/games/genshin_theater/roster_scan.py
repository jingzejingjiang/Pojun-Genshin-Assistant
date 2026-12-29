"""Read the visible standby grid on the theater team setup screen."""

from __future__ import annotations

import copy
import re
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from PIL import Image, ImageStat

from ...core.resolution_adapter import ResolutionAdapter


# Downsample the left panel for row detection only. The five columns stay
# fixed while rows move with scrolling, guest sections and the entry animation.
_COLUMNS = (72, 118.5, 165, 211.5, 258)
_TOP, _BOTTOM = 65, 320
_SIZE = 41


def _portrait_boxes(frame: Image.Image):
    import numpy as np

    layout = ResolutionAdapter(*frame.size)
    panel = layout.map_ref(0, 3 * _TOP, 300 * 3, 3 * _BOTTOM)
    reduced = frame.resize((300, _BOTTOM - _TOP), Image.Resampling.BOX, panel.as_tuple())
    pixels = np.asarray(reduced.convert("RGB"))
    low = pixels.min(axis=2)
    ink = (low < 166) | (pixels.max(axis=2) - low > 44)
    # Require aligned portrait edges in at least two columns. Text, dividers
    # and the level labels occupy much shorter vertical runs than portraits.
    occupied = np.stack([
        ink[:, round(x) + 2:round(x) + 39].mean(axis=1) > 0.45
        for x in _COLUMNS
    ])
    bands = occupied.sum(axis=0) >= 2
    edges = np.flatnonzero(np.diff(np.r_[False, bands, False]))
    for top, end in edges.reshape(-1, 2):
        if not 36 <= end - top <= 51:
            continue
        # A selected card can merge with the green level marker above it.
        y = min(_BOTTOM - _SIZE, _TOP + max(int(top) + 1, int(end) - 42))
        for col, x in enumerate(_COLUMNS):
            if occupied[col, top:end].mean() < 0.45:
                continue
            yield layout.map_ref(3 * x, 3 * y, 3 * (x + _SIZE), 3 * (y + _SIZE)).as_tuple()


def _match_portrait(rgb: bytes) -> str:
    """Match one normalized tile with the original confidence and disabled checks."""
    import numpy as np

    from ...core.avatar_matcher import match_avatar

    bgr = np.frombuffer(rgb, dtype=np.uint8).reshape(115, 115, 3)[:, :, ::-1].copy()
    result = match_avatar(bgr)
    # Stronger than the generic icon threshold: compressed / clipped cards in
    # the scrolling grid can otherwise swap two similar portraits.
    if not result.matched or result.score < 0.79 or result.is_disabled or not result.character_key:
        return ""
    return str(result.character_key).strip()


class _PortraitCache:
    """Exact tiles first, then compare faces without card borders or vigor dots."""

    def __init__(self):
        self._lock = threading.Lock()
        self._faces = deque(maxlen=96)

    @lru_cache(maxsize=96)
    def __call__(self, rgb: bytes) -> str:
        from PIL import ImageChops

        sample = Image.frombytes("RGB", (115, 115), rgb).resize(
            (24, 20), Image.Resampling.BOX, (8, 8, 107, 91))
        with self._lock:
            for old, name in reversed(self._faces):
                # Check each channel, not just average brightness. Never use a
                # cache hit as the next reference or small changes could drift.
                if all(hi <= 6 for _, hi in ImageChops.difference(old, sample).getextrema()):
                    return name
        # Independent slots may infer concurrently on the same ONNX session.
        name = _match_portrait(rgb)
        if name:
            with self._lock:
                self._faces.append((sample, name))
        return name

    def cache_clear(self):
        with self._lock:
            self._faces.clear()
            self.__call__.cache_clear()

    def cache_info(self):
        return self.__call__.cache_info()


_identify = _PortraitCache()


def _visible(frame: Image.Image):
    if frame.width < 640 or frame.height < 360:
        return []
    names: dict[str, tuple] = {}
    try:
        for box in _portrait_boxes(frame):
            tile = frame.resize((115, 115), Image.Resampling.BILINEAR, box).convert("RGB")
            if ImageStat.Stat(tile.convert("L")).mean[0] < 80:
                continue  # disabled guests can remain coloured under the dark veil
            name = _identify(tile.tobytes())
            if name and name not in names:
                names[name] = box
    except (ImportError, OSError, RuntimeError, ValueError):
        # A lightweight installation may lack the optional local vision stack.
        return []
    return list(names.items())


def scan_roster(frame: Image.Image) -> list[str]:
    """Return confident, enabled portrait names in reading order, or [] for OCR fallback."""
    return [name for name, _ in _visible(frame)]


@lru_cache(maxsize=1)
def _local_ocr():
    from .card_ocr import LightweightCardOcr
    return LightweightCardOcr()


@lru_cache(maxsize=5)
def _read_strips(ocr, strips: tuple[tuple[int, int, bytes], ...]):
    """Run one local recognizer batch with neither page detection nor rotation."""
    import numpy as np

    if not strips:
        return ()
    ocr._ensure_rapid()
    # Do not change the shared OCR session's shape for the menu or cards.
    recognizer = copy.copy(ocr._rapid.text_rec)
    recognizer.rec_image_shape = [3, 48, 128]
    inputs = [
        np.frombuffer(data, dtype=np.uint8).reshape(h, w, 3)[:, :, ::-1].copy()
        for w, h, data in strips
    ]
    results, _ = recognizer(inputs)
    return tuple(str(text).strip() if score >= 0.85 else "" for text, score in results)


def _recognize(ocr, strips):
    try:
        # Many characters on one page have identical level labels.
        unique = tuple(dict.fromkeys(strips))
        return dict(zip(unique, _read_strips(ocr or _local_ocr(), unique)))
    except (ImportError, AttributeError, RuntimeError, TypeError, ValueError, OSError):
        return {}


def _strip(frame, box):
    crop = frame.crop(box).convert("RGB")
    return crop.width, crop.height, crop.tobytes()


def _level(text: str) -> int | None:
    match = re.fullmatch(r"Lv\.?\s*([1-9]\d{0,2})", text, re.IGNORECASE)
    return int(match[1]) if match and int(match[1]) <= 100 else None


@lru_cache(maxsize=8)
def _level_groups(labels):
    """Group visually identical level strips despite fractional column spacing."""
    import numpy as np

    indices, examples = [], []
    for i, (width, height, data) in enumerate(labels):
        gray = Image.frombytes("RGB", (width, height), data).convert("L")
        # Align the dark glyphs by their center of mass. Keep the vigor
        # graphics above the pale strip out of this comparison.
        ink = np.maximum(180 - np.asarray(gray, dtype=np.int16)[3:31, 11:85], 0)
        mass = ink.sum()
        if mass < 5000:
            indices.append(i)
            continue
        cx = (ink.sum(axis=0) @ np.arange(74)) / mass + 11
        cy = (ink.sum(axis=1) @ np.arange(28)) / mass + 3
        aligned = gray.transform((76, 26), Image.Transform.AFFINE,
                                 (1, 0, cx - 38, 0, 1, cy - 13), Image.Resampling.BILINEAR)
        glyphs = np.asarray(aligned, dtype=np.int16)
        for index, other in examples:
            delta = np.abs(other - glyphs)
            # A single differing stroke disqualifies the whole label.
            if delta.max() <= 50 and delta.mean() < 8:
                indices.append(index)
                break
        else:
            indices.append(i)
            examples.append((i, glyphs))
    return tuple(indices)


def _battle_vigor(strip) -> int:
    """Measure lit bolt centers, excluding nearby gold portrait decorations."""
    import numpy as np

    r, g, b = strip.astype(np.int16).transpose(2, 0, 1)
    gold = (r >= 230) & (g >= 175) & (b > 90) & (r - b > 40)
    # The card art extends into the gaps between and outside the bolts.
    # Scrolling moves it through the band but does not change the bolt pitch.
    return sum(int(gold[5:, x-6:x+6].sum() >= 48) for x in (15, 45))


def scan_battle_roster(frame: Image.Image, ocr=None) -> list[dict]:
    """Read the six-column available grid on an act's battle team page."""
    import numpy as np

    if frame.width < 640 or frame.height < 360:
        return []
    layout = ResolutionAdapter(*frame.size)
    # Anchor to the level label bottom edge, which also follows vertical scroll.
    box = layout.map_ref(0, 0, 960, 1080).as_tuple()
    if box == (0, 0, 1280, 1440):
        panel = frame
    else:
        panel = frame.resize((1280, 1440), Image.Resampling.BILINEAR, box)
    if panel.mode != "RGB":
        panel = panel.crop((0, 0, 1280, 1440)).convert("RGB")
    slots = []
    for col in range(6):
        x = round(268 + col * 180.8)
        # Only the grid can contain level strips. Reading the full panel and
        # reducing each RGB triplet costs more than all cached portrait lookups.
        stripe = np.asarray(panel.crop((x - 65, 480, x + 65, 1440)))[:, ::2]
        pale = (stripe[:, :, 0] > 195) & (stripe[:, :, 1] > 195) & (stripe[:, :, 2] > 195)
        bands = pale.mean(axis=1) > 0.61
        # Antialiasing on a reduced frame can split the pale label through
        # its text; fill only very short gaps bounded on both sides.
        gaps = np.flatnonzero(np.diff(np.r_[False, ~bands, False]))
        for start, stop in gaps.reshape(-1, 2):
            if stop - start <= 3:
                bands[start:stop] = True
        edges = np.flatnonzero(np.diff(np.r_[False, bands, False])) + 480
        for top, end in edges.reshape(-1, 2):
            if 22 <= end - top <= 40 and end > 530:
                slots.append((int(top) + 32, x))
    cards = []
    labels = []
    rows = []
    for end, x in sorted(slots):
        if not rows or end - rows[-1][0][0] > 12:
            rows.append([])
        rows[-1].append((end, x))
    aligned = [(round(float(np.median([p[0] for p in row]))), x)
               for row in rows for _, x in sorted(row, key=lambda p: p[1])]
    active = []
    for end, x in aligned:
        strip = np.asarray(panel.crop((x - 30, end - 62, x + 30, end - 34)))
        vigor = _battle_vigor(strip)
        if not vigor:
            continue
        active.append((end, x, int(vigor)))
        labels.append(_strip(panel, (x - 48, end - 34, x + 48, end)))

    def portrait(slot):
        end, x, _ = slot
        for shift, half_width, height in ((0, 77, 155), (-5, 77, 155), (-4, 72, 145), (0, 73, 145)):
            y = end - 191 + shift
            tile = panel.resize((115, 115), Image.Resampling.BILINEAR,
                                (x - half_width, y, x + half_width, y + height))
            name = _identify(tile.tobytes())
            if name:
                return name
        return ""

    def levels_and_badges():
        groups = _level_groups(tuple(labels)) if layout.ui_scale >= 2/3 else range(len(labels))
        batch = [labels[i] for i in dict.fromkeys(groups)]
        badges = {}
        for i, (end, x, _) in enumerate(active):
            # A colored bubble straddles the upper-right portrait edge. The
            # green slot number replaces it on selection, so absence is unknown.
            crop = panel.crop((x + 32, end - 197, x + 83, end - 168))
            rgb = np.asarray(crop)
            if (rgb.min(axis=2) > 190).sum() < 90:
                continue
            rim = rgb[[2, -3], 12:39]
            if rim.std(axis=(0, 1)).max() > 29 or np.ptp(rim.mean(axis=(0, 1))) < 35:
                continue
            badges[i] = (crop.width, crop.height, crop.tobytes())
            batch.append(badges[i])
        texts = _recognize(ocr, batch)
        fields = {"试用": "trial", "助演": "is_friend_support"}
        marks = {i: fields.get("".join(texts.get(label, "").split())) for i, label in badges.items()}
        return [_level(texts.get(labels[i], "")) for i in groups], marks

    # Run the level batch on this thread while the two workers read portraits.
    # map preserves the original grid order even when a later slot hits cache.
    if len(active) >= 4:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="team-face") as pool:
            names = pool.map(portrait, active)
            values, marks = levels_and_badges()
    else:
        names = list(map(portrait, active))
        values, marks = levels_and_badges()
    seen = set()
    for i, (name, (_, _, vigor), level) in enumerate(zip(names, active, values)):
        if name and name not in seen:
            card = dict(name=name, vigor=vigor, level=level)
            if marks.get(i):
                card[marks[i]] = True
            cards.append(card)
            seen.add(name)
    return cards


def scan_roster_details(frame: Image.Image, ocr=None) -> list[dict]:
    """Visible standby cards, including selection and readable level labels."""
    visible = _visible(frame)
    if not visible:
        return []
    import numpy as np

    scale = ResolutionAdapter(*frame.size).ui_scale * 3
    rows = sorted({box[1] for _, box in visible})
    # The section heading between guests and normal cards adds a gap beyond
    # the regular 56-unit row pitch. A scrolled grid has no such separation.
    guests = len(rows) >= 2 and rows[1] - rows[0] >= 68 * scale and rows[0] <= 98 * scale
    labels = {}
    cards = []
    for name, (left, top, right, bottom) in visible:
        side = round(9 * scale)
        badge = np.asarray(frame.crop((right - side, top, right, top + side)).convert("RGB"))
        green = (badge[:, :, 1] > 184) & (badge[:, :, 2] < 100) & (badge[:, :, 0] > 100)
        cards.append(dict(name=name, selected=bool(green.mean() > 0.42),
                          special=guests and top == rows[0], level=None))
        # Never read the next menu control as the level on a clipped last row.
        trim = round(8 * scale)
        end = bottom + round(10 * scale)
        if end <= frame.height * _BOTTOM / 360 + 1:
            labels[name] = _strip(frame, (left + trim, bottom, right - trim, end))
    texts = _recognize(ocr, labels.values())
    for card in cards:
        text = texts.get(labels.get(card["name"]), "")
        card["level"] = _level(text)
    return cards


def read_extra_slots(frame: Image.Image, ocr=None) -> tuple[int, int] | None:
    """Read the explicit extra standby counter; never infer it from visible cards."""
    layout = ResolutionAdapter(*frame.size)
    box = layout.map_ref(357 * 3, 200 * 3, 460 * 3, 215 * 3).as_tuple()
    strip = _strip(frame, box)
    text = _recognize(ocr, [strip]).get(strip, "")
    match = re.search(r"额外编入\s*(\d+)\s*[/／]\s*(\d+)\s*名", text)
    if match:
        count, limit = map(int, match.groups())
        if 0 <= count <= limit and limit > 0:
            return count, limit
    return None


def scan_confirmation(frame: Image.Image, ocr=None) -> dict | None:
    """Read complete portrait rows in the theater confirmation modal at its top."""
    if frame.width < 640 or frame.height < 360:
        return None
    layout = ResolutionAdapter(*frame.size)

    def box(x, y, width, height):
        return layout.map_ref(1.5 * x, 1.5 * y, 1.5 * (x + width), 1.5 * (y + height)).as_tuple()

    def luma(x, y, w, h):
        roi = frame.resize((12, 8), Image.Resampling.BOX, box(x, y, w, h))
        return ImageStat.Stat(roi.convert("L")).mean[0]

    # Dimmed outside margins, two pale modal gutters, dark ribbon and both
    # action buttons. A normal roster screen must not trigger model scans.
    if (max(luma(15, 180, 95, 260), luma(1180, 180, 85, 260)) > 130
            or min(luma(190, 170, 130, 300), luma(960, 170, 125, 300)) < 190
            or max(luma(465, 80, 340, 30), luma(420, 591, 180, 25),
                   luma(675, 591, 175, 25)) > 130):
        return None
    # Once scrolled, a reserve row may occupy the opening row's coordinates.
    # A light track above a lower dark thumb is positive evidence of scrolling.
    if luma(925, 160, 4, 14) > 180 and min(
        luma(925, y, 4, 15) for y in (205, 300, 395, 495)
    ) < 175:
        return None

    groups = {"opening": [], "standby": []}
    labels = []
    try:
        for group, y in (("opening", 231), ("standby", 414)):
            for col in range(6):
                x = 366 + col * 92.8
                tile = frame.resize((115, 115), Image.Resampling.BILINEAR, box(x, y, 82, 82))
                name = _identify(tile.convert("RGB").tobytes())
                if not name:
                    continue
                groups[group].append(dict(name=name, level=None))
                labels.append(_strip(frame, box(x + 16, y + 82, 50, 20)))
    except (ImportError, OSError, RuntimeError, ValueError):
        return None
    if len(groups["opening"]) < 2:
        return None
    texts = _recognize(ocr, labels)
    for card, label in zip(groups["opening"] + groups["standby"], labels):
        text = texts.get(label, "")
        card["level"] = _level(text)
    return groups
