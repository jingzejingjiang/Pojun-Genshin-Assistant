"""Single, caller-verified menu click. Never polls, changes focus or retries.

The caller owns scene classification and must pass the capture timestamp of
the newly verified menu frame, not the timestamp of the model response.
"""
from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from collections.abc import Callable

from ...pipeline.auto_navigator import AspectMode, CanvasMapper, NavigatorConfig
from .foreground_actions import _GameInput, _MODIFIERS


class _MenuBackend(_GameInput):
    def __init__(self):
        super().__init__()
        u, w = self._user32, self._wintypes

        class CursorInfo(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("flags", w.DWORD),
                        ("hCursor", w.HANDLE), ("ptScreenPos", w.POINT)]

        self._cursor_info = CursorInfo
        u.GetCursorInfo.argtypes = [ctypes.POINTER(CursorInfo)]
        u.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
        u.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
        u.FindWindowExW.argtypes = [w.HWND, w.HWND, w.LPCWSTR, w.LPCWSTR]
        u.FindWindowExW.restype = w.HWND
        if hasattr(u, "GetDpiForWindow"):
            u.GetDpiForWindow.argtypes = [w.HWND]

    def menu_visible(self):
        info = self._cursor_info()
        info.cbSize = ctypes.sizeof(info)
        return bool(self._user32.GetCursorInfo(ctypes.byref(info)) and info.flags == 1 and info.hCursor)

    def unobstructed(self, hwnd, x, y):
        u, w = self._user32, self._wintypes
        if u.WindowFromPoint(w.POINT(x, y)) != hwnd:
            return False
        # WindowFromPoint can look through a transparent layered window.
        previous = None
        for _ in range(16):
            previous = u.FindWindowExW(None, previous, "GenshinTheaterLayeredThemeB", None)
            if not previous:
                return True
            if u.IsWindowVisible(previous):
                r = w.RECT()
                if not u.GetWindowRect(previous, ctypes.byref(r)):
                    return False
                if r.left - 2 <= x < r.right + 2 and r.top - 2 <= y < r.bottom + 2:
                    return False
        return False


class CursorOutsideGame(RuntimeError):
    """No mouse movement or click has been dispatched."""


class MenuInput:
    """Target coordinates are physical client pixels from the captured frame."""

    def __init__(self, hwnd_fn: Callable[[], int]):
        self._hwnd = hwnd_fn
        self._api = _MenuBackend() if sys.platform == "win32" else None
        self._lock = threading.Lock()
        self._last = -math.inf
        self._mapper = CanvasMapper(aspect_mode=AspectMode.STRETCH)
        self._config = NavigatorConfig(max_scene_age_s=0.5)

    def emergency_pressed(self):
        return self._api is not None and self._api.is_key_down(self._config.emergency_hotkey_vk)

    def _guard(self, hwnd, stamp, *, returning=False):
        api = self._api
        if not hwnd or hwnd != self._hwnd():
            raise RuntimeError("原神窗口已变化")
        api.verify_game(hwnd)
        if not api.menu_visible():
            raise RuntimeError("菜单光标不可见，已停止点击")
        if self.emergency_pressed() or api.is_key_down(0x1B):
            raise RuntimeError("检测到急停或取消")
        if any(api.is_key_down(vk) for vk in _MODIFIERS):
            raise RuntimeError("检测到修饰键操作")
        if api.is_key_down(2) or api.is_key_down(4):
            raise RuntimeError("检测到鼠标右键或中键")
        if not returning and api.is_key_down(1):
            raise RuntimeError("检测到手动点击")
        if not 0 <= time.monotonic() - stamp <= self._config.max_scene_age_s:
            raise RuntimeError("菜单画面已过期")

    def cursor_return(self, stamp):
        """Read-only check after CursorOutsideGame. Never authorizes a click."""
        hwnd = self._hwnd()
        self._guard(hwnd, stamp, returning=True)
        if not self._api.cursor_inside(hwnd):
            return "outside"
        return "pressed" if self._api.is_key_down(1) else "ready"

    def click(self, x: float, y: float, size: tuple[int, int], stamp: float) -> bool:
        """Click exactly once or raise. The next step requires another fresh frame."""
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("上次菜单操作尚未结束")
        try:
            api = self._api
            if api is None:
                raise RuntimeError("仅支持 Windows 原神客户端")
            if not (isinstance(size, tuple) and len(size) == 2 and all(type(n) is int and n > 0 for n in size)
                    and all(isinstance(n, (float, int)) and math.isfinite(n) for n in (x, y, stamp))
                    and 0 <= x < size[0] and 0 <= y < size[1]):
                raise RuntimeError("菜单坐标或时间戳无效")
            if stamp <= self._last or time.monotonic() - self._last < self._config.min_action_interval_s:
                raise RuntimeError("请等待新的菜单画面")
            hwnd = self._hwnd()
            self._guard(hwnd, stamp)
            geom = api.get_client_geometry(hwnd)
            if (geom.width, geom.height) != size:
                raise RuntimeError("游戏客户区与截图尺寸不符")
            target = self._mapper.map_ref_point(x * 1920 / size[0], y * 1080 / size[1], geom)
            sx, sy = target.screen_x, target.screen_y
            if not (0 <= sx - geom.virtual_left < geom.virtual_width
                    and 0 <= sy - geom.virtual_top < geom.virtual_height):
                raise RuntimeError("菜单目标位于屏幕外")
            if not api.unobstructed(hwnd, sx, sy):
                raise RuntimeError("菜单目标被浮窗或其他窗口遮挡")
            if not api.cursor_inside(hwnd):
                raise CursorOutsideGame("鼠标移回游戏后继续")
            if api.get_foreground_window() != hwnd or self._hwnd() != hwnd:
                raise RuntimeError("原神窗口已切换或失焦")
            self._last = time.monotonic()
            if not api.send_mouse_move(target.sendinput_x, target.sendinput_y):
                raise RuntimeError("Windows 未能定位菜单目标")
            self._guard(hwnd, stamp)
            ax, ay = api.get_cursor_pos()
            if (abs(sx-ax) > 2 or abs(sy-ay) > 2 or api.get_client_geometry(hwnd) != geom
                    or not api.unobstructed(hwnd, ax, ay) or api.get_foreground_window() != hwnd):
                raise RuntimeError("菜单位置或焦点已有变化")
            if not api.send_mouse_button(True):
                raise RuntimeError("Windows 未能按下菜单按钮")
            try:
                time.sleep(self._config.click_hold_s)
            finally:
                if not api.send_mouse_button(False):
                    raise RuntimeError("Windows 未能释放菜单按钮")
            return True
        finally:
            self._lock.release()
