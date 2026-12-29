"""Draggable overlay geometry in physical, virtual-desktop pixels."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

Bounds = tuple[int, int, int, int]  # left, top, width, height


def clamp_bounds(rect: Bounds, monitor: Bounds) -> Bounds:
    x, y, w, h = rect
    mx, my, mw, mh = monitor
    w = min(max(w, 360), 920, mw)
    h = min(max(h, 150), 400, mh)
    return max(mx, min(x, mx + mw - w)), max(my, min(y, my + mh - h)), w, h


@dataclass(frozen=True)
class Drag:
    mode: str
    origin: Bounds
    start: tuple[int, int]

    def bounds(self, point: tuple[int, int], monitor: Bounds) -> Bounds:
        x, y, w, h = self.origin
        dx, dy = point[0] - self.start[0], point[1] - self.start[1]
        if self.mode == "resize":
            mx, my, mw, mh = monitor
            # Keep top-left anchored as the handle reaches the screen edge.
            raw = x, y, min(w + dx, mx + mw - x), min(h + dy, my + mh - y)
        else:
            raw = x + dx, y + dy, w, h
        return clamp_bounds(raw, monitor)


def load_bounds(path: Path) -> Bounds | None:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        rect = (obj["x"], obj["y"], obj["width"], obj["height"])
        if all(type(n) is int and abs(n) < 1_000_000 for n in rect) and min(rect[2:]) > 0:
            return rect
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def save_bounds(path: Path, rect: Bounds) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    staging.write_text(json.dumps(dict(zip(("x", "y", "width", "height"), rect))), encoding="utf-8")
    staging.replace(path)
