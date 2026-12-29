"""Foreground-only acknowledgement for the single displayed combat action.

No hooks, event stream, persistent input history or input synthesis. The
existing HUD timer may sample one button; only a one-shot flag crosses to
the capture thread.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from collections.abc import Callable

_KEYS = {"普攻": 0x01, "重击": 0x01, "E": 0x45, "长按E": 0x45, "Q": 0x51}
_MAX_AGE = 0.350
_HOLD = 0.250


def _foreground(hwnd: int) -> bool:
    """The HWND comes from the verified game capture, never from the foreground."""
    if not hwnd or sys.platform != "win32":
        return False
    api = ctypes.windll.user32
    api.GetForegroundWindow.restype = ctypes.c_void_p
    if api.GetForegroundWindow() != hwnd or api.IsIconic(hwnd) or not api.IsWindowVisible(hwnd):
        return False
    title = ctypes.create_unicode_buffer(128)
    api.GetWindowTextW(hwnd, title, len(title))
    return title.value in ("原神", "Genshin Impact", "云·原神") and api.GetForegroundWindow() == hwnd


def _down(key: int) -> bool:
    # Use only the instantaneous high bit. The low bit may reflect input
    # from before our prompt or from an unrelated foreground window.
    return bool(ctypes.windll.user32.GetAsyncKeyState(key) & 0x8000)


class CombatInput:
    def __init__(self, game_hwnd: Callable[[], int]):
        self._hwnd = game_hwnd
        self._lock = threading.Lock()
        self._cue: tuple[int, str, int] | None = None
        self._updated = 0.0
        self._clear_edge()

    def _clear_edge(self):
        self._pressed = None
        self._held_since = None
        self._last_sample = self._ack_at = None

    def pause(self):
        with self._lock:
            self._cue = None
            self._clear_edge()

    def prompt(self, slot: int, action: str, index: int):
        if action not in _KEYS or slot not in (1, 2, 3, 4):
            self.pause()
            return
        with self._lock:
            now = time.monotonic()
            cue = (slot, action, index)
            if self._cue != cue or now - self._updated > _MAX_AGE:
                self._clear_edge()
            self._cue = cue
            self._updated = now

    def _active(self, now: float) -> bool:
        if self._cue is None or now - self._updated > _MAX_AGE:
            return False
        return _foreground(self._hwnd())

    def sample(self):
        """UI timer. Ignore a button already held on focus or prompt change."""
        with self._lock:
            try:
                now = time.monotonic()
                if not self._active(now):
                    self._clear_edge()
                    return
                # Capture may keep renewing the cue while the UI timer stalls.
                # A gap in samples cannot establish a continuous long press.
                if self._last_sample is not None and not 0 <= now - self._last_sample <= _MAX_AGE:
                    self._clear_edge()
                self._last_sample = now
                action = self._cue[1]
                down = _down(_KEYS[action])
                if down and self._pressed is False:
                    if action in ("重击", "长按E"):
                        self._held_since = now
                    else:
                        self._ack_at = now
                if not down and self._held_since is not None:
                    if now - self._held_since >= _HOLD:
                        self._ack_at = now
                    self._held_since = None
                self._pressed = down
            except Exception:
                self._clear_edge()

    def take(self, active: int) -> tuple[int, str, int] | None:
        with self._lock:
            if self._ack_at is None:
                return None
            stamp, self._ack_at = self._ack_at, None
            try:
                now = time.monotonic()
                if 0 <= now - stamp <= _MAX_AGE and self._active(now) and self._cue[0] == active:
                    return self._cue
            except Exception:
                self._clear_edge()
            return None
