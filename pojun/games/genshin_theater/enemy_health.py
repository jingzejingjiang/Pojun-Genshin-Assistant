"""Estimate visible, unobstructed overhead enemy HP bars from the current frame."""
from __future__ import annotations

from PIL import Image


def _track_end(roi, row, h, left, length, fill):
    """Confirm the two diagonal edges of the right cap near the text estimate."""
    import numpy as np

    dy = np.arange(h)
    slopes = np.rint(np.abs(dy - (h - 1) / 2)).astype(int)
    # Restrict search to the cap. The trailing edge of a gold damage flash
    # within the track may have stronger contrast than its outer border.
    radius = max(3, round(.4*h))
    ends = np.arange(max(fill, length-radius), min(roi.shape[1]-left-2, length+radius+1))
    if not len(ends):
        return None
    xs = left + ends[:, None] - slopes
    ys = row + dy
    inner = roi[ys, xs-1].astype(np.int16)
    outer = roi[ys, xs+2]
    gradient = np.abs(inner - outer).mean(axis=2)
    # A single vertical or diagonal flash is not enough evidence.
    scores = np.minimum(gradient[:, :h//2].mean(axis=1), gradient[:, h//2:].mean(axis=1))
    scores -= np.abs(ends-length) * (18/h)
    best = int(scores.argmax())
    if scores[best] < 8:
        return None
    return int(ends[best])


def _measure(frame, x, y, w, h):
    import cv2
    import numpy as np

    # Red fill has a pointed left cap. An occluding object often leaves a
    # second rectangular red fragment that must not become a separate enemy.
    top = y - round(2.45 * h)
    if top < 0 or x <= 1 or x + 15*h >= frame.width:
        return None
    roi = np.asarray(frame.crop((x - 2, top, min(x + 25*h, frame.width), y + h + 3)))
    if roi.shape[2] != 3:
        roi = roi[:, :, :3]
    row = y - top
    red = cv2.inRange(roi[row:row+h], (220, 51, 50), (255, 122, 123)) > 0
    middle = red[h//3:h-h//3].mean(axis=0) > .55
    start = np.flatnonzero(middle[:h])
    if not len(start):
        return None
    left = int(start[0])
    ends = np.flatnonzero(~middle[left:])
    if not len(ends):
        return None
    fill = int(ends[0])
    if fill < max(5, h*.56) or abs(fill-w) > max(5, h*.42):
        return None
    core = red[:, left:left+fill]
    if core.mean() < .69 or core[:, :max(1, h//4)].mean() > .85:
        return None

    # The level text is centered on the whole track, independently of fill.
    # The level can be light gray or green. Keep chromatic text separate
    # from gray scenery when measuring the centered glyph run.
    label = roi[:row-max(1, h//6), :, :].astype(np.int16)
    lo = label.min(axis=2)
    hi = label.max(axis=2)
    neutral = (lo > 171) & (hi < 238) & (hi - lo < 28)
    r, g, b = label.transpose(2,0,1)
    green = ((g >= 159) & (g <= 238) & (r >= 85) & (b >= 55)
             & (g-r >= 30) & (g-r <= 104) & (g-b >= 47) & (g-b <= 143))
    for ink in (neutral, green):
        measured = _from_label(ink, h, left, fill, roi, row, middle, core, x, y)
        if measured is not None:
            return measured
    return None


def _from_label(ink, h, left, fill, roi, row, middle, core, x, y):
    import cv2
    import numpy as np

    dense = (ink.sum(axis=0) >= max(2, h*.22)).astype(np.uint8)
    kernel = np.ones((1, max(3, round(1.34*h) | 1)), np.uint8)
    line = cv2.morphologyEx(dense[None], cv2.MORPH_CLOSE, kernel)[0]
    edges = np.flatnonzero(np.diff(np.r_[0, line, 0]))
    for a, b in edges.reshape(-1, 2):
        length = int(a+b-2*left)
        if not (15*h <= length <= 23*h and .255*length <= b-a <= .36*length):
            continue
        if (fill > length*1.04 or left+length >= len(middle)-1
                or ink[:, a:b].mean() < .10 or ink[:, a:b].mean() > .47):
            continue
        tip = _track_end(roi, row, h, left, length, fill)
        if tip is None:
            continue
        length = max(fill, round((length + tip - 1)/2))
        # Exclude interrupted bars and the separate yellow shield track.
        # A brief bright gold damage trail may follow the red segment.
        tail = roi[row+h//3:row+h-h//3, left+fill+2:left+length-h//2]
        if tail.size:
            colors = tail.mean(axis=0)
            dark = colors.max(axis=1) < 179
            gold = (colors[:, 0] > 213) & (colors[:, 1] > 153) & (colors[:, 2] < 161)
            if (~(dark | gold)).sum() > max(1, h//4) or (gold[-h:].mean() > .8 and len(gold) > h):
                continue
        full = fill >= length*.978 and core[:, -max(1, h//4):].mean() < .68
        return dict(x=x-2+left, y=y, width=length, height=h,
                    percent=100 if full else min(100, round(100 * fill / length)))
    return None


def _red_rows(frame, width, height, step, scale):
    """Probe sparse rows on the same nearest-neighbour grid, then refine whole bands."""
    import cv2
    import numpy as np

    def red(lo, hi, stride=1):
        small = frame.resize((width, (hi-lo)//stride), Image.Resampling.NEAREST,
                             (0, lo*step, width*step, hi*step))
        pixels = np.asarray(small if small.mode == "RGB" else small.convert("RGB"))
        return cv2.inRange(pixels, (225, 45, 50), (255, 117, 119))

    def dense():
        # Reuse the probe and sample remaining rows on adjacent phases of
        # the same grid. The first and last blocks need exact image bounds.
        mask = np.empty((height, width), np.uint8)
        mask[:stride] = red(0, stride)
        mask[(n-1)*stride:] = red((n-1)*stride, height)
        for k in range(stride):
            start = stride + k - stride//2
            part = probe[1:-1] if k == stride//2 else red(start, start+(n-2)*stride, stride)
            mask[stride+k:(n-1)*stride:stride] = part
        return mask
    # Every connected contour spans consecutive rows. The probe distance must
    # not exceed the smallest admissible height. Odd spacing preserves phase.
    stride = 5 if 5.5*scale > 4*step else 3 if 5.5*scale > 2*step else 1
    if stride == 1:
        return red(0, height)
    n = height // stride
    probe = red(0, n*stride, stride)
    hits = np.flatnonzero(probe.any(axis=1))
    if len(hits) > n // 3:
        return dense()
    rows = np.zeros(height, dtype=np.uint8)
    rows[hits*stride + stride//2] = 1
    # The bottom remainder may extend a contour beyond the final probe.
    if n*stride < height:
        rows[n*stride:] = 1
    rows = cv2.dilate(rows[:, None], np.ones((2*stride-1, 1), np.uint8))[:, 0]
    edges = np.flatnonzero(np.diff(np.r_[0, rows, 0])).reshape(-1, 2)
    if len(edges) > 8 or rows.sum() > height*.6:
        return dense()
    mask = np.zeros((height, width), np.uint8)
    for start, end in edges.tolist():
        mask[start:end] = red(start, end)
    return mask


def read_enemy_bars(frame: Image.Image) -> list[dict[str, int]]:
    """Visible tracks in client pixels. x,y is the upper left corner of the full track."""
    if frame.width < 640 or frame.height < 360:
        return []
    import cv2
    scale = min(frame.width / 2560, frame.height / 1440)
    # Coarse pass in a reduced image, followed by native-pixel measurements.
    step = 2 if scale >= .85 else 1
    width = int(frame.width*.87) // step
    height = int(frame.height*.86) // step
    mask = _red_rows(frame, width, height, step, scale)
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    results = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (5.5*scale <= h*step <= 24*scale and .56*h <= w <= 23*h):
            continue
        if cv2.contourArea(contour) < .42*w*h:
            continue
        x, y, w, h = x*step, y*step, w*step, h*step
        bar = _measure(frame, x, y, w, h)
        if bar is not None:
            results.append(bar)
    return sorted(results, key=lambda bar: (bar["x"], bar["y"]))


def read_enemy_health(frame: Image.Image) -> list[int]:
    """Visible enemies from left to right. No persistence or inferred kills."""
    return [bar["percent"] for bar in read_enemy_bars(frame)]


def compare_bars(previous, current):
    """Compare two adjacent frames, retaining the original list-of-dicts API."""
    from .enemy_tracker import EnemyTracker
    tracker = EnemyTracker("light")
    tracker.update(previous, 0, None)
    return [dict(bar, previous_pct=row["previous_pct"], drop_pp=row["drop_pp"])
            for bar, row in zip(current, tracker.update(current, 1, None))]
