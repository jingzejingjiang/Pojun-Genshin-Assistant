"""Verify combat slots from names, portraits and previously observed deployments."""
from __future__ import annotations

import re
import threading
import time

from .hud_geometry import detect_verdant_dew_shift_px


class PartyReader:
    def __init__(self, catalog, read, diagnostics=None, *, ocr=None):
        self.ocr = ocr
        self.catalog = catalog
        self.read = read
        self.diag = diagnostics
        self._history = {}
        self._busy = threading.Lock()
        self.reset()

    def remember(self, names):
        if len(names)==4 and len(set(names))==4 and all(names):
            self._history = dict(enumerate(names,1))

    def forget(self):
        self._history = {}
        self.reset()

    @property
    def previous_party(self):
        return dict(self._history)

    def reset(self):
        self._state = ({}, {})
        self._last = -1e9

    @property
    def confirmed(self):
        return dict(self._state[1])

    @property
    def visible_party(self):
        """A remembered fourth member is not proof of today's overworld party."""
        seen, confirmed = self._state
        return dict(confirmed) if set(seen) == {1,2,3,4} and seen == confirmed else {}

    def submit(self, frame, now, *, require_visible=False):
        complete = self.visible_party if require_visible else self.confirmed
        if now - self._last < (2800 if len(complete) == 4 else 210):
            return
        w, h = frame.size
        if w < 640 or h < 360 or not self._busy.acquire(False):
            return
        self._last = now
        # Active names shift vertically. A tight right-aligned strip also
        # excludes effects immediately to the left of a two-character name.
        threading.Thread(target=self._read, args=(self._state, frame),
                         name="theater-party", daemon=True).start()

    def _read(self, state, frame):
        started = time.monotonic()
        try:
            seen = {}
            portraits = {}
            shift = detect_verdant_dew_shift_px(frame)
            try:
                from .combat_portraits import read_combat_portraits
                portraits = read_combat_portraits(frame)
            except Exception as exc:
                if self.diag:
                    self.diag.emit("portrait_error",reason=type(exc).__name__)
            from .roster_scan import _recognize
            w,h = frame.size
            dy = round(shift*h/1080)
            # The extra status strip moves all four rows with the number badges.
            # Read one complete name strip first, then retry only missing rows.
            for l,r,top,bottom in ((2185,2357,-22,22),(2200,2322,-11,29),(2240,2322,-18,25)):
                if state is not self._state:
                    return
                crops = {}
                for i, cy in enumerate((357, 479, 600, 722), 1):
                    if i in seen or i in portraits:
                        continue
                    x1 = max(0, min(w - 1, round(w * l / 2560)))
                    y1 = max(0, min(h - 1, round(h * (cy + top) / 1440) + dy))
                    x2 = max(x1 + 1, min(w, round(w * r / 2560)))
                    y2 = max(y1 + 1, min(h, round(h * (cy + bottom) / 1440) + dy))
                    if x2 > x1 and y2 > y1:
                        crops[i] = frame.crop((x1, y1, x2, y2))
                if not crops:
                    break
                strips = [(c.width,c.height,c.convert("RGB").tobytes()) for c in crops.values()]
                values = _recognize(self.ocr,strips)
                for (i,crop),key in zip(crops.items(), strips):
                    text = re.sub(r"[^\u4e00-\u9fffA-Za-z]", "", values.get(key, "") if values else self.read(crop))
                    spec = self.catalog.resolve(text) if len(text) >= 2 else None
                    if spec and text in (spec.name, spec.name_en):
                        seen[i] = spec.name
            self._merge(state, seen, portraits, shift_px=dy, elapsed_ms=round((time.monotonic()-started)*1000))
        finally:
            self._busy.release()

    def _merge(self, state, labels, portraits, **metrics):
        if state is not self._state:
            return
        seen = dict(labels)
        for i, name in portraits.items():
            if i in seen and seen[i] != name:
                seen.pop(i)
                self._history = {}
                continue
            if i in (1,2,3,4) and name and i not in seen and name not in seen.values():
                seen[i] = name
        previous, confirmed = state
        history = self.previous_party
        if any(i in confirmed and confirmed[i]!=n for i,n in seen.items()):
            confirmed = {}
        stable = {i:n for i,n in seen.items() if previous.get(i)==n}
        merged = {**confirmed, **stable}
        conflict = any(i in history and history[i]!=n for i,n in seen.items())
        if conflict:
            self._history = {}
        restored = False
        if len(history)==4 and history==seen:
            # An independent, complete live read corroborates the deployment.
            merged = dict(seen)
            restored = True
        if history and not conflict and len(merged)==3 and all(history[i]==n for i,n in merged.items()):
            merged = history
            restored = True
        if len(set(merged.values())) != len(merged):
            merged = {}
        if state is self._state:
            self._state = (seen, merged)
            if len(merged)==4:
                self.remember([merged[i] for i in range(1,5)])
            if self.diag:
                self.diag.emit("party_check", names=labels, portraits=portraits, confirmed=merged,
                               restored=restored, conflict=conflict, **metrics)
