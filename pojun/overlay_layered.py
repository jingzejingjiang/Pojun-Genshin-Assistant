"""Theme B (genshin_gold) Anti-Aliased Win32 UpdateLayeredWindow Overlay.

Pure Pillow (4x supersampling) + Win32 UpdateLayeredWindow (32-bit premultiplied BGRA).
Zero Tkinter, zero WebView2, zero pycairo. Preserves overlay_v2.py as rollback backup.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from .overlay_settings import read_settings, settings_path

from .core.hud_model import (
    HudSlotGroup,
    HudStepItem,
    HudViewModel,
    ThemeProfile,
    default_neutral_theme,
)
from .games.genshin_theater.hud_theme import (
    DEFAULT_BADGE_STYLE,
    ELEMENT_BADGE_COLORS,
    GENSHIN_GOLD_THEME,
    GENSHIN_ICON_TO_ZH_PATH,
    GENSHIN_ICONS_DIR,
    build_genshin_hud_view_model,
    load_genshin_icon_map,
    normalize_theater_rotation_steps,
    resolve_theater_ribbon_title,
    split_theater_slots,
    uses_online_planning,
)
from .overlay_v2 import OverlayV2State
from .core.overlay_geometry import Bounds, Drag, clamp_bounds, load_bounds, save_bounds

REPO_ROOT = Path(__file__).resolve().parents[1]
ICONS_DIR = GENSHIN_ICONS_DIR
ICON_TO_ZH_PATH = GENSHIN_ICON_TO_ZH_PATH
FORCE_FLAG_PATH = REPO_ROOT / "data" / "force_recognize.flag"
PREVIEW_PATH = REPO_ROOT / "data" / "theme_b_preview.png"
PLACEMENT_PATH = REPO_ROOT / "data" / "overlay_placement.json"

# Win32 constants
WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
WM_DESTROY = 0x0002
WM_TIMER = 0x0113
WM_DISPLAYCHANGE = 0x007E
WM_DPICHANGED = 0x02E0
WM_NCHITTEST = 0x0084
WM_MOUSEACTIVATE = 0x0021
WM_SETCURSOR = 0x0020
WM_CANCELMODE = 0x001F
WM_CAPTURECHANGED = 0x0215
WM_LBUTTONUP = 0x0202
MA_NOACTIVATE = 3
IDC_SIZEALL = 32646
IDC_SIZENWSE = 32642
IDC_HAND = 32649
VK_LBUTTON = 1
WM_LBUTTONDOWN = 0x0201
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_CLOSE = 0x0010
WM_USER = 0x0400
WM_APP_REFRESH = WM_USER + 42
HTTRANSPARENT = -1
HTCLIENT = 1
VK_F9 = 0x78
HOTKEY_F9_ID = 9101
TIMER_POLL_ID = 1
TIMER_HOTKEY_FALLBACK_ID = 2
TIMER_DRAG_ID = 3
TIMER_INPUT_ID = 4
POLL_INTERVAL_MS = 100
HOTKEY_FALLBACK_MS = 33
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
MONITOR_DEFAULTTONEAREST = 2

# Backward-compatible Theme B palette aliases derived from GENSHIN_GOLD_THEME
# (Single source of truth lives in games/genshin_theater/hud_theme.py)
COL_BG = GENSHIN_GOLD_THEME.bg
COL_BG_INNER = GENSHIN_GOLD_THEME.bg_inner
COL_GOLD = GENSHIN_GOLD_THEME.accent
COL_GOLD_DIM = GENSHIN_GOLD_THEME.accent_dim
COL_GOLD_BTN_TOP = GENSHIN_GOLD_THEME.btn_top
COL_GOLD_BTN_BOT = GENSHIN_GOLD_THEME.btn_bot
COL_BTN_TEXT = GENSHIN_GOLD_THEME.btn_text
COL_SILVER = GENSHIN_GOLD_THEME.secondary
COL_SILVER_BG = GENSHIN_GOLD_THEME.secondary_bg
COL_TEXT = GENSHIN_GOLD_THEME.text
COL_TEXT_MUTED = GENSHIN_GOLD_THEME.text_muted
COL_CYAN = GENSHIN_GOLD_THEME.info_dot
COL_GREEN = GENSHIN_GOLD_THEME.ok_dot
COL_RIBBON_BG = GENSHIN_GOLD_THEME.ribbon_bg
COL_GOLD_BRIGHT = GENSHIN_GOLD_THEME.accent_bright
COL_GOLD_GLOW = GENSHIN_GOLD_THEME.accent_glow
COL_BOSS_BG = GENSHIN_GOLD_THEME.pill_bg
COL_BOSS_BORDER = GENSHIN_GOLD_THEME.pill_border
COL_BOSS_TEXT = GENSHIN_GOLD_THEME.pill_text


@dataclass
class OverlayState(OverlayV2State):
    """Backward-compatible state extending OverlayV2State with badge-flow & boss-tip fields."""

    rotation_steps: list[Any] = field(default_factory=list)
    active_step_idx: int = -1
    boss_counter_tip: str = ""
    portraits: tuple = ()
    opponent: str = ""
    simulation_detail: str = ""


def _normalize_rotation_steps(raw_steps: Any) -> list[dict[str, Any]]:
    """Backward-compatible wrapper delegating to Genshin hud_theme helper."""
    return normalize_theater_rotation_steps(raw_steps)


def _badge_style(element: str) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    return GENSHIN_GOLD_THEME.badge_style(element)

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", ctypes.c_uint32 * 3)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HANDLE),
        ("hIcon", wt.HANDLE),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HANDLE),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HANDLE),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("rcMonitor", wt.RECT),
        ("rcWork", wt.RECT),
        ("dwFlags", wt.DWORD),
    ]


_WIN32_PROTOS_CONFIGURED = False


def _configure_win32_prototypes() -> None:
    """Declare 64-bit-safe argtypes/restype for all Win32 functions used by LayeredTheaterOverlay."""
    global _WIN32_PROTOS_CONFIGURED
    if sys.platform != "win32" or _WIN32_PROTOS_CONFIGURED:
        return
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HMODULE

    kernel32.GetLastError.argtypes = []
    kernel32.GetLastError.restype = wt.DWORD

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wt.ATOM

    user32.CreateWindowExW.argtypes = [
        wt.DWORD,
        wt.LPCWSTR,
        wt.LPCWSTR,
        wt.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wt.HWND,
        wt.HMENU,
        wt.HINSTANCE,
        wt.LPVOID,
    ]
    user32.CreateWindowExW.restype = wt.HWND

    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t

    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wt.BOOL

    user32.SetWindowPos.argtypes = [
        wt.HWND,
        wt.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wt.UINT,
    ]
    user32.SetWindowPos.restype = wt.BOOL

    user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
    user32.RegisterHotKey.restype = wt.BOOL

    user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wt.BOOL

    user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t

    user32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
    user32.KillTimer.restype = wt.BOOL

    user32.DestroyWindow.argtypes = [wt.HWND]
    user32.DestroyWindow.restype = wt.BOOL

    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.PostMessageW.restype = wt.BOOL

    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None

    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short

    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wt.HWND

    user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    user32.GetCursorPos.restype = wt.BOOL
    user32.SetCapture.argtypes = [wt.HWND]
    user32.SetCapture.restype = wt.HWND
    user32.GetCapture.argtypes = []
    user32.GetCapture.restype = wt.HWND
    user32.ReleaseCapture.argtypes = []
    user32.ReleaseCapture.restype = wt.BOOL
    user32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
    user32.LoadCursorW.restype = wt.HANDLE
    user32.SetCursor.argtypes = [wt.HANDLE]
    user32.SetCursor.restype = wt.HANDLE
    user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
    user32.MonitorFromPoint.restype = wt.HMONITOR

    user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    user32.MonitorFromWindow.restype = wt.HMONITOR

    user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFO)]
    user32.GetMonitorInfoW.restype = wt.BOOL

    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.GetMessageW.restype = wt.BOOL

    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.TranslateMessage.restype = wt.BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t

    user32.GetDC.argtypes = [wt.HWND]
    user32.GetDC.restype = wt.HDC

    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user32.ReleaseDC.restype = ctypes.c_int

    user32.UpdateLayeredWindow.argtypes = [
        wt.HWND,
        wt.HDC,
        ctypes.POINTER(POINT),
        ctypes.POINTER(SIZE),
        wt.HDC,
        ctypes.POINTER(POINT),
        wt.COLORREF,
        ctypes.POINTER(BLENDFUNCTION),
        wt.DWORD,
    ]
    user32.UpdateLayeredWindow.restype = wt.BOOL

    gdi32 = ctypes.windll.gdi32
    gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi32.CreateCompatibleDC.restype = wt.HDC

    gdi32.CreateDIBSection.argtypes = [
        wt.HDC,
        ctypes.c_void_p,  # Shared gdi32 also accepts the capture backend's BITMAPINFO.
        wt.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wt.HANDLE,
        wt.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wt.HBITMAP

    gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    gdi32.SelectObject.restype = wt.HGDIOBJ

    gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    gdi32.DeleteObject.restype = wt.BOOL

    gdi32.DeleteDC.argtypes = [wt.HDC]
    gdi32.DeleteDC.restype = wt.BOOL

    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
    except Exception:
        pass

    _WIN32_PROTOS_CONFIGURED = True


def _enable_per_monitor_v2_dpi() -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            shcore = ctypes.windll.shcore
            shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
            shcore.SetProcessDpiAwareness.restype = ctypes.c_long
            shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


@lru_cache(maxsize=64)
def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = [
        fonts_dir / ("msyhbd.ttc" if bold else "msyh.ttc"),
        fonts_dir / "segoeui.ttf",
        fonts_dir / "arial.ttf",
    ]
    for path in candidates:
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _load_zh_to_icon_map() -> dict[str, Path]:
    return load_genshin_icon_map(ICONS_DIR, ICON_TO_ZH_PATH)


def _to_premultiplied_bgra(img_rgba: Image.Image) -> bytes:
    """Convert RGBA Pillow image to strictly premultiplied BGRA bytes (B,G,R <= A)."""
    rgba = img_rgba.convert("RGBA")
    try:
        import numpy as np
    except ImportError:
        out = bytearray(rgba.width * rgba.height * 4)
        idx = 0
        for r, g, b, a in rgba.getdata():
            out[idx] = (b * a + 127) // 255
            out[idx + 1] = (g * a + 127) // 255
            out[idx + 2] = (r * a + 127) // 255
            out[idx + 3] = a
            idx += 4
        return bytes(out)

    arr = np.asarray(rgba, dtype=np.uint16)
    a = arr[:, :, 3:4]
    rgb_pre = (arr[:, :, :3] * a + 127) // 255
    bgra = np.empty_like(arr, dtype=np.uint8)
    bgra[:, :, 0] = rgb_pre[:, :, 2].astype(np.uint8)  # B
    bgra[:, :, 1] = rgb_pre[:, :, 1].astype(np.uint8)  # G
    bgra[:, :, 2] = rgb_pre[:, :, 0].astype(np.uint8)  # R
    bgra[:, :, 3] = a[:, :, 0].astype(np.uint8)        # A
    return bgra.tobytes()


def _draw_diamond(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, fill: tuple[int, int, int, int]) -> None:
    draw.polygon([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], fill=fill)


def _split_slots(state: OverlayV2State) -> tuple[list[str], list[str]]:
    """Backward-compatible wrapper delegating to Genshin hud_theme helper."""
    return split_theater_slots(state.squad_line or "")


def _stage_ribbon_title(state: OverlayV2State) -> str:
    """Backward-compatible wrapper delegating to Genshin hud_theme helper."""
    return resolve_theater_ribbon_title(state)


def _compute_dock_rect(
    screen_w: int,
    screen_h: int,
    *,
    origin_x: int = 0,
    origin_y: int = 0,
) -> tuple[int, int, int, int]:
    """Anchor top-left red-box region: (52, 203) at 2560x1440."""
    sx = screen_w / 2560.0
    sy = screen_h / 1440.0
    x = int(origin_x) + int(round(52 * sx))
    y = int(origin_y) + int(round(203 * sy))
    w = max(460, int(round(548 * sx)))
    h = max(196, int(round(196 * sy)))
    return x, y, w, h


def _get_monitor_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """Return (left, top, width, height) for the monitor containing hwnd."""
    if sys.platform != "win32" or not hwnd:
        return None
    user32 = ctypes.windll.user32
    hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    return _monitor_bounds(hmon)


def _monitor_at(x: int, y: int) -> Bounds | None:
    hmon = ctypes.windll.user32.MonitorFromPoint(wt.POINT(x, y), MONITOR_DEFAULTTONEAREST)
    return _monitor_bounds(hmon)


def _monitor_bounds(hmon: int) -> Bounds | None:
    user32 = ctypes.windll.user32
    if not hmon:
        return None
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return None
    rc = mi.rcMonitor
    w = int(rc.right - rc.left)
    h = int(rc.bottom - rc.top)
    if w <= 0 or h <= 0:
        return None
    return int(rc.left), int(rc.top), w, h


def _fit_line(draw, text, font, limit):
    """Return the largest fitting prefix and the unshown suffix."""
    text = text.strip()
    if draw.textlength(text, font=font) <= limit:
        return text, ""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(text[:mid], font=font) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip(), text[lo:].lstrip()


def _recommendation_lines(draw, lines, font, limit):
    rows = []
    for text in lines:
        while text and len(rows) < 2:
            row, text = _fit_line(draw, text, font, limit)
            if not row:
                break
            if text and rows:
                row = _fit_line(draw, row, font, limit - draw.textlength("…", font=font))[0] + "…"
            rows.append(row)
        if len(rows) == 2:
            break
    return rows


class LayeredHudRenderer:
    """Game-agnostic 4x supersampled anti-aliased Pillow HUD renderer.

    Renders strictly from an injected ``ThemeProfile`` and ``HudViewModel`` with
    zero game-specific wording, icon paths, or palette constants.
    """

    def __init__(
        self,
        width: int,
        height: int,
        *,
        theme: ThemeProfile | None = None,
        icon_map: dict[str, Path] | None = None,
    ) -> None:
        self.width = int(width)
        self.height = int(height)
        self.ss = 4  # 4x supersampling for crisp vector edges & true rounded corners
        self.theme: ThemeProfile = theme if theme is not None else default_neutral_theme()
        self._icon_map: dict[str, Path] = dict(icon_map) if icon_map is not None else {}
        self._icon_cache: dict[tuple[str, int, bool], Image.Image] = {}
        self.close_rect: tuple[int, int, int, int] = (self.width - 42, 16, self.width - 16, 42)
        self.btn_rect: tuple[int, int, int, int] = (self.width - 118, self.height - 52, self.width - 22, self.height - 20)
        self.chat_rect = None

    def set_theme(self, theme: ThemeProfile) -> None:
        """Hot-swap the active ThemeProfile without rebuilding the window."""
        self.theme = theme

    def set_icon_map(self, icon_map: dict[str, Path]) -> None:
        """Update the injected icon lookup map and invalidate cached thumbnails."""
        self._icon_map = dict(icon_map)
        self._icon_cache.clear()

    def _get_circular_avatar(self, name: str, diam: int, disabled: bool) -> Image.Image | None:
        if not name:
            return None
        key = (name, diam, disabled)
        if key in self._icon_cache:
            return self._icon_cache[key]
        path = self._icon_map.get(name) or self._icon_map.get(name.lower())
        if path is None or path.name.startswith("UI_AvatarIcon_Side_") or not path.exists():
            return None
        try:
            src = Image.open(path).convert("RGBA").resize((diam, diam), Image.Resampling.LANCZOS)
            if disabled:
                gray = src.convert("LA").convert("RGBA")
                src = Image.blend(src, gray, 0.78)
            mask = Image.new("L", (diam, diam), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, diam - 1, diam - 1), fill=255)
            out = Image.new("RGBA", (diam, diam), (0, 0, 0, 0))
            out.paste(src, (0, 0), mask)
            if len(self._icon_cache) >= 48:
                self._icon_cache.clear()
            self._icon_cache[key] = out
            return out
        except Exception:
            return None

    def _draw_pill_tip(
        self,
        base: Image.Image,
        tip: str,
        *,
        right_edge: int,
        top_y: int,
        min_left_x: int,
    ) -> None:
        """Render a compact capsule tag in the top header using 4x AA."""
        clean = " ".join(tip.replace("\n", " ").split()).strip()
        if not clean:
            return
        t = self.theme
        ss = self.ss
        f_pill = _load_font(max(8, int(round(11 * t.font_scale))) * ss, bold=True)
        tmp_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        pad_x = 8 * ss
        max_pill_w = max(48 * ss, (right_edge - min_left_x) * ss)
        shown = clean
        while len(shown) > 2 and tmp_draw.textlength(shown, font=f_pill) + pad_x * 2 > max_pill_w:
            shown = shown[:-2] + "…"
        txt_w = tmp_draw.textlength(shown, font=f_pill)
        pill_w = int(round(txt_w + pad_x * 2))
        pill_h = 20 * ss
        layer = Image.new("RGBA", (pill_w + 4 * ss, pill_h + 4 * ss), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        ox, oy = 2 * ss, 2 * ss
        ld.rounded_rectangle(
            (ox, oy, ox + pill_w, oy + pill_h),
            radius=pill_h // 2,
            fill=t.pill_bg,
            outline=t.pill_border,
            width=max(2, int(1.2 * ss)),
        )
        ld.text((ox + pad_x, oy + 3 * ss), shown, font=f_pill, fill=t.pill_text)
        pill_1x = layer.resize(
            (max(1, layer.width // ss), max(1, layer.height // ss)),
            Image.Resampling.LANCZOS,
        )
        px = right_edge - pill_1x.width
        py = top_y
        if px >= min_left_x - 2:
            base.alpha_composite(pill_1x, (px, py))

    def _draw_step_badge_flow(
        self,
        base: Image.Image,
        steps: tuple[HudStepItem, ...],
        *,
        left_x: int,
        right_limit: int,
        center_y: int,
        active_step_idx: int = -1,
    ) -> None:
        """Render 4x supersampled step badge flow strip from HudStepItem entries."""
        if not steps or right_limit <= left_x + 48:
            return
        t = self.theme
        ss = self.ss
        strip_w = right_limit - left_x
        strip_h = 38
        canvas = Image.new("RGBA", (strip_w * ss, strip_h * ss), (0, 0, 0, 0))
        cd = ImageDraw.Draw(canvas)

        av_d = 24 * ss
        cy = (strip_h * ss) // 2
        f_mono = _load_font(max(8, int(round(10 * t.font_scale))) * ss, bold=True)
        f_badge = _load_font(max(8, int(round(10 * t.font_scale))) * ss, bold=True)
        f_sep = _load_font(max(10, int(round(14 * t.font_scale))) * ss, bold=True)
        sep_w = int(round(cd.textlength("›", font=f_sep))) + 6 * ss

        cur_x = 3 * ss
        max_x = (strip_w - 2) * ss
        for idx, step in enumerate(steps):
            name = step.name
            action = step.action
            tag = step.tag
            show_glow = bool(step.glow)
            is_active = active_step_idx >= 0 and idx == active_step_idx

            badge_txt = action[:3] if action else "•"
            bw_txt = cd.textlength(badge_txt, font=f_badge)
            badge_w = max(18 * ss, int(round(bw_txt + 10 * ss)))
            badge_h = 16 * ss
            step_w = av_d + 4 * ss + badge_w
            needed = step_w + (sep_w if idx > 0 else 0)
            if cur_x + needed > max_x:
                break

            if idx > 0:
                cd.text((cur_x + 2 * ss, cy - 9 * ss), "›", font=f_sep, fill=t.accent_dim)
                cur_x += sep_w

            ax = cur_x
            ay = cy - av_d // 2
            if is_active:
                cd.ellipse(
                    (ax - 3 * ss, ay - 3 * ss, ax + av_d + 3 * ss, ay + av_d + 3 * ss),
                    outline=t.accent_glow,
                    width=max(2, int(2.2 * ss)),
                )
                cd.ellipse(
                    (ax - 1 * ss, ay - 1 * ss, ax + av_d + 1 * ss, ay + av_d + 1 * ss),
                    fill=t.bg_inner,
                    outline=t.accent_bright,
                    width=max(2, int(1.8 * ss)),
                )
            else:
                cd.ellipse(
                    (ax - 1 * ss, ay - 1 * ss, ax + av_d + 1 * ss, ay + av_d + 1 * ss),
                    fill=t.bg_inner,
                    outline=t.accent,
                    width=max(2, int(1.1 * ss)),
                )

            av_img = self._get_circular_avatar(name, av_d - 2 * ss, disabled=False)
            if av_img is not None:
                canvas.alpha_composite(av_img, (ax + ss, ay + ss))
            else:
                short = name[:1] if name else str(idx + 1)
                tw = cd.textlength(short, font=f_mono)
                cd.text(
                    (ax + (av_d - tw) / 2, ay + (av_d - 11 * ss) / 2),
                    short,
                    font=f_mono,
                    fill=t.accent_bright if is_active else t.accent,
                )

            bx = ax + av_d + 3 * ss
            by = cy - badge_h // 2
            b_fill, b_txt_col = t.badge_style(tag)
            if show_glow:
                cd.rounded_rectangle(
                    (bx - 2 * ss, by - 2 * ss, bx + badge_w + 2 * ss, by + badge_h + 2 * ss),
                    radius=(badge_h + 4 * ss) // 2,
                    outline=t.accent_glow,
                    width=max(2, int(1.8 * ss)),
                )
            cd.rounded_rectangle(
                (bx, by, bx + badge_w, by + badge_h),
                radius=5 * ss,
                fill=b_fill,
                outline=t.accent_bright if (show_glow or is_active) else t.badge_border_default,
                width=max(1, int((1.5 if show_glow else 1.0) * ss)),
            )
            cd.text(
                (bx + (badge_w - bw_txt) / 2, by + 2 * ss),
                badge_txt,
                font=f_badge,
                fill=b_txt_col,
            )

            cur_x = bx + badge_w

        strip_1x = canvas.resize((strip_w, strip_h), Image.Resampling.LANCZOS)
        base.alpha_composite(strip_1x, (left_x, center_y - strip_h // 2))

    def _draw_slot_groups(
        self,
        base: Image.Image,
        td: ImageDraw.ImageDraw,
        groups: tuple[HudSlotGroup, ...],
        *,
        pad: int,
        f_slot_lbl: ImageFont.FreeTypeFont | ImageFont.ImageFont,
        f_slot_txt: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    ) -> None:
        t = self.theme
        compact_combat = len(groups) == 1 and groups[0].label == "当前队伍"
        row_y = pad + (57 if compact_combat else 62)
        diam = 46
        gap = 12
        cur_x = pad + 18

        for g_idx, group in enumerate(groups):
            slot_count = max(group.capacity, len(group.items))
            if slot_count <= 0:
                continue
            is_accent = group.ring_style != "muted"
            lbl_col = t.accent if is_accent else t.secondary
            td.text((cur_x, pad + (39 if compact_combat else 44)), group.label, font=f_slot_lbl, fill=lbl_col)

            for i in range(slot_count):
                item = group.items[i] if i < len(group.items) else None
                name = item.label if item is not None else ""
                icon_key = (item.icon_key or name) if item is not None else ""
                disabled = bool(item.disabled) if item is not None else (not is_accent)
                px = cur_x + i * (diam + gap)

                if is_accent:
                    td.ellipse(
                        (px - 3, row_y - 3, px + diam + 3, row_y + diam + 3),
                        outline=t.accent_dim,
                        width=1,
                    )
                    td.ellipse(
                        (px - 1, row_y - 1, px + diam + 1, row_y + diam + 1),
                        fill=t.bg_inner,
                        outline=t.accent,
                        width=2,
                    )
                else:
                    td.ellipse(
                        (px - 1, row_y - 1, px + diam + 1, row_y + diam + 1),
                        fill=t.secondary_bg,
                        outline=t.secondary,
                        width=1,
                    )

                av = self._get_circular_avatar(icon_key, diam - 2, disabled=disabled)
                if av is not None:
                    base.alpha_composite(av, (px + 1, row_y + 1))
                else:
                    if item is not None and item.placeholder:
                        short = item.placeholder
                    elif name:
                        short = name[:2]
                    else:
                        short = f"{group.empty_prefix}{i + 1}"
                    font_used = f_slot_lbl if is_accent else f_slot_txt
                    y_off = 14 if is_accent else 13
                    tw = td.textlength(short, font=font_used)
                    td.text(
                        (px + (diam - tw) / 2, row_y + (diam - y_off) / 2),
                        short,
                        font=font_used,
                        fill=lbl_col,
                    )

                if name:
                    lbl = name[:4]
                    lw = td.textlength(lbl, font=f_slot_txt)
                    txt_col = t.text if is_accent else t.text_muted
                    td.text((px + (diam - lw) / 2, row_y + diam + 4), lbl, font=f_slot_txt, fill=txt_col)

            cur_x += slot_count * (diam + gap)
            if g_idx < len(groups) - 1:
                div_x = cur_x + 4
                td.line((div_x, row_y + 2, div_x, row_y + diam + 8), fill=t.group_divider, width=1)
                cur_x = div_x + 16

    def _draw_portraits(self, base, draw, vm, items, bottom, pad):
        """Number the choices on planning screens."""
        theme = self.theme
        width = self.width - 2 * (pad + 14)
        top = pad + 45
        members = list(enumerate(items, 1))
        # Show an entire ordinary roster. In a short window the portrait
        # number takes priority over the label, never over another candidate.
        band = bottom - top
        two_rows = len(members) > 8 and band >= 60 and width >= 398
        limit = max(12, width // 44) if not two_rows else max(12, 2 * (width // 76))
        if len(members) > limit:
            selected = next((i for i, member in members if member.highlight), 1)
            offset = min(len(members) - limit, max(0, selected - limit // 2))
            members = members[offset:offset + limit]
        if not members:
            return
        columns = (len(members) + 1) // 2 if two_rows else len(members)
        cell = width // columns
        if two_rows:
            band = (band - 3) // 2
        compact = band < 70
        inline = compact and (cell >= 92 or two_rows)
        show_name = inline or band >= 48
        label_h = 0 if inline or not show_name else (16 if compact or cell < 90 else 20)
        diameter = min(cell - (4 if cell < 40 else 10), max(20, band - label_h - 3), 122)
        if inline:
            diameter = min(diameter, cell - (42 if two_rows else 57))
        for i, (number, member) in enumerate(members):
            row, column = divmod(i, columns)
            row_top = top + row * (band + 3)
            row_bottom = row_top + band
            cy = row_top + (band - label_h) // 2
            left = pad + 14 + cell * column
            cx = left + (diameter // 2 + 6 if inline else cell // 2)
            x, y = cx - diameter // 2, cy - diameter // 2
            accent = member.highlight
            ring = theme.accent_bright if accent else theme.accent if vm.groups else theme.secondary
            if accent:
                draw.rounded_rectangle((left + 1, row_top - 1, left + cell - 2, row_bottom + 1),
                                       radius=8, fill=theme.ribbon_bg, outline=theme.accent, width=1)
            draw.ellipse((x, y, x + diameter - 1, y + diameter - 1),
                         fill=theme.bg_inner, outline=ring, width=2 if accent else 1)
            rim = 2 if accent else 1
            avatar = self._get_circular_avatar(member.icon_key, diameter - rim * 2, member.disabled)
            if avatar:
                base.alpha_composite(avatar, (x + rim, y + rim))
            else:
                draw.text((cx, cy), (member.label or "?")[:1], font=_load_font(max(12, diameter // 3), bold=True),
                          anchor="mm", fill=theme.text)
            radius = min(11, max(7, diameter // 6))
            px, py = x + radius - 3, y + diameter - radius + 1
            draw.ellipse((px - radius, py - radius, px + radius, py + radius),
                         fill=ring if accent else theme.bg_inner, outline=ring)
            draw.text((px, py), str(number), anchor="mm", font=_load_font(radius + (2 if number >= 10 else 3), bold=True),
                      fill=theme.btn_text if accent else theme.text)
            if show_name:
                label = member.label
                text_x = x + diameter + (2 if two_rows else 5) if inline else cx
                space = left + cell - text_x - 1 if inline else cell - 4
                size = 11 if compact or cell < 82 else min(16, max(12, cell // 9))
                font = _load_font(size, bold=True)
                if draw.textlength(label, font=font) > space:
                    label = label.split(" Lv.")[0]
                if draw.textlength(label, font=font) > space:
                    font = _load_font(11)
                label, tail = _fit_line(draw, label, font, space)
                if inline and tail and two_rows:
                    if len(tail) == 1 and len(label) > 2:
                        label, tail = label[:-1], label[-1] + tail
                    draw.text((text_x, cy + 6), _fit_line(draw, tail, font, space)[0],
                              anchor="lm", font=font, fill=theme.accent_bright if accent else theme.text)
                    cy -= 6
                label_y = min(row_bottom - label_h // 2, y + diameter + label_h // 2 + 4)
                draw.text((text_x, cy if inline else label_y), label,
                          anchor="lm" if inline else "mm", font=font,
                          fill=theme.accent_bright if accent else theme.text)

    def _draw_combat_panel(self, draw, vm, pad):
        """Use the parts of the rotation at and after the current step."""
        t = self.theme
        left, right = pad + 17, self.width - pad - 23
        width = right - left
        top, bottom = pad + 41, self.height - pad - 12
        height = bottom - top
        key_h = min(53, max(24, height // 4))
        key_top = bottom - key_h
        action_end = key_top if vm.steps else bottom
        progress = vm.headline
        summary = " ".join(vm.summary_line.split()) or "等待战斗提示"

        def line(text, y, size, color, *, bold=False):
            font = _load_font(size, bold=bold)
            while size > 12 and draw.textlength(text, font=font) > width:
                size -= 1
                font = _load_font(size, bold=bold)
            if draw.textlength(text, font=font) > width:
                text = _fit_line(draw, text, font, width - draw.textlength("…", font=font))[0] + "…"
            draw.text((left, y), text, anchor="lm", font=font, fill=color)

        if vm.manual_guide:
            rows = list(vm.manual_guide)
            if progress and vm.action_mode:
                rows.append(progress)
            if not vm.action_mode:
                bottom -= 31
            dy = (bottom-top)/len(rows)
            for i, text in enumerate(rows):
                body = i < len(vm.manual_guide)
                line(text, round(top+(i+.5)*dy), min(20 if body else 15,max(12,int(dy*.68))),
                     t.accent_bright if i==0 else t.text if body else t.accent,bold=i==0)
            return

        if progress:
            split = top + (action_end - top) * 55 // 100
            size = min(21, max(12, height // 8))
            if draw.textlength(progress, font=_load_font(size)) > width:
                progress = progress.replace("挑战剩", "剩").replace(" · ", "  ")
            line(progress, (split + action_end) // 2, size, t.accent)
            ratio = re.search(r"击败\s*(\d+)\s*/\s*(\d+)", progress)
            if ratio and int(ratio[2]):
                completed = min(1, int(ratio[1]) / int(ratio[2]))
                if completed:
                    draw.line((left, top - 3, left + round(width * completed), top - 3),
                              fill=t.accent_bright, width=2)
            action_end = split

        action_size = min(28, max(14, height // 6))
        if draw.textlength(summary, font=_load_font(action_size, bold=True)) > width:
            summary = summary.removeprefix("在线 · ").replace("当前：", "").replace(" · ", "  ")
        line(summary, (top + action_end) // 2, action_size, t.text, bold=True)
        if not vm.steps:
            return
        active = vm.active_step_idx if 0 <= vm.active_step_idx < len(vm.steps) else 0
        steps = vm.steps[active:active + min(5, max(2, width // 74))]
        gap = min(26, max(14, width // 24))
        key_w = min(155, (width - gap * (len(steps) - 1)) // len(steps))
        for i, step in enumerate(steps):
            x = left + i * (key_w + gap)
            slot = step.name.split(" ", 1)[0]
            key = f"切 {slot}" if step.action == "切人" else f"{slot}  {step.action}".strip()
            size = min(23, key_h // 2 + 1)
            font = _load_font(size, bold=True)
            while size > 10 and draw.textlength(key, font=font) > key_w - 6:
                size -= 1
                font = _load_font(size, bold=True)
            key, _ = _fit_line(draw, key, font, key_w - 6)
            draw.rounded_rectangle((x, key_top, x + key_w, bottom), radius=7,
                                   fill=t.accent_bright if not i else t.bg_inner,
                                   outline=t.accent_bright if not i else t.accent_dim)
            cy = (key_top + bottom) // 2
            draw.text((x + key_w // 2, cy), key, anchor="mm", font=font,
                      fill=t.btn_text if not i else t.text)
            if i + 1 < len(steps):
                draw.text((x + key_w + gap // 2, cy), "›", anchor="mm", font=font, fill=t.accent)

    def render_view_model(self, vm: HudViewModel) -> Image.Image:
        """Render a generic HudViewModel using the active ThemeProfile."""
        W, H = self.width, self.height
        t = self.theme
        ss = self.ss
        pad = int(t.padding)
        cw, ch = W * ss, H * ss
        p = pad * ss
        r = int(t.corner_radius) * ss

        # Soft outer drop shadow
        shadow_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow_layer)
        sd.rounded_rectangle(
            (p, p + 3 * ss, cw - p, ch - p + 3 * ss),
            radius=r,
            fill=(0, 0, 0, 145),
        )
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=6 * ss))

        # Card body
        card = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        d = ImageDraw.Draw(card)
        x1, y1, x2, y2 = p, p, cw - p, ch - p
        d.rounded_rectangle((x1, y1, x2, y2), radius=r, fill=t.bg)

        # Primary & optional inset double border
        d.rounded_rectangle((x1, y1, x2, y2), radius=r, outline=t.accent, width=max(2, int(1.6 * ss)))
        if t.double_border:
            inset = 5 * ss
            d.rounded_rectangle(
                (x1 + inset, y1 + inset, x2 - inset, y2 - inset),
                radius=max(6 * ss, r - inset),
                outline=t.accent_dim,
                width=max(1, ss),
            )

        # Optional four corner diamond ornaments
        if t.show_corner_ornaments:
            dr = 3.2 * ss
            off = 12 * ss
            for cx, cy in ((x1 + off, y1 + off), (x2 - off, y1 + off), (x1 + off, y2 - off), (x2 - off, y2 - off)):
                _draw_diamond(d, cx, cy, dr, t.accent)

        # Top header bar divider
        hdr_y = y1 + 38 * ss
        d.line((x1 + 18 * ss, hdr_y, x2 - 18 * ss, hdr_y), fill=t.header_divider, width=max(1, ss))

        shadow_layer.alpha_composite(card)
        base = shadow_layer.resize((W, H), Image.Resampling.LANCZOS)
        del card, shadow_layer
        td = ImageDraw.Draw(base)

        fs = float(t.font_scale)
        f_ribbon = _load_font(max(9, int(round(13 * fs))), bold=True)
        f_status = (_load_font(13 if W < 425 else 15, bold=True) if vm.action_mode else
                    _load_font(max(8, int(round(12 * fs))), bold=False))
        f_slot_lbl = _load_font(max(8, int(round(11 * fs))), bold=True)
        f_slot_txt = _load_font(max(8, int(round(11 * fs))), bold=False)
        f_tip = _load_font(max(9, int(round(13 * fs))), bold=False)
        f_btn = _load_font(max(8, int(round(12 * fs))), bold=True)
        f_close = _load_font(max(10, int(round(15 * fs))), bold=True)

        # Ribbon badge
        ribbon = vm.ribbon_title or "HUD"
        rb_w = max(78, int(td.textlength(ribbon, font=f_ribbon)) + 24)
        rb_rect = (pad + 14, pad + 9, pad + 14 + rb_w, pad + 31)
        td.rounded_rectangle(rb_rect, radius=6, fill=t.ribbon_bg, outline=t.accent, width=1)
        td.text((rb_rect[0] + 12, rb_rect[1] + 3), ribbon, font=f_ribbon, fill=t.accent)

        # Live status dot + status text
        dot_x = rb_rect[2] + 12
        dot_y = pad + 20
        is_busy = bool(vm.inferring or vm.status_tone == "busy")
        dot_col = t.info_dot if is_busy else (t.ok_dot if vm.status_tone == "ok" else t.accent)
        td.ellipse((dot_x - 4, dot_y - 4, dot_x + 4, dot_y + 4), fill=dot_col)
        st_txt = vm.status_text or "LIVE"
        preview = next((line for line in (vm.summary_line, *vm.detail_lines)
                        if line and line.startswith("起手 ")), "")
        if preview and vm.opponent and not vm.action_mode and W >= 455 and "秒" not in st_txt:
            st_txt = vm.opponent
        if "UID" in st_txt:
            st_txt = "本地识别" if vm.status_tone == "ok" else "识别中"
        online = st_txt.startswith(("在线规划", "本地读图 · 在线规划", "手动发图", "已读图"))
        if W < 425 and vm.pill_tip and not online and "秒" not in st_txt:
            st_txt = ""
        self.chat_rect = None
        if vm.action_mode:
            self.chat_rect = (W-pad-112, pad+7, W-pad-56, pad+32)
        status_width = W - dot_x - pad - (132 if self.chat_rect else 64)
        if vm.action_mode and td.textlength(st_txt, font=f_status) > status_width:
            f_status = _load_font(12, bold=True)
        st_txt, rest = _fit_line(td, st_txt, f_status, status_width)
        if rest:
            st_txt = _fit_line(td, st_txt, f_status, status_width - td.textlength("…", font=f_status))[0] + "…"
        status_color = t.info_dot if is_busy else t.text_muted
        if vm.action_mode:
            status_color = t.ok_dot if vm.status_tone == "ok" else t.accent_bright
        td.text((dot_x + 10, dot_y), st_txt, anchor="lm", font=f_status, fill=status_color)

        # Close × button
        cx1, cy1, cx2, cy2 = W - pad - 28, pad + 7, W - pad - 6, pad + 29
        self.close_rect = (cx1, cy1, cx2, cy2)
        td.text((cx1 + 6, cy1 + 1), "×", font=f_close, fill=t.text_muted)

        for dx in (-3, 3):
            for dy in (-5, 0, 5):
                td.ellipse((cx1-15+dx, dot_y+dy-1, cx1-13+dx, dot_y+dy+1), fill=t.text_muted)
        # Optional compact header capsule pill
        if self.chat_rect:
            x, y, x2, y2 = self.chat_rect
            td.rounded_rectangle(self.chat_rect, radius=7, fill=t.accent_bright)
            td.text(((x+x2)//2, (y+y2)//2), "对话", anchor="mm", font=f_ribbon, fill=t.btn_text)
        elif vm.pill_tip and vm.pill_tip != vm.opponent:
            st_end_x = int(dot_x + 10 + td.textlength(st_txt, font=f_status)) + 10
            self._draw_pill_tip(
                base,
                vm.pill_tip,
                right_edge=cx1 - 20,
                top_y=pad + 8,
                min_left_x=st_end_x,
            )

        for span in (5, 10, 15):
            td.line((W-13-span,H-13,W-13,H-13-span), fill=t.accent_bright, width=2)
        if vm.action_mode:
            self.btn_rect = (-1, -1, -1, -1)
            self._draw_combat_panel(td, vm, pad)
            return base

        compact = H < 187 or W < 455
        portraits = vm.portraits
        if vm.groups and len(vm.groups[0].items) == 4:
            portraits = vm.groups[0].items or portraits
        recommendation = online and not vm.groups and not vm.steps and not portraits
        btn_w, btn_h = (96 if W < 430 else 114), (25 if compact else 30)
        bx2, by2 = W - pad - 25, H - pad - 12
        bx1, by1 = bx2 - btn_w, by2 - btn_h
        self.btn_rect = (bx1, by1, bx2, by2)
        card_reason = ""
        if vm.ribbon_title == "选卡" and portraits and vm.summary_line and not vm.inferring:
            card_reason = next((s for s in vm.detail_lines
                                if "截图参考" not in s and "截图识别失败" not in s), "")
        if vm.manual_guide and vm.ribbon_title=="手动打法":
            self._draw_combat_panel(td,vm,pad)
            recommendation = True
            td.text((pad+17,(by1+by2)//2),"上次关卡参考 · F8 切换自动战斗",
                    anchor="lm",font=f_tip,fill=t.accent)
        elif portraits:
            reserve = ""
            if len(vm.groups) > 1 and vm.groups[1].items:
                reserve = vm.groups[1].label + "  " + "、".join(it.label for it in vm.groups[1].items)
            note = "   ".join(filter(None, (vm.opponent, reserve)))
            if vm.detail_lines and ("截图参考" in vm.detail_lines[0] or "截图识别失败" in vm.detail_lines[0]):
                note = "   ".join(filter(None, (vm.opponent, vm.detail_lines[0])))
            if not note and vm.detail_lines and H >= 220:
                note = vm.detail_lines[0]
            show_note = bool(note and H >= 185)
            if preview:
                show_note = True
                groups = preview[3:].strip().split(" → ")
                if W < 455:
                    groups = [s.replace("普攻", "普").replace("重击", "重").replace("长按E", "长E")
                              .replace("秒", "s").replace("E Q","EQ") for s in groups]
                note = ""
                text_width = W - 2*(pad+17)
                for sz in range(15 if not compact else 12, 9, -1):
                    preview_font = _load_font(sz, bold=True)
                    head = "起手  "
                    for i, block in enumerate(groups):
                        item = (" → " if i else "") + block
                        if td.textlength(head + item, font=preview_font) > text_width:
                            break
                        head += item
                    else:
                        i = len(groups)
                    tail_plan = "接  " + " → ".join(groups[i:]) if i < len(groups) else ""
                    if td.textlength(tail_plan, font=preview_font) <= bx1-pad-30:
                        break
                note = head
                footer = tail_plan or ("进场后按实际技能状态调整" if vm.summary_line == preview else vm.summary_line)
            bottom = by1 - (28 if show_note else 6)
            if card_reason:
                text_width = W - 2 * (pad + 17)
                reason_text = "理由  " + card_reason
                max_rows = 2 if H >= 180 else 1
                for size in range(12 if compact else 14, 9, -1):
                    reason_font = _load_font(size)
                    lines = _recommendation_lines(td, [reason_text], reason_font, text_width)
                    if len(lines) <= max_rows and not lines[-1].endswith("…"):
                        break
                if len(lines) > max_rows:
                    lines = [_fit_line(td, reason_text, reason_font,
                                       text_width - td.textlength("…", font=reason_font))[0] + "…"]
                line_h = size + 3
                bottom = by1 - line_h * len(lines) - 4
                for i, line in enumerate(lines):
                    td.text((pad + 17, bottom + 3 + i * line_h + line_h // 2), line,
                            anchor="lm", font=reason_font, fill=t.text_muted)
                show_note = False
            if vm.simulation_detail and not card_reason and bottom-pad >= (88 if W>=410 else 112):
                bottom -= 19
                info_font = _load_font(12 if W>=455 else 11)
                info, rest = _fit_line(td,vm.simulation_detail,info_font,W-2*pad-40)
                td.text((pad+17,bottom+10),info[:-1]+"…" if rest else info,
                        anchor="lm",font=info_font,fill=t.text_muted)
            self._draw_portraits(base, td, vm, portraits, bottom, pad)
            if show_note:
                start, line_y = pad + 17, by1 - 13
                if vm.opponent and not preview:
                    avatar = self._get_circular_avatar(vm.opponent.split("、")[0], 20, False)
                    if avatar:
                        base.alpha_composite(avatar, (start, line_y - 10))
                        start += 25
                note_font = preview_font if preview else f_tip
                note, tail = _fit_line(td, note, note_font, W - start - 28)
                td.text((start, line_y), note[:-1]+"…" if tail else note,
                        anchor="lm", font=note_font, fill=t.accent_bright if preview else t.text_muted)
        elif recommendation:
            limit = W - 2 * (pad + 17)
            size = 16 if compact else min(24, max(18, W // 26))
            title = vm.headline or vm.summary_line or vm.ribbon_title
            while size > 13 and td.textlength(title, font=_load_font(size, bold=True)) > limit:
                size -= 1
            font = _load_font(size, bold=True)
            head, rest = _fit_line(td, title, font, limit)
            detail_font = _load_font(11 if compact else min(16, max(13, W // 39)))
            rows = _recommendation_lines(td, (rest, *vm.detail_lines), detail_font, limit)
            line_h = 15 if compact else min(25, max(19, H // 10))
            gap = 3 if compact else 8
            content_h = size + (gap + line_h * len(rows) if rows else 0)
            top = pad + 41
            end = H - pad - 12 - (25 if compact else 30)
            y = top + max(0, (end - top - content_h) // 2)
            td.text((W // 2, y + size // 2), head, anchor="mm", font=font,
                    fill=t.accent_bright if vm.status_tone == "warn" else t.text)
            y += size + gap
            for row in rows:
                td.text((W // 2, y + line_h // 2), row, anchor="mm", font=detail_font, fill=t.text_muted)
                y += line_h
        elif vm.groups:
            main_font = _load_font(min(20, max(12, W // 34)), bold=True)
            row_y = pad + (48 if compact else 55)
            for i, group in enumerate(vm.groups[:2]):
                if not group.items:
                    continue
                x = pad + 17
                top = row_y + (22 if compact else 33) * i
                td.text((x, top), group.label, font=f_slot_lbl if compact else f_tip,
                        fill=t.accent if not i else t.secondary)
                start = x + (44 if compact else 61)
                available = W - start - pad - 16
                cell = available // 4
                font = main_font if not i else f_tip
                for idx, member in enumerate(group.items[:4]):
                    text = member.label
                    if td.textlength(text, font=font) > cell - 3:
                        font = f_slot_txt
                    td.text((start + idx * cell, top), text[:5], font=font,
                            fill=t.text if not i else t.text_muted)
            if H >= 218 or (online and len(vm.groups) == 1 and H >= 174):
                lines = list(dict.fromkeys(vm.detail_lines))
                lines.sort(key=lambda s: not s.startswith("预排第"))
                y = row_y + (24 if compact else 33) * len(vm.groups)
                for line in lines:
                    if y + 18 > H - 58:
                        break
                    while len(line) > 3 and td.textlength(line, font=f_tip) > W - 60:
                        line = line[:-2] + "…"
                    td.text((pad + 17, y), line, font=f_tip, fill=t.text_muted)
                    y += 21
        elif not vm.steps:
            title = vm.headline or vm.ribbon_title
            extra = [s for s in vm.detail_lines if s != vm.summary_line]
            y = (H-12)//2 - (10 if extra else 0)
            td.text((pad+18, y), title, anchor="lm", font=_load_font(16 if compact else 19, bold=True), fill=t.text)
            if extra:
                line = extra[0]
                while len(line) > 3 and td.textlength(line, font=f_tip) > W-58:
                    line = line[:-2] + "…"
                td.text((pad+18, y+23), line, anchor="lm", font=f_tip, fill=t.text_muted)

        if vm.manual_guide and portraits and vm.ribbon_title!="手动打法" and not card_reason:
            label = vm.manual_guide[0]
            if preview:
                # Finish the executable sequence before showing any commentary.
                # Conditional guides repeat the preview in their first lines.
                if tail_plan:
                    label = tail_plan
                elif "留Q" in vm.manual_guide[-1]:
                    label = vm.manual_guide[-1]
                elif preview[3:].strip().startswith(label):
                    label = "进场后按实际技能状态调整"
            font = _load_font(13, bold=True)
            for size in (12, 11, 10):
                if td.textlength(label, font=font) <= bx1-pad-26:
                    break
                font = _load_font(size, bold=True)
            label, rest = _fit_line(td,label,font,bx1-pad-26)
            if rest:
                label = label[:-1]+"…"
            td.text((pad+17,(by1+by2)//2),label,anchor="lm",font=font,fill=t.accent)
        elif vm.steps:
            self._draw_step_badge_flow(
                base,
                vm.steps,
                left_x=pad + 16,
                right_limit=bx1 - 10,
                center_y=(by1 + by2) // 2,
                active_step_idx=int(vm.active_step_idx),
            )
        elif not recommendation:
            fallback_tip = vm.empty_summary_text or "—"
            tip = (footer if preview and portraits else vm.summary_line or fallback_tip).replace("\n", " ").strip()
            max_tip_w = max(120, bx1 - (pad + 18) - 12)
            tip_font = preview_font if preview and portraits and tail_plan else f_tip
            if not vm.groups and td.textlength(tip, font=tip_font) > max_tip_w:
                tip = tip.replace(" Lv.", " ").replace("   ", "  ")
                if td.textlength(tip, font=tip_font) > max_tip_w:
                    tip_font = _load_font(11)
            while len(tip) > 4 and td.textlength(tip, font=tip_font) > max_tip_w:
                tip = tip[:-2] + "…"
            td.text((pad + 18, by1 + 6), tip, font=tip_font, fill=t.text)

        # Primary action button
        btn_label = vm.action_button_label or "刷新"
        td.rounded_rectangle(
            (bx1, by1, bx2, by2),
            radius=int(t.button_radius),
            fill=t.btn_top,
            outline=t.btn_outline,
            width=1,
        )
        btn_label = t.action_button_labels.get(btn_label, btn_label)
        if td.textlength(btn_label, font=f_btn) > btn_w - 10:
            f_btn = _load_font(11, bold=True)
        td.text(((bx1+bx2)//2, (by1+by2)//2), btn_label, anchor="mm", font=f_btn, fill=t.btn_text)

        return base


class ThemeBRenderer(LayeredHudRenderer):
    """Backward-compatible Theme B (genshin_gold) renderer delegating to LayeredHudRenderer."""

    def __init__(
        self,
        width: int,
        height: int,
        *,
        theme: ThemeProfile | None = None,
        icon_map: dict[str, Path] | None = None,
    ) -> None:
        super().__init__(
            width,
            height,
            theme=theme if theme is not None else GENSHIN_GOLD_THEME,
            icon_map=icon_map if icon_map is not None else _load_zh_to_icon_map(),
        )

    def render(
        self,
        state: OverlayV2State,
        *,
        status_text: str = "",
        inferring: bool = False,
    ) -> Image.Image:
        vm = build_genshin_hud_view_model(
            state,
            status_text=status_text,
            inferring=inferring,
        )
        return self.render_view_model(vm)


def _hit(rect: tuple[int, int, int, int], x: int, y: int) -> bool:
    return rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]


class LayeredTheaterOverlay:
    """Win32 UpdateLayeredWindow floating overlay driven by ThemeProfile & HudViewModel."""

    def __init__(
        self,
        screen_w: int = 2560,
        screen_h: int = 1440,
        *,
        initial_state: OverlayV2State | None = None,
        initial_uid: str = "",
        demo: bool = False,
        on_tick: Callable[[], OverlayV2State | None] | None = None,
        is_target_active: Callable[[], bool] | None = None,
        theme: ThemeProfile | None = None,
        view_model_builder: Callable[..., HudViewModel] | None = None,
        icon_map: dict[str, Path] | None = None,
        window_class_name: str = "GenshinTheaterLayeredThemeB",
        window_title: str = "GenshinTheaterHUD",
        placement_path: Path | None = PLACEMENT_PATH,
        overlay_settings_path: Path = settings_path(),
    ) -> None:
        _enable_per_monitor_v2_dpi()
        self.screen_w = int(screen_w)
        self.screen_h = int(screen_h)
        self.x, self.y, self.w, self.h = _compute_dock_rect(self.screen_w, self.screen_h)
        self._placement_path = placement_path
        self._drag: Drag | None = None
        self._laying_out = False
        self._custom_bounds = False
        if placement_path is not None:
            stored = load_bounds(placement_path)
            if stored:
                self._custom_bounds = True
                target = None
                if sys.platform == "win32":
                    _configure_win32_prototypes()
                    target = _monitor_at(stored[0], stored[1])
                self.x, self.y, self.w, self.h = clamp_bounds(
                    stored, target or (0, 0, self.screen_w, self.screen_h)
                )
        self._theme: ThemeProfile = theme if theme is not None else GENSHIN_GOLD_THEME
        self._vm_builder: Callable[..., HudViewModel] = (
            view_model_builder if view_model_builder is not None else build_genshin_hud_view_model
        )
        self._icon_map: dict[str, Path] = (
            dict(icon_map) if icon_map is not None else _load_zh_to_icon_map()
        )
        self._window_class_name = window_class_name
        self._window_title = window_title
        self.renderer: LayeredHudRenderer = LayeredHudRenderer(
            self.w,
            self.h,
            theme=self._theme,
            icon_map=self._icon_map,
        )
        self._on_tick = on_tick
        self.on_combat_input = None
        self._is_target_active = is_target_active
        self._demo = bool(demo)
        self._is_visible = True
        self._infer_started_at: float | None = None
        self._last_latency_s: float | None = None
        self._closed = False
        self._hotkey_registered = False
        self._hotkey_fallback_timer = False
        self._f9_last_down = False
        self._auto_close_timer: threading.Timer | None = None
        self._last_sig: tuple | None = None

        if initial_state is not None:
            self.state = initial_state
        elif demo:
            self.state = OverlayV2State(
                in_combat=False,
                summary_line="Theme B 黑金浮窗预览 · 按 F9 触发识别",
                squad_line="槽位1、槽位2、槽位3、槽位4、备选1、备选2",
                stage_label="开幕推荐",
                source_tag="DEMO",
            )
        else:
            uid_clean = (initial_uid or "").strip()
            self.state = OverlayV2State(
                in_combat=False,
                summary_line="等待识别当前原神画面…",
                stage_label="剧诗待命",
                source_tag="LIVE",
                uid_status=f"UID {uid_clean} ✓" if uid_clean else "UID 识别中…",
                uid_locked=bool(uid_clean),
            )

        self._hwnd: int = 0
        from .rotation_window import RotationWindow
        self._rotation_window = RotationWindow(self)
        self._rotation_data = None
        self._rotation_image = None
        self._overlay_settings_path = overlay_settings_path
        self._settings_next_read = 0.0
        self._show_rotation_panel = False
        self._wndproc_ref = WNDPROC(self._wnd_proc)
        self._init_window()
        self._render_and_present(force=True, save_preview=True)

    def set_theme(self, theme: ThemeProfile) -> None:
        """Hot-switch the active ThemeProfile and trigger a repaint."""
        self._theme = theme
        self.renderer.set_theme(theme)
        self._rotation_data = None
        self._render_and_present(force=True)

    def _init_window(self) -> None:
        if sys.platform != "win32":
            return
        _configure_win32_prototypes()
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = self._window_class_name

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            err = ctypes.windll.kernel32.GetLastError()
            if err != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                print(f"[overlay_layered] WARN: RegisterClassExW failed (error={err}).")

        ex_style = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = user32.CreateWindowExW(
            ex_style,
            cls_name,
            self._window_title,
            WS_POPUP,
            self.x,
            self.y,
            self.w,
            self.h,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            err = ctypes.windll.kernel32.GetLastError()
            print(f"[overlay_layered] ERROR: CreateWindowExW failed (error={err}).")
            self._hwnd = 0
            return
        self._hwnd = int(hwnd)
        user32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
        self._is_visible = True
        self._relayout_for_monitor(self._hwnd, force_pos=True)
        self._hotkey_registered = bool(user32.RegisterHotKey(self._hwnd, HOTKEY_F9_ID, 0, VK_F9))
        if not self._hotkey_registered:
            err = kernel32.GetLastError()
            print(
                f"[overlay_layered] WARN: RegisterHotKey(F9) failed (error={err}); "
                "enabling 33ms GetAsyncKeyState fallback."
            )
            self._hotkey_fallback_timer = bool(
                user32.SetTimer(self._hwnd, TIMER_HOTKEY_FALLBACK_ID, HOTKEY_FALLBACK_MS, None)
            )
        user32.SetTimer(self._hwnd, TIMER_POLL_ID, POLL_INTERVAL_MS, None)
        if not self._demo:
            user32.SetTimer(self._hwnd, TIMER_INPUT_ID, 16, None)

    def _relayout_for_monitor(self, hwnd: int, *, force_pos: bool = False) -> None:
        if sys.platform != "win32" or not hwnd or self._closed or self._laying_out or self._drag:
            return
        mon = _get_monitor_rect(hwnd)
        if mon is None:
            if force_pos:
                ctypes.windll.user32.SetWindowPos(
                    hwnd,
                    HWND_TOPMOST,
                    self.x,
                    self.y,
                    self.w,
                    self.h,
                    SWP_NOACTIVATE | SWP_SHOWWINDOW,
                )
            return
        ox, oy, sw, sh = mon
        bounds = self._bounds() if self._custom_bounds else _compute_dock_rect(sw, sh, origin_x=ox, origin_y=oy)
        self.screen_w, self.screen_h = sw, sh
        self._apply_bounds(hwnd, clamp_bounds(bounds, mon), force_pos=force_pos)

    def _bounds(self) -> Bounds:
        return self.x, self.y, self.w, self.h

    def _apply_bounds(self, hwnd: int, bounds: Bounds, *, force_pos: bool = False) -> None:
        nx, ny, nw, nh = bounds
        size_changed = (nw, nh) != (self.w, self.h)
        if bounds == self._bounds() and not force_pos:
            return
        self._laying_out = True
        try:
            self.x, self.y, self.w, self.h = bounds
            if size_changed:
                self.renderer.width, self.renderer.height = nw, nh
            flags = SWP_NOACTIVATE | (SWP_SHOWWINDOW if self._is_visible else 0)
            ctypes.windll.user32.SetWindowPos(hwnd, HWND_TOPMOST, *bounds, flags)
            if size_changed:
                self._render_and_present(force=True)
        finally:
            self._laying_out = False

    def _hit_target(self, lx: int, ly: int) -> str:
        if _hit(self.renderer.close_rect, lx, ly):
            return "close"
        if _hit((self.w - 28, self.h - 28, self.w - 5, self.h - 5), lx, ly):
            return "resize"
        chat = getattr(self.renderer, "chat_rect", None)
        if chat and getattr(self, "on_chat", None) and _hit(chat, lx, ly):
            return "chat"
        if _hit(self.renderer.btn_rect, lx, ly):
            return "recognize"
        if _hit((10, 10, self.w - 10, 47), lx, ly):
            return "move"
        return ""

    def _drag_to(self, point: tuple[int, int]) -> None:
        drag = self._drag
        if drag is None:
            return
        anchor = point if drag.mode == "move" else drag.origin[:2]
        mon = _monitor_at(*anchor)
        if mon:
            self.screen_w, self.screen_h = mon[2:]
            self._apply_bounds(self._hwnd, drag.bounds(point, mon))

    def _finish_drag(self) -> None:
        if not self._drag:
            return
        drag, self._drag = self._drag, None
        user32 = ctypes.windll.user32
        user32.KillTimer(self._hwnd, TIMER_DRAG_ID)
        if user32.GetCapture() == self._hwnd:
            user32.ReleaseCapture()
        if drag.mode == "resize" and not self._closed:
            self._render_and_present(force=True)
        if self._bounds() != drag.origin:
            self._custom_bounds = True
            if self._placement_path is not None:
                try:
                    save_bounds(self._placement_path, self._bounds())
                except OSError:
                    logging.getLogger(__name__).warning("Could not save overlay placement", exc_info=True)

    def _sync_visibility(self) -> None:
        if sys.platform != "win32" or not self._hwnd or self._closed:
            return
        if self._demo or self._is_target_active is None:
            return
        user32 = ctypes.windll.user32
        try:
            fg = int(user32.GetForegroundWindow() or 0)
            if fg == self._hwnd:
                return
            active = bool(self._is_target_active())
        except Exception:
            return
        if active and not self._is_visible:
            user32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
            self._is_visible = True
            self._render_and_present(force=True)
        elif not active and self._is_visible:
            self._finish_drag()
            user32.ShowWindow(self._hwnd, SW_HIDE)
            self._is_visible = False
            self._rotation_window.present(None)

    def _trigger_force_recognize(self) -> None:
        try:
            trigger = getattr(self, "on_recognize", None)
            if trigger:
                result = trigger()
                if not result or result == "rotation":
                    return
            else:
                FORCE_FLAG_PATH.parent.mkdir(parents=True, exist_ok=True)
                FORCE_FLAG_PATH.write_text("1", encoding="utf-8")
            if uses_online_planning(self.state):
                self.state = OverlayState(
                    source_tag="在线规划", stage_label="在线识图",
                    summary_line="正在请求截图识别…",
                )
            else:
                self.state.summary_line = "已触发强制识别当前画面…"
            self._infer_started_at = time.monotonic()
            self._render_and_present(force=True)
        except Exception:
            pass

    def _status_text(self) -> tuple[str, bool]:
        if uses_online_planning(self.state):
            if self.state.stage_label == "在线识图":
                if self._infer_started_at is None:
                    self._infer_started_at = time.monotonic()
                elapsed = time.monotonic() - self._infer_started_at
                if elapsed < 60:
                    return f"在线规划 · {elapsed:.1f}s", True
                self.state = OverlayState(source_tag="在线规划", stage_label="在线错误",
                                          summary_line="识别超时，请重试")
            self._infer_started_at = None
            return "本地读图 · 在线规划", False
        if self.state.in_combat:
            return "实时按键提示", False
        inferring = (
            "推理中" in (self.state.summary_line or "")
            or "loading" in (self.state.source_tag or "").lower()
            or (self._infer_started_at is not None and "等待" in self.state.summary_line)
        )
        if inferring:
            if self._infer_started_at is None:
                self._infer_started_at = time.monotonic()
            elapsed = time.monotonic() - self._infer_started_at
            return f"AI 推理中 {elapsed:.1f}s…", True
        if self._infer_started_at is not None:
            self._last_latency_s = time.monotonic() - self._infer_started_at
            self._infer_started_at = None
        if self._last_latency_s is not None and self._last_latency_s > 0.05:
            return f"{self.state.uid_status or 'LIVE'} · {self._last_latency_s:.1f}s", False
        return self.state.uid_status or "LIVE", False

    def _sync_rotation_window(self) -> None:
        data = getattr(self.state, "rotation_panel", None) if (
            self._is_visible and not self._closed and self.state.in_combat
        ) else None
        # Use the existing UI tick. No extra worker, timer or disk writes at startup.
        if data:
            now = time.monotonic()
            if now >= self._settings_next_read:
                self._show_rotation_panel = read_settings(self._overlay_settings_path)["show_rotation_panel"]
                self._settings_next_read = now + .3
        if not data or not self._show_rotation_panel:
            self._rotation_data = self._rotation_image = None
            self._rotation_window.present(None)
            return
        # Cache the raster independently of the main HUD and its countdown.
        if data != self._rotation_data:
            from .rotation_panel import render_rotation_panel
            self._rotation_image = render_rotation_panel(data, mint=getattr(getattr(self, "_theme", None), "theme_id", "") == "pojun_graphite")
            self._rotation_data = tuple(dict(row) for row in data)
        self._rotation_window.present(self._rotation_image)

    def _render_and_present(self, *, force: bool = False, save_preview: bool = False) -> None:
        if self._hwnd and sys.platform == "win32":
            try:
                self._sync_rotation_window()
            except Exception:
                self._rotation_window.present(None)
                logging.getLogger(__name__).exception("Could not present combat rotation")
        st_txt, inferring = self._status_text()
        vm = self._vm_builder(self.state, status_text=st_txt, inferring=inferring)
        sig = (
            self._theme.theme_id,
            vm.ribbon_title,
            vm.status_text,
            vm.status_tone,
            vm.pill_tip,
            vm.groups,
            vm.portraits,
            vm.opponent,
            vm.detail_lines,
            vm.headline,
            vm.action_mode,
            vm.manual_guide,
            vm.simulation_detail,
            vm.summary_line,
            vm.steps,
            vm.active_step_idx,
            vm.action_button_label,
            vm.inferring,
        )
        if not force and sig == self._last_sig:
            return
        self._last_sig = sig

        # Reflow at native resolution while the handle moves. A 4x pass at
        # maximum size can take hundreds of milliseconds on a busy system.
        supersampling = self.renderer.ss
        try:
            if self._drag is not None and self._drag.mode == "resize":
                self.renderer.ss = 1
            img = self.renderer.render_view_model(vm)
        except Exception:
            logging.getLogger(__name__).exception("[overlay_layered] render() failed")
            return
        finally:
            self.renderer.ss = supersampling
        if save_preview:
            try:
                PREVIEW_PATH.parent.mkdir(parents=True, exist_ok=True)
                img.save(str(PREVIEW_PATH), format="PNG")
            except Exception:
                pass
        if sys.platform != "win32" or not self._hwnd:
            return

        self._present_layered(self._hwnd, img, self.x, self.y)

    @staticmethod
    def _present_layered(hwnd: int, img: Image.Image, x: int, y: int) -> bool:
        """Submit one premultiplied image to a layered window on the UI thread."""
        bgra = _to_premultiplied_bgra(img)
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        hdc_screen = user32.GetDC(0)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = img.width
        bmi.bmiHeader.biHeight = -img.height
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        ppv = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(ppv), None, 0)
        old = None
        try:
            if hbmp and ppv.value:
                old = gdi32.SelectObject(hdc_mem, hbmp)
                ctypes.memmove(ppv, bgra, len(bgra))
                pt_dst = POINT(x, y)
                pt_src = POINT(0, 0)
                sz = SIZE(img.width, img.height)
                blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
                return bool(user32.UpdateLayeredWindow(
                    hwnd,
                    hdc_screen,
                    ctypes.byref(pt_dst),
                    ctypes.byref(sz),
                    hdc_mem,
                    ctypes.byref(pt_src),
                    0,
                    ctypes.byref(blend),
                    ULW_ALPHA,
                ))
            return False
        finally:
            if old:
                gdi32.SelectObject(hdc_mem, old)
            if hbmp:
                gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(0, hdc_screen)

    def render(self, state: OverlayV2State) -> None:
        self.state = state
        self._render_and_present(force=False)

    def close(self) -> None:
        if self._auto_close_timer is not None:
            try:
                self._auto_close_timer.cancel()
            except Exception:
                pass
            self._auto_close_timer = None
        if self._closed:
            return
        self._closed = True
        self._rotation_window.close()
        if sys.platform == "win32" and self._hwnd:
            self._finish_drag()
            hwnd = self._hwnd
            self._hwnd = 0
            user32 = ctypes.windll.user32
            if self._hotkey_registered:
                user32.UnregisterHotKey(hwnd, HOTKEY_F9_ID)
                self._hotkey_registered = False
            if self._hotkey_fallback_timer:
                user32.KillTimer(hwnd, TIMER_HOTKEY_FALLBACK_ID)
                self._hotkey_fallback_timer = False
            user32.KillTimer(hwnd, TIMER_POLL_ID)
            user32.KillTimer(hwnd, TIMER_INPUT_ID)
            user32.DestroyWindow(hwnd)

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        user32 = ctypes.windll.user32
        try:
            if msg in (WM_DISPLAYCHANGE, WM_DPICHANGED):
                if msg == WM_DISPLAYCHANGE:
                    self._finish_drag()
                self._relayout_for_monitor(hwnd)
                return 0
            if msg == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if msg == WM_SETCURSOR:
                pos = wt.POINT()
                if user32.GetCursorPos(ctypes.byref(pos)):
                    target = self._drag.mode if self._drag else self._hit_target(pos.x - self.x, pos.y - self.y)
                    if target:
                        cursor = {"resize": IDC_SIZENWSE, "move": IDC_SIZEALL}.get(target, IDC_HAND)
                        user32.SetCursor(user32.LoadCursorW(None, cursor))
                        return 1
            if msg == WM_NCHITTEST:
                sx = ctypes.c_short(lparam & 0xFFFF).value
                sy = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                lx, ly = sx - self.x, sy - self.y
                if self._drag or self._hit_target(lx, ly):
                    return HTCLIENT
                return HTTRANSPARENT
            if msg == WM_LBUTTONDOWN:
                lx = ctypes.c_short(lparam & 0xFFFF).value
                ly = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                target = self._hit_target(lx, ly)
                if target == "close":
                    self.close()
                    user32.PostQuitMessage(0)
                    return 0
                if target == "chat":
                    self.on_chat()
                    return 0
                if target == "recognize":
                    self._trigger_force_recognize()
                    return 0
                if target in ("move", "resize"):
                    self._drag = Drag(target, self._bounds(), (self.x + lx, self.y + ly))
                    user32.SetCapture(hwnd)
                    # A no-activate window may lose mouse messages when the
                    # pointer leaves it. Track only for the duration of the drag.
                    user32.SetTimer(hwnd, TIMER_DRAG_ID, 16, None)
                return 0
            if msg in (WM_CANCELMODE, WM_CAPTURECHANGED):
                self._finish_drag()
                return 0
            if self._drag and (msg == WM_LBUTTONUP or (msg == WM_TIMER and wparam == TIMER_DRAG_ID)):
                pos = wt.POINT()
                if user32.GetCursorPos(ctypes.byref(pos)):
                    self._drag_to((pos.x, pos.y))
                if msg == WM_LBUTTONUP or not (user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000):
                    self._finish_drag()
                return 0
            if msg == WM_HOTKEY and wparam == HOTKEY_F9_ID:
                self._trigger_force_recognize()
                return 0
            if msg == WM_TIMER:
                if wparam == TIMER_INPUT_ID:
                    # Quick dodge/tap handling is independent of expensive redraws.
                    if self.on_combat_input and self.state.in_combat and not self._closed:
                        self.on_combat_input()
                    return 0
                if wparam == TIMER_HOTKEY_FALLBACK_ID:
                    down = bool(user32.GetAsyncKeyState(VK_F9) & 0x8000)
                    if down and not self._f9_last_down:
                        self._trigger_force_recognize()
                    self._f9_last_down = down
                    return 0
                if wparam == TIMER_POLL_ID:
                    self._sync_visibility()
                    if self._on_tick is not None:
                        try:
                            nxt = self._on_tick()
                            if nxt is not None:
                                self.state = nxt
                        except Exception:
                            logging.getLogger(__name__).exception("Failed to process live HUD update")
                    if self._is_visible:
                        self._render_and_present(force=False)
                    return 0
                return 0
            if msg in (WM_CLOSE, WM_DESTROY):
                self.close()
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))
        except Exception:
            logging.getLogger(__name__).exception("[overlay_layered] _wnd_proc exception (msg=%s)", msg)
            try:
                return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))
            except Exception:
                return 0

    def run(self, auto_close_s: float = 0.0) -> None:
        if sys.platform != "win32":
            return
        user32 = ctypes.windll.user32
        if auto_close_s > 0:
            def _post_close() -> None:
                hwnd = self._hwnd
                if hwnd and not self._closed:
                    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            self._auto_close_timer = threading.Timer(auto_close_s, _post_close)
            self._auto_close_timer.daemon = True
            self._auto_close_timer.start()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self.close()
