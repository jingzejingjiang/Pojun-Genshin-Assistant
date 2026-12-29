"""Short-lived overworld targeting evidence. No input or game state inference."""
from __future__ import annotations

import math

from .enemy_health import read_enemy_bars
from .enemy_tracker import EnemyTracker


class WorldGate:
    """Use one instance per live session and monotonic capture times in seconds.

    Only observe fresh frames with the gameplay HUD. The caller must separately
    enforce foreground, party, input opt-in and HUD checks, and reset on scene loss.
    Two consistent overhead tracks are required. Never hold permission on a miss.
    """

    MAX_AGE = .32  # Same expiry as RuntimeEngine's input frame check.

    def __init__(self):
        self._tracker = EnemyTracker("light")
        self.reset()

    def reset(self, reason="等待可见敌人"):
        self._tracker.reset()
        self._last = None
        self._confirmed = False
        self.count = 0
        self.reason = reason

    def allowed(self, now: float) -> bool:
        """Recheck immediately before dispatch when processing took time."""
        if self._last is not None and not (0 <= now - self._last < self.MAX_AGE):
            self.reset("目标画面过期")
        return self._confirmed

    def observe(self, frame, now: float, *, bars=None) -> bool:
        """Optional bars must be raw read_enemy_bars results from this very frame."""
        self._confirmed = False
        if frame is None or not math.isfinite(now) or (self._last is not None and now <= self._last):
            self.reset("等待新画面")
            return False
        if self._last is not None and now - self._last >= self.MAX_AGE:
            self.reset()
        try:
            # The reader verifies a pointed red track and level text. Keep only
            # overhead bars clear of the minimap, quest list, party and skills.
            detected = read_enemy_bars(frame) if bars is None else bars
            width, height = frame.size
            visible = [
                dict(b) for b in detected
                if not b.get("boss") and 0 < b["percent"] <= 100
                and .13 * width <= b["x"] + b["width"] / 2 <= .84 * width
                and .065 * height <= b["y"] <= .81 * height
                and not (b["x"] < .21 * width and b["y"] < .42 * height)
            ]
            tracks = self._tracker.update(visible, now * 1000, frame.size)
        except Exception:
            self.reset("敌人血条读取失败")
            raise
        self._last = now
        self.count = len(tracks)
        self._confirmed = any(t["track_frames"] >= 2 for t in tracks)
        self.reason = "已确认敌人" if self._confirmed else ("核对敌人血条" if tracks else "等待可见敌人")
        return self._confirmed
