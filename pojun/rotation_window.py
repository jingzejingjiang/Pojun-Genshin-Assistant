"""Read-only combat rotation popup, owned by the layered HUD's UI thread."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
from typing import TYPE_CHECKING

from PIL import Image

from .overlay_layered import (
    SW_HIDE, SW_SHOWNOACTIVATE, WS_EX_LAYERED, WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_POPUP,
)

if TYPE_CHECKING:
    from .overlay_layered import LayeredTheaterOverlay

WS_EX_TRANSPARENT = 0x20
Bounds = tuple[int, int, int, int]


def _panel_bounds(client: Bounds, size: tuple[int, int], hud: Bounds) -> Bounds:
    """Reserve the party strip on the right, enemy HP above and skills below."""
    ox, oy, w, h = client
    scale = min(1.0, w * .32 / size[0], h * .46 / size[1])
    width, height = (max(1, int(v * scale)) for v in size)
    x = ox + int(.83 * w) - width
    y = oy + int(.44 * h) - height // 2
    hx, hy, hw, hh = hud
    if x < hx + hw and hx < x + width and y < hy + hh and hy < y + height:
        if hy + hh + 8 + height <= oy + int(.72 * h):
            y = hy + hh + 8
        elif hy - 8 - height >= oy + int(.19 * h):
            y = hy - 8 - height
        elif hx - 8 - width >= ox:
            x = hx - 8 - width
    return x, y, width, height


def _client_bounds(hwnd: int) -> Bounds | None:
    user = ctypes.windll.user32
    rect, origin = wt.RECT(), wt.POINT()
    if not user.GetClientRect(wt.HWND(hwnd), ctypes.byref(rect)):
        return None
    if not user.ClientToScreen(wt.HWND(hwnd), ctypes.byref(origin)):
        return None
    if rect.right < 1 or rect.bottom < 1:
        return None
    return origin.x, origin.y, rect.right, rect.bottom


class RotationWindow:
    """An owned system STATIC popup needs no custom WndProc, timers or hotkeys."""

    def __init__(self, owner: LayeredTheaterOverlay):
        self._owner = owner
        self._hwnd = 0
        self._shown = False
        self._image: Image.Image | None = None
        self._bounds: Bounds | None = None

    def _hide(self) -> None:
        if self._shown:
            ctypes.windll.user32.ShowWindow(self._hwnd, SW_HIDE)
            self._shown = False
        self._image = self._bounds = None

    def present(self, image_or_none: Image.Image | None) -> None:
        owner = self._owner
        if (image_or_none is None or sys.platform != "win32" or not owner._hwnd
                or owner._closed or not owner._is_visible):
            self._hide()
            return
        user = ctypes.windll.user32
        game = user.GetForegroundWindow()
        if (not game or game in (self._hwnd, owner._hwnd)
                or (owner._is_target_active and not owner._is_target_active())):
            self._hide()
            return
        client = _client_bounds(game)
        if not client:
            self._hide()
            return
        bounds = _panel_bounds(client, image_or_none.size, owner._bounds())
        if self._image is image_or_none and self._bounds == bounds and self._shown:
            return
        x, y, w, h = bounds
        if not self._hwnd:
            flags = (WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST
                     | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
            self._hwnd = user.CreateWindowExW(
                flags, "STATIC", "TheaterRotation", WS_POPUP, x, y, w, h,
                owner._hwnd, None, None, None,
            )
            if not self._hwnd:
                raise ctypes.WinError()
        image = image_or_none
        if image.size != (w, h):
            image = image.resize((w, h), Image.Resampling.LANCZOS)
        if not owner._present_layered(self._hwnd, image, x, y):
            self._hide()
            return
        self._image, self._bounds = image_or_none, bounds
        if not self._shown:
            user.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
            self._shown = True

    def close(self) -> None:
        self._hide()
        if self._hwnd:
            hwnd, self._hwnd = self._hwnd, 0
            ctypes.windll.user32.DestroyWindow(hwnd)
