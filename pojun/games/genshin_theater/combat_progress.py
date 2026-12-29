"""Single-frame OCR of the theater HUD. Never infer a value from another line."""
from __future__ import annotations

import re
from functools import lru_cache

from PIL import Image


# Binary glyph features measured from the clock and counters in field-test
# frames at 1440p. Each entry is (width, row-major packed mask), with zero
# padding only in the final byte. 's' is the visible 秒 suffix.
_MASKS = {
    "0": (23, "03ff000fff807fff81f81f83f01f0fc03f1f807e7e007efc00fdf801fbf003f7e007ffc00fff801fff003ffe007ffc00fff801fff003f7e007efc00fdf801f9f807e3f00fc3f01f87e07e07f3f807ffe003ff000060000"),
    "1": (12, "00701f07f1ff7fffff0ff07f03f03f03f03f03f03f03f03f03f03f03f03f03f03f03f03f03f03f03f03e03c030"),
    "2": (21, "07fe007ffc0ffff07c0fc7c03e3e01fbf00fdf807ef803f7c01fbe00fc000fc000fe0007e000fe000fe000fe001fc001f8001f8001f8001f8001fc000fe000ff007ffffffffffdffffefffff000000"),
    "3": (20, "0ffe03fff07fff87e1fcf807ef807ef003ef003ef003e0007e0007c000fc03ff803ff003ff8003fc0007e0007f0003f0003ff003ff003ff003ff803ff807e7e1fe7fffc3fff80ffe001e00"),
    "4": (25, "0007e00007f00007f80003fc0003fe0003ff00019f8001cfc001c7e000e3f000e1f800e0fc00707e00703f00381f80380fc03807e01c03f01ffffffffffffffffffffffff8001f80000fc00007e00003f00001f00000f800007800003000"),
    "5": (21, "0fffe0ffff07fff83fff81f0000f0000f0000780003c0001e0000f00007ffe07fff83ffff1e03f8000fe0003f0001fc000fe0007ff001ff801ffc00fde007ef807f3e07f0ffff07fff00ffe0007000"),
    "6": (22, "000f0000f8000fc0007c0003e0001f0000f80007e0003f0000fc0007e0001f9fe07fffe3ffffcff03f3f007efc01fbf003ffc00fff003ffc00fff003ffc00fdf007e7e01f8fc0fc3fcff03fff007ff8001e000"),
    "7": (22, "ffffffffffefffff3ffffcc001e0000f00007c0001e0000f80007c0001f0000fc0003e0001f80007e0003f0000fc0007f0001f80007e0001f8000fe0003f8000fc0003f0000fc0003f0000f80003c0000c0000"),
    "8": (22, "03ff803fff81ffff0fc0fe7e01f9f803e7e00f9f803e7e01f9fc07e3fc3f0ffff81fffc03fff007ffe07fffc3f8ff9fc0fffe01fff003ffc007ff001ffc007ff001ffc00fdf807f3fc7f87fffc07ffc001f000"),
    "9": (21, "07ff00fffe0ffff8fe0fe7e03f7e00fff007ff803ffc01ffe00fff007ff803ffc01fbf00fdfc1fe7ffff1ffff83f9f8000fc0007c0007e0007e0003e0003f0003f0003e0003e0007e0003c00000000"),
    ":": (6, "00000000000001efffffe70000000000003efffffe3000"),
    "/": (14, "001801e00f803e00f007c01f007803e00f803c01f007c01f007803e00f803c01f007c01e00f803e00f007c01f007c03e007800"),
    "s": (26, "0380e00ff0380ff01e03f03ff01c0ffe0703fb83e9ce73fe739cff9ce3870e38e1c38e1cf8c3833f60e61fe03b87fc0fe3f300f0dc003827001c01c01e00700f001c0f80070f8001cf8000"),
}


@lru_cache(maxsize=3)
def _templates(height, punctuation):
    import cv2
    import numpy as np

    result = {}
    for key in "0123456789" + punctuation:
        width, bits = _MASKS[key]
        rows = {"/": 29, "s": 23}.get(key, 30)
        raw = np.unpackbits(np.frombuffer(bytes.fromhex(bits), np.uint8))[:width * rows]
        source = raw.reshape(rows, width) * 255
        size = (round(width * height / rows), height)
        glyph = cv2.resize(source, size, interpolation=cv2.INTER_AREA)
        padded = np.pad(glyph, ((1, 1), (2, 2)))
        result[key] = cv2.GaussianBlur(padded, (3, 3), .55).astype(np.float32)
    return result


def _read_line(frame, x, y, width, height, punctuation, scale=None):
    import cv2
    import numpy as np

    if scale is None:
        scale = min(frame.width / 2560, frame.height / 1440)
    origin = (frame.width - 2560 * scale) / 2 if punctuation == ":" else 0
    box = (origin + x*scale, (y-3)*scale, origin + (x+width)*scale, (y+height+3)*scale)
    strip = frame.resize((width, height+6), Image.Resampling.BICUBIC, box).convert("RGB")
    # The text is white and outlined. Suppress saturated ability effects, then
    # enhance outlines in the presence of moving, very bright backgrounds.
    raw = np.asarray(strip).min(axis=2).astype(np.float32)
    smooth = cv2.GaussianBlur(raw, (0, 0), 2.5)
    pixels = np.clip((raw - smooth) + .16*(raw-160), -30, 70)
    median = np.median(raw)
    if median > 176:
        pixels += np.clip(raw - 244, 0, 10) * 4

    candidates = []
    # During cut-ins the entire first counter fades together. Only permit
    # lower contrast if all pixels, highlights included, are in a narrow band.
    faded = punctuation == "/" and 155 < median < 200 and raw.max() < 216 and raw.min() > 125
    for key, glyph in _templates(height, punctuation).items():
        threshold = .72 if punctuation == ":" else .54
        if faded:
            threshold = .35 if key == "/" else .38
        scores = cv2.matchTemplate(pixels, glyph, cv2.TM_CCOEFF_NORMED).max(axis=0)
        for pos in np.flatnonzero(scores >= threshold):
            # At 720p the diagonal of a 7 can also match a narrower slash.
            score = float(scores[pos]) - (.10 if key == "/" and punctuation == "/s" else 0)
            candidates.append((score, key, int(pos)+2, int(pos)+glyph.shape[1]-2))
    picked = []
    for score, key, left, right in sorted(candidates, reverse=True):
        if all(min(right, end) - max(left, start) <= 2 for start, end, _, _ in picked):
            picked.append((left, right, key, score))
    picked.sort()
    if not picked:
        return ""
    if punctuation == ":":
        # Centered MM:SS clock. The width varies with the number of narrow 1s.
        if len(picked) != 5 or abs(picked[0][0] + picked[-1][1] - width) > 10:
            return ""
    elif abs(picked[0][0] - 8) > 4:
        return ""

    text = ""
    previous = None
    for start, end, key, score in picked:
        if previous is not None and start - previous > 8:
            break
        if faded and "/" in text and text[-1].isdigit() and score < .50:
            # A dim extra stroke after the denominator is ambiguous at low
            # resolutions. Discard the whole counter instead of truncating it.
            return ""
        # A faint vertical edge beside the count can resemble an extra 1.
        if key == "1" and text and score < .63:
            break
        text += key
        previous = end
        if key == "s":
            break
    return text


def _apply_line(result, kind, text):
    if kind == ":" and re.fullmatch(r"\d\d:[0-5]\d", text):
        result["elapsed"] = int(text[:2]) * 60 + int(text[3:])
    elif kind == "/":
        match = re.fullmatch(r"(0|[1-9]\d?)/([1-9]\d?)", text)
        if match and int(match[1]) <= int(match[2]):
            result.update(defeated=int(match[1]), total=int(match[2]))
    elif kind == "/s":
        match = re.fullmatch(r"(0|[1-9]\d{0,2})/([1-9]\d{0,2})s", text)
        if match and int(match[1]) <= int(match[2]):
            result.update(remaining=int(match[1]), limit=int(match[2]))


def read_combat_progress(frame: Image.Image) -> dict[str, int | None]:
    """Read defeated/total, star remaining/limit and MM:SS elapsed as seconds."""
    result = dict.fromkeys(("defeated", "total", "remaining", "limit", "elapsed"))
    if frame.width < 640 or frame.height < 360:
        return result
    specs = (
        (1230, 71, 150, 30, ":", ("elapsed",)),
        (268, 337, 125, 29, "/", ("defeated", "total")),
        (329, 394, 157, 23, "/s", ("remaining", "limit")),
    )
    try:
        for x, y, w, h, kind, _ in specs:
            _apply_line(result, kind, _read_line(frame, x, y, w, h, kind))
        # Maximized/borderless windowed frames slightly wider than 16:9 (e.g.
        # 2560x1368) scale UI by width with origin (0, 0) rather than min(sx, sy).
        aspect = frame.width / frame.height
        if 1.79 <= aspect < 2.1:
            sx = frame.width / 2560
            for x, y, w, h, kind, keys in specs:
                if result[keys[0]] is None:
                    _apply_line(result, kind, _read_line(frame, x, y, w, h, kind, scale=sx))
    except ImportError:
        return result
    return result
