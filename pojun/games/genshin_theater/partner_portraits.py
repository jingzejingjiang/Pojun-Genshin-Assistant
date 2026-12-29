"""Match the partner event's side-facing portraits against the local side gallery."""

from __future__ import annotations

import json
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from threading import Lock

import numpy as np
from PIL import Image

from ...core.resolution_adapter import ResolutionAdapter


_ROOT = Path(__file__).resolve().parents[3] / "models" / "avatar"
# Slot geometry on a 2560x1440 client. The event list is left aligned.
_FIRST_X, _PITCH = 1416, 99.2
_LAST_X = 2428


def _row(frame: Image.Image) -> np.ndarray:
    layout = ResolutionAdapter(*frame.size)
    box = layout.map_ref(1350 * .75, 958 * .75, _LAST_X * .75, 1090 * .75).as_tuple()
    return np.asarray(frame.resize((_LAST_X - 1350, 132), Image.Resampling.BILINEAR, box).convert("RGB"))


def _centers(row: np.ndarray) -> list[int]:
    positions = []
    while True:
        center = round(_FIRST_X + len(positions) * _PITCH) - 1350
        if center + 39 > row.shape[1]:
            break
        positions.append(center)
    while positions:
        x = positions[-1]
        patch = row[35:114, x - 39:x + 39]
        if np.mean(patch.min(axis=2) < 195) >= 0.24:
            break
        positions.pop()
    return positions

@lru_cache(maxsize=3)
def _gallery(mapping_mtime: int, directory_mtime: int, available=False):
    # The two timestamps invalidate this cache after a local gallery update.
    labels = json.loads((_ROOT / "side_to_zh.json").read_text(encoding="utf-8-sig"))
    names, masks, colors = [], [], []
    for path in sorted((_ROOT / "side_icons").glob("*.png")):
        name = labels.get(path.stem)
        if not name:
            continue
        try:
            with Image.open(path) as icon:
                if available == "battle":
                    size, region = 132, (18, 16, 114, 116)
                elif available:
                    size, region = 148, (26, 32, 122, 132)
                else:
                    size, region = 130, (17, 30, 113, 130)
                rgba = icon.convert("RGBA").resize((size, size), Image.Resampling.BILINEAR)
                # The active row overlays vigor markers on its bottom edge.
                tile = rgba.crop(region).resize((48, 50), Image.Resampling.BILINEAR)
        except OSError:
            continue
        pixels = np.asarray(tile)
        mask = pixels[:, :, 3] >= 210
        if available == "battle":
            # The game fades the upper portion against the section divider.
            mask[:17] = False
        if mask.mean() < 0.12:
            continue
        names.append(name)
        masks.append(mask.reshape(-1))
        colors.append(pixels[:, :, :3].reshape(-1, 3))
    if not names:
        return None
    weight = np.asarray(masks, np.float32)
    weight /= weight.sum(axis=1, keepdims=True)
    rgb = np.asarray(colors, np.float32)
    template = rgb * weight[:, :, None]
    energy = (template * rgb).sum(axis=(1, 2))
    return names, weight, template.reshape(len(names), -1), energy


def _scores(tiles, gallery):
    # Masked RGB RMS. Only opaque sprite pixels count, so decorative circles
    # and the scene behind the portraits do not influence the identity.
    _, weight, template, energy = gallery
    rgb = np.asarray(tiles, np.float32).reshape(len(tiles), -1, 3)
    # Explicit contractions avoid starting a multithreaded BLAS team for
    # a handful of tiny queries while the game is drawing a frame.
    power = np.einsum("ik,jk->ij", (rgb ** 2).sum(axis=2), weight)
    cross = np.einsum("ik,jk->ij", rgb.reshape(len(tiles), -1), template)
    error = power + energy - 2 * cross
    return np.sqrt(np.maximum(error / 3, 0))


@lru_cache(maxsize=3)
def _identity_cache(mapping_stamp, directory_stamp, available):
    # Each geometry uses a different sprite scale. Nothing is persisted.
    return OrderedDict(), Lock()


def _reuse(tile, entries, weights):
    # An exact crop can move anywhere in a row. For animated backgrounds,
    # select a candidate cheaply, then check all masks before reusing it.
    if not entries:
        return None
    pixels = tile.reshape(-1, 3)
    sample = pixels[::97].astype(np.int16)
    signatures = np.asarray([entry[0] for entry in entries])
    distance = np.abs(signatures - sample).sum(axis=(1, 2))
    pos = int(distance.argmin())
    if distance[pos] > sample.size * 15:
        return None
    _, reference, scores, best, others, name = entries[pos]
    if np.array_equal(reference, pixels):
        return name
    diff = pixels.astype(np.float32) - reference
    # Each masked RMS score changes by at most the masked RMS of the
    # difference, by the triangle inequality. Test the original thresholds
    # with slack and never chain near hits into a drifting reference.
    delta = np.sqrt(np.einsum("ij,j->i", weights, (diff*diff).mean(axis=1)))
    upper = scores[best] + delta[best]
    if (delta[best] <= 2 and upper < 31.9
            and np.all((scores-delta)[others] > upper+8.1)):
        return name
    return None


def scan_partner_portraits(frame: Image.Image) -> list[str]:
    """Read the event row left to right. Uncertain or missing gallery entries stay blank."""
    row = _row(frame)
    centers = _centers(row)
    return _identify(row, centers)


def _identify(row, centers, available=False):
    if not centers:
        return []
    unknown = [""] * len(centers)
    try:
        stamps = ((_ROOT / "side_to_zh.json").stat().st_mtime_ns,
                  (_ROOT / "side_icons").stat().st_mtime_ns, available)
        gallery = _gallery(*stamps)
    except (OSError, ValueError):
        return unknown
    if gallery is None:
        return unknown
    names = gallery[0]
    cache, lock = _identity_cache(*stamps)
    with lock:
        entries = tuple(cache.values())
    pending = {}
    for pos, x in enumerate(centers):
        crop = Image.fromarray(row[17:117, x - 48:x + 48])
        tile = np.asarray(crop.resize((48, 50), Image.Resampling.BILINEAR))
        name = _reuse(tile, entries, gallery[1])
        if name:
            unknown[pos] = name
        else:
            pending[pos] = tile
    if not pending:
        return unknown
    for pos, scores in zip(pending, _scores(list(pending.values()), gallery)):
        order = np.argsort(scores)
        best = order[0]
        runner_up = next((i for i in order if names[i] != names[best]), None)
        if scores[best] < 32 and (runner_up is None or scores[runner_up] - scores[best] > 8):
            unknown[pos] = names[best]
            pixels = pending[pos].reshape(-1, 3)
            entry = (pixels[::97].astype(np.int16), pixels, scores.copy(), best,
                     np.asarray(names) != names[best], names[best])
            with lock:
                cache[names[best]] = entry
                cache.move_to_end(names[best])
                if len(cache) > 48:
                    cache.popitem(last=False)
    return unknown


def _vigor(strip: np.ndarray, center: int) -> int:
    """Count bright lightning shapes, rejecting scattered sparks and highlights."""
    window = strip[:, center - 44:center + 44]
    r, g, b = (window[:, :, i] for i in range(3))
    gold = (r >= 230) & (g >= 175) & (b > 90) & (r.astype(np.int16) - b > 40)
    occupied = gold.sum(axis=0) >= 7
    edges = np.flatnonzero(np.diff(np.r_[False, occupied, False]))
    return sum(5 <= end - start <= 22 for start, end in edges.reshape(-1, 2))


def scan_available_portraits(frame: Image.Image) -> list[dict]:
    """Read the centered active party strip, with any visible number of slots."""
    layout = ResolutionAdapter(*frame.size)
    box = layout.map_ref(0, 523 * .75, 1920, 672 * .75).as_tuple()
    row = np.asarray(frame.resize((2560, 149), Image.Resampling.BILINEAR, box).convert("RGB"))
    # A centered row of even length starts half a pitch away from the midpoint.
    # Choose its phase using the visible vigor sparks, not a fixed party size.
    phases = []
    for phase in (0, 64):
        positions = {}
        for x in range(128 + phase, 2496, 128):
            vigor = _vigor(row[119:147], x)
            if vigor:
                positions[x] = int(vigor)
        phases.append(positions)
    positions = max(phases, key=len)
    if not positions:
        return []
    # Remove isolated sparkles outside the run of centered character slots.
    while positions and abs(min(positions) + max(positions) - 2560) > 1:
        positions.pop(max(positions, key=lambda x: abs(x - 1280)))
    if not positions:
        return []
    centers = list(range(min(positions), max(positions) + 1, 128))
    names = _identify(row, centers, True)
    return [{"name": name, "vigor": positions.get(x)} for x, name in zip(centers, names)]


def _battle_slots(strip):
    """Anchor the scrolling portrait strip to the first lit bolt of each card."""
    r, g, b = (strip[:, :, i] for i in range(3))
    gold = (r >= 230) & (g >= 175) & (b > 90) & (r.astype(np.int16)-b > 40)
    edges = np.flatnonzero(np.diff(np.r_[False, gold.sum(axis=0) >= 7, False]))
    bolts = np.array([(a+b)/2 for a, b in edges.reshape(-1, 2) if 5 <= b-a <= 22])
    if not len(bolts):
        return [], []
    # All available portraits have a left bolt. A second lit bolt is 27px
    # farther right. Reject isolated gold artwork outside these two positions.
    distances = (bolts[:, None] - bolts + _PITCH/2) % _PITCH - _PITCH/2
    votes = (np.abs(distances) < 4).sum(axis=0)
    paired = (np.abs(distances-27) < 4).sum(axis=0)
    anchor = int(np.argmax(votes*32 + paired))
    residuals = distances[:, anchor]
    phase = (bolts[anchor]+np.median(residuals[np.abs(residuals) < 4])+14.5) % _PITCH
    if abs(phase-72) < 1.5:
        phase = 72
    points = np.arange(phase, strip.shape[1], _PITCH)
    centers = np.rint(points[(points >= 48) & (points <= strip.shape[1]-48)]).astype(int)
    left = (np.abs(centers[:, None]-14.5-bolts) <= 5).any(axis=1)
    right = (np.abs(centers[:, None]+13-bolts) <= 5).any(axis=1)
    used = np.flatnonzero(left)
    if not len(used):
        return [], []
    visible = slice(used[0], used[-1]+1)
    return centers[visible].tolist(), (left * (1+right))[visible].tolist()


def scan_battle_portraits(frame: Image.Image) -> list[dict]:
    """Read the fully visible portraits beneath enemy details, including after scroll."""
    layout = ResolutionAdapter(*frame.size)
    box = layout.map_ref(1312 * .75, 1064 * .75, 2464 * .75, 1218 * .75).as_tuple()
    row = np.asarray(frame.resize((1152, 154), Image.Resampling.BILINEAR, box).convert("RGB"))
    centers, counts = _battle_slots(row[119:147])
    if not centers:
        return []
    # A gold particle on the right can look like a single spark. Real slots
    # have a circular backing and a textured portrait directly above the bolt.
    occupied = []
    for i, center in enumerate(centers):
        patch = row[55:116, center - 34:center + 34]
        if counts[i] and patch.std() > 19 and np.mean(patch.min(axis=2) < 195) > 0.25:
            occupied.append(i)
    if not occupied or occupied[0] != 0:
        return []
    centers = centers[:occupied[-1] + 1]
    names = _identify(row, centers, "battle")
    confirmed = [i for i in occupied if names[i]]
    if not confirmed:
        return []
    return [{"name": name if i in occupied else "", "vigor": counts[i] or None}
            for i, name in enumerate(names[:confirmed[-1] + 1])]
