"""Associate consecutive enemy HP bars. An ID denotes uninterrupted visual evidence only."""
from __future__ import annotations

from dataclasses import dataclass
import os

MAX_GAP_MS = 750


@dataclass
class _Track:
    key: int
    bar: dict
    seen: int = 1
    vx: float = 0.0
    vy: float = 0.0
    native_id: int | None = None
    # A fast HUD can observe a sustained decline as several 1 pp steps.
    pending: tuple[float, int] | None = None


def _center(bar):
    return bar["x"] + bar["width"] / 2, bar["y"] + bar["height"] / 2


def _near(track, new, gap):
    old = track.bar
    if bool(old.get("boss")) != bool(new.get("boss")):
        return False
    w = min(old["width"], new["width"])
    if w <= 0 or abs(old["width"]-new["width"]) > w*.12:
        return False
    if abs(new["height"]-old["height"]) > max(3, old["height"]*.30):
        return False
    x, y = _center(old)
    u, v = _center(new)
    dx, dy = u-x, v-y
    if dx*dx + dy*dy <= (.42*w)**2:
        return True
    # A previously moving, isolated bar can travel farther if the displacement
    # agrees with recent velocity. Never jump to a distant reappearance.
    if track.seen < 2 or dx*dx + dy*dy > (.70*w)**2:
        return False
    return (dx-track.vx*gap)**2 + (dy-track.vy*gap)**2 <= (.20*w)**2


def _crowded(bars):
    blocked = set()
    for i, bar in enumerate(bars):
        x, y = _center(bar)
        for j in range(i):
            u, v = _center(bars[j])
            radius = .55*max(bar["width"], bars[j]["width"])
            if (x-u)**2 + (y-v)**2 < radius**2:
                blocked.update((i, j))
    return blocked


class EnemyTracker:
    """Short-lived in-frame identifiers, not game entity IDs or kill estimates."""
    def __init__(self, backend=None):
        self.backend = backend or os.environ.get("THEATER_ENEMY_TRACKER", "bytetrack")
        if self.backend not in ("light", "bytetrack"):
            raise ValueError("Unknown enemy tracker backend")
        self._byte = None
        self.fallback = None
        self._serial = 0
        self.reset()

    def prepare(self):
        """Load SciPy before the first time-sensitive sample."""
        if self.backend == "bytetrack" and self._byte is None:
            try:
                from ...vendor.sv_bytetrack.core import ByteTrack
                self._byte = ByteTrack(frame_rate=3, lost_track_buffer=0)
            except (ImportError, OSError, ValueError, RuntimeError) as exc:
                self.backend = "light"
                self.fallback = type(exc).__name__

    def reset(self):
        if self._byte is not None:
            self._byte.reset()
        self._tracks = []
        self._stamp = None
        self._size = None

    def _ids(self, bars):
        """Require agreement with a current ByteTrack detection, never extrapolated HP."""
        if self._byte is None:
            return [None]*len(bars)
        import numpy as np
        from ...vendor.sv_bytetrack.iou import box_iou_batch
        # Kalman association needs a stable area, not a thin sliver that ceases
        # to overlap after a vertical camera movement. Use full width, not fill.
        boxes = []
        for bar in bars:
            cx, cy = _center(bar)
            w = bar["width"]
            boxes.append((cx-w/2, cy-w*.35, cx+w/2, cy+w*.35, 1.))
        observations = np.array(boxes, dtype=np.float32)
        tracks = self._byte.update_with_tensors(observations)
        if not tracks:
            return [None]*len(bars)
        scores = box_iou_batch(observations[:, :4], np.array([t.tlbr for t in tracks]))
        nearby = scores >= .45
        result = []
        for matches in nearby:
            ids = np.flatnonzero(matches)
            if len(ids) == 1 and nearby[:, ids[0]].sum() == 1:
                result.append(int(tracks[ids[0]].internal_track_id))
            else:
                result.append(None)
        return result

    def update(self, bars, stamp, size):
        if bars:
            self.prepare()
        gap = stamp-self._stamp if self._stamp is not None else None
        valid = (gap is not None and 0 < gap <= MAX_GAP_MS and size == self._size)
        old = self._tracks if valid else []
        self._size, self._stamp = size, stamp
        self._tracks = []
        if self._byte is not None and (not valid or not old or not bars):
            self._byte.reset()
        if not bars:
            return []
        native = self._ids(bars)
        # Each end must have exactly one plausible correspondence. Do this
        # before considering HP so an HP change cannot disambiguate a crossing.
        links = [[i for i, track in enumerate(old) if _near(track, bar, gap)]
                 for bar in bars]
        occupied = _crowded([track.bar for track in old])
        crowded = _crowded(bars)
        rows = []
        for j, (bar, candidates) in enumerate(zip(bars, links)):
            match = None
            if len(candidates) == 1 and j not in crowded:
                i = candidates[0]
                agreed = self._byte is None or (native[j] is not None and old[i].native_id == native[j])
                if (agreed and i not in occupied and sum(i in group for group in links) == 1
                        and old[i].bar["percent"]+2 >= bar["percent"]):
                    match = old[i]
            previous = drop = None
            if match is None:
                self._serial += 1
                track = _Track(self._serial, bar)
            else:
                x, y = _center(match.bar)
                u, v = _center(bar)
                track = _Track(match.key, bar, match.seen+1, (u-x)/gap, (v-y)/gap)
                # Population changes can hide replacements. Keep the spatial
                # track but don't attribute damage on that transition.
                if len(old) == len(bars):
                    previous = match.bar["percent"]
                    loss = previous-bar["percent"]
                    # Carry only a monotone decline on the same unambiguous track.
                    # A rise, gap, replacement or counted loss clears the anchor.
                    if (loss >= 0 and match.pending and stamp-match.pending[0] <= MAX_GAP_MS):
                        previous = match.pending[1]
                        loss = previous-bar["percent"]
                        if loss <= 2:
                            track.pending = match.pending
                    elif 0 < loss <= 2:
                        track.pending = (stamp-gap, previous)
                    drop = loss if loss > 2 else 0
            track.native_id = native[j]
            self._tracks.append(track)
            rows.append(dict(bar, track_id=track.key, track_frames=track.seen,
                             previous_pct=previous, drop_pp=drop))
        return rows
