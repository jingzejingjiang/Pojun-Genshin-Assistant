"""Match circular enemy emblems to a local bestiary. Unknown and shared art stay unnamed."""
from __future__ import annotations

import json
import threading
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

from ...core.resolution_adapter import ResolutionAdapter

_ROOT = Path(__file__).resolve().parents[3] / "models" / "monsters"
_SIZE = 28
# The same source art may be centered, inset, or enlarged and raised in a roundel.
_TRANSFORMS = ((1., 0.), (.91, 0.), (1.17, .17), (1.17, 0.),
               (.95, .045), (1.24, .105), (1.45, -.18))


_gallery_lock = threading.Lock()


def _gallery():
    # lru_cache alone allows simultaneous misses to decode every icon twice.
    with _gallery_lock:
        return _load_gallery()


@lru_cache(maxsize=1)
def _load_gallery():
    try:
        entries = json.loads((_ROOT / "index.json").read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return None
    names, samples = [], []
    for path in sorted(_ROOT.glob("UI_MonsterIcon_*.png")):
        labels = entries.get(path.stem, [])
        if not labels:
            continue
        try:
            with Image.open(path) as im:
                samples.append(np.asarray(im.convert("RGBA").resize((_SIZE, _SIZE), Image.Resampling.BOX)))
        except (ValueError, OSError):
            continue
        # Shared art participates in the competition but cannot establish a unique name.
        names.append(labels[0] if len(labels) == 1 else "")
    if not samples:
        return None

    icons = np.asarray(samples)
    y, x = np.ogrid[:_SIZE, :_SIZE]
    x, y = x+.5-_SIZE/2, y+.5-_SIZE/2
    disk = x*x + y*y < (_SIZE*.43)**2
    rgb, weights, lengths = [], [], []
    for scale, lift in _TRANSFORMS:
        ix = np.rint(x/scale+_SIZE/2-.5).astype(int)
        iy = np.rint((y+lift*_SIZE)/scale+_SIZE/2-.5).astype(int)
        valid = (iy >= 0) & (iy < _SIZE) & (ix >= 0) & (ix < _SIZE)
        transformed = icons[:, iy.clip(0, _SIZE-1), ix.clip(0, _SIZE-1)]
        mask = (transformed[..., 3] > 210) & valid & disk
        rgb.append(transformed[:, disk, :3].astype(np.int16))
        weights.append(mask[:, disk, None])
        lengths.append(mask.sum(axis=(1, 2))*3)
    return (names, np.concatenate(rgb), np.concatenate(weights).repeat(3, axis=2),
            np.concatenate(lengths), disk)


@lru_cache(maxsize=96)
def _match(tile: bytes) -> str:
    gallery = _gallery()
    if gallery is None:
        return ""
    names, rgb, weights, lengths, disk = gallery
    sample = np.frombuffer(tile, dtype=np.uint8).reshape(_SIZE, _SIZE, 3)[disk]
    errors = np.einsum("ijk,ijk->i", np.abs(rgb - sample), weights, dtype=np.int32)
    scores = errors / lengths.clip(min=1)
    # Avoid accidentally matching tiny, nearly transparent fragments.
    scores[lengths < _SIZE*_SIZE*3*.26] = 255
    per_icon = scores.reshape(len(_TRANSFORMS), -1).min(axis=0)
    order = np.argsort(per_icon)
    best = order[0]
    if per_icon[best] > 28 or not names[best]:
        return ""
    runner = next((i for i in order[1:] if names[i] != names[best]), None)
    if runner is not None and per_icon[runner] - per_icon[best] < 9:
        return ""
    return names[best]


def identify_monster(icon: Image.Image, *, allow_border: bool = True) -> str:
    """Read an enemy emblem. Standalone snippets may include the outer frame."""
    tile = icon.resize((_SIZE, _SIZE), Image.Resampling.BILINEAR).convert("RGB")
    name = _match(tile.tobytes())
    if name or not allow_border or min(icon.size) < 32:
        return name
    cx, cy = round(icon.width / 2), round(icon.height / 2)
    r = round(min(icon.size)*.39)
    return identify_monster(icon.crop((cx-r, cy-r, cx+r, cy+r)), allow_border=False)


def _enemy_slots(frame, layout, x, y, pitch):
    """Find contiguous circular icons. Unknown art inside an occupied slot keeps its place."""
    # The opponent row uses the same pitch regardless of how many enemies appear.
    side = 78 * .75
    stop = 2360 * .75
    cx, cy = x * .75, y * .75
    yield cx, cy, side
    pitch *= .75
    cx += pitch
    while cx + side / 2 <= stop:
        radius = side * .42
        box = layout.map_ref(cx-radius, cy-radius, cx+radius, cy+radius)
        tile = frame.resize((32, 32), Image.Resampling.BILINEAR, box.as_tuple())
        colors = np.asarray(tile.convert("RGB"), dtype=np.int16)
        # An empty strip may have a gentle scene gradient behind it. Require
        # both a range of tones and fine structure in the interior of the disk.
        if np.ptp(colors, axis=1).mean() < 23 or np.abs(np.diff(colors, axis=1)).mean() < 2:
            break
        yield cx, cy, side
        cx += pitch


def _preview_slots(frame, layout):
    """Find round milestones on the pale event timeline, independent of act numbers."""
    import cv2

    left, top, right, bottom = 520, 916, 1400, 976
    box = layout.map_ref(left, top, right, bottom)
    strip = frame.resize((right-left, bottom-top), Image.Resampling.BILINEAR,
                         box.as_tuple()).convert("L")
    outlines, _ = cv2.findContours((np.asarray(strip) < 191).astype(np.uint8),
                                   cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    slots = []
    for outline in outlines:
        x, y, w, h = cv2.boundingRect(outline)
        if not (35 <= w <= 47 and 35 <= h <= 47 and abs(w-h) <= 4):
            continue
        # Exclude the current-act star, ordinary diamonds, and bonus markers.
        if not .65 <= cv2.contourArea(outline) / (w*h) <= .85:
            continue
        slots.append((left+x+w/2, top+y+h/2, 38))
    return sorted(slots)


def read_monsters(frame: Image.Image, scene: str, centers=None) -> list[str]:
    """Return one result per visible event card or enemy icon, preserving order."""
    layout = ResolutionAdapter(*frame.size)
    if scene == "events":
        if centers is None:
            from .event_reader import _price_row
            centers = _price_row(frame, layout)
        slots = [(x, 770*.75, 82*.75) for x in centers]
    elif scene == "boss_preview":
        slots = _preview_slots(frame, layout)
    elif scene in ("team", "detail"):
        x, y, pitch = (1416, 840, 93) if scene == "team" else (1384, 921, 99.2)
        if scene == "team":
            from .battle_team import opponent_offset
            y += opponent_offset(frame) or 0
        slots = _enemy_slots(frame, layout, x, y, pitch)
    else:
        return []

    results = []
    for x, y, side in slots:
        r = side/2
        box = layout.map_ref(x-r, y-r, x+r, y+r)
        results.append(identify_monster(frame.crop(box.as_tuple()), allow_border=False)
                       if box.width >= 24 else "")
    return results
