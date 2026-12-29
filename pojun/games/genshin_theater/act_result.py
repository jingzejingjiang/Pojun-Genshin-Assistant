"""Read settlement banners off the capture thread. No victory by timeout."""
from __future__ import annotations

import re
import threading


def classify_banner(text: str, theater: bool) -> str:
    line = re.sub(r"\s+", "", text).lower()
    if any(k in line for k in ("失败", "重试", "重新挑战", "挑战中断", "放弃", "未完成",
                                "未达成", "未成功", "defeat", "failed", "retry")):
        return "cancel"
    if any(k in line for k in ("本幕挑战成功", "演出成功", "本幕演出完成", "本幕挑战完成")):
        return "win"
    if theater or re.search(r"第[一二三四五六七八九十百0-9]+幕|幻想真境剧诗", line):
        if any(k in line for k in ("挑战成功", "挑战达成", "挑战胜利", "挑战完成", "演出完成",
                                    "challengesuccess", "challengecompleted")):
            return "win"
    return ""


class ActResult:
    """Only distinct, recent observations from the same uninterrupted exit count."""

    def __init__(self):
        self._worker = threading.Lock()
        self._generation = 0
        self.reset()

    def reset(self):
        self._generation += 1
        self._result = None
        self._started = None
        self._last_probe = -1e9
        self._hits = 0
        self._last_win = -1e9

    def _scan(self, generation, now_ms, crops, read, theater):
        try:
            verdict = classify_banner(read(crops), theater)
            self._result = (generation, now_ms, verdict)
        finally:
            self._worker.release()

    def observe(self, frame, now_ms, read, *, theater=False, blocking=False):
        if self._started is None:
            self._started = now_ms
        if now_ms - self._started > 12000:
            return "cancel"
        if self._result is None and now_ms - self._last_probe >= 300 and self._worker.acquire(False):
            self._last_probe = now_ms
            w, h = frame.size
            crops = [frame.crop((int(w*.28), int(h*y), int(w*.72), int(h*(y+.145))))
                     for y in (.105, .23, .375)]
            args = (self._generation, now_ms, crops, read, theater)
            if blocking:
                self._scan(*args)
            else:
                threading.Thread(target=self._scan, args=args, daemon=True, name="theater-result").start()
        result = self._result
        if result is not None:
            self._result = None
            generation, stamp, verdict = result
            if generation == self._generation and now_ms - stamp <= 2200:
                if verdict == "cancel":
                    return "cancel"
                if verdict == "win":
                    self._hits = self._hits + 1 if stamp - self._last_win < 2500 else 1
                    self._last_win = stamp
                elif self._hits < 2:
                    self._hits = 0
        return "win" if self._hits >= 2 else ""
