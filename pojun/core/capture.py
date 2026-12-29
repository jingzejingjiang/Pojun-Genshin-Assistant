"""Zero-leak pure-Python ctypes Win32 1080p capture backend."""

from __future__ import annotations

import ctypes
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable

from PIL import Image

from .plugin import FrameQuality
from .window_stream import WindowStream

# Thin compatibility defaults for legacy zero-arg callers.
# New callers should inject explicit `CaptureConfig` or a `GameAdapter`/`GamePlugin`.
DEFAULT_WINDOW_TITLES: tuple[str, ...] = ("原神", "Genshin Impact")
DEFAULT_ALLOWED_EXES: tuple[str, ...] = ("YuanShen.exe", "GenshinImpact.exe")


@dataclass(frozen=True)
class CaptureConfig:
    """Explicit capture target configuration injected by a game plugin or caller."""

    window_titles: tuple[str, ...] = ()
    allowed_exes: tuple[str, ...] = ()
    allow_print_window_fallback: bool = True


DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0
PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002
PW_CLIENT_FULL = PW_CLIENTONLY | PW_RENDERFULLCONTENT


@dataclass
class CaptureMetrics:
    backend: str
    width: int
    height: int
    tier: str
    elapsed_ms: float
    used_fallback: bool = False
    captured_at: float | None = None  # monotonic seconds, before image conversion


def enable_per_monitor_v2_dpi() -> bool:
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        return bool(
            user32.SetProcessDpiAwarenessContext(
                ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
            )
        )
    except Exception:
        return False


def _is_frame_mostly_black(bgra_bytes: bytes, sample_step: int = 4096) -> bool:
    if not bgra_bytes:
        return True
    total = 0
    non_zero = 0
    for i in range(0, len(bgra_bytes) - 3, sample_step):
        total += 1
        if bgra_bytes[i] > 4 or bgra_bytes[i + 1] > 4 or bgra_bytes[i + 2] > 4:
            non_zero += 1
    return total == 0 or (non_zero / total) < 0.02


def _is_target_process(hwnd: int, allowed_exes: tuple[str, ...]) -> bool:
    """Read-only check verifying `hwnd` belongs to one of `allowed_exes`."""
    if sys.platform != "win32" or not hwnd:
        return False
    if not allowed_exes:
        return True
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        pid = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return False
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not hproc:
            # If we lack query rights, trust exact window title match only
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = ctypes.c_uint32(512)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                exe_name = buf.value.rsplit("\\", 1)[-1].lower()
                return exe_name in {e.lower() for e in allowed_exes}
            return True
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        return False


class Win32BitBltCapture:
    """HWND-locked Win32 capturer using PrintWindow(PW_RENDERFULLCONTENT).

    Strictly never reads the shared desktop DC (`GetDC(0)`) for pixels so
    foreground apps (browsers, Gemini, etc.) can never leak into OCR.
    """

    def __init__(
        self,
        window_titles: tuple[str, ...] | None = None,
        allow_print_window_fallback: bool | None = None,
        allowed_exes: tuple[str, ...] | None = None,
        *,
        config: CaptureConfig | None = None,
        plugin: Any | None = None,
    ) -> None:
        plugin_titles = tuple(getattr(plugin, "window_titles", ()) or ()) if plugin is not None else ()
        plugin_exes = tuple(getattr(plugin, "allowed_exes", ()) or ()) if plugin is not None else ()

        if window_titles is not None:
            resolved_titles = tuple(window_titles)
        elif config is not None and config.window_titles:
            resolved_titles = tuple(config.window_titles)
        elif plugin_titles:
            resolved_titles = plugin_titles
        else:
            resolved_titles = DEFAULT_WINDOW_TITLES

        if allowed_exes is not None:
            resolved_exes = tuple(allowed_exes)
        elif config is not None and config.allowed_exes:
            resolved_exes = tuple(config.allowed_exes)
        elif plugin_exes:
            resolved_exes = plugin_exes
        else:
            resolved_exes = DEFAULT_ALLOWED_EXES

        if allow_print_window_fallback is not None:
            resolved_fallback = bool(allow_print_window_fallback)
        elif config is not None:
            resolved_fallback = bool(config.allow_print_window_fallback)
        else:
            resolved_fallback = True

        self.window_titles = resolved_titles
        self.allow_print_window_fallback = resolved_fallback
        self.allowed_exes = resolved_exes
        self.config = CaptureConfig(
            window_titles=self.window_titles,
            allowed_exes=self.allowed_exes,
            allow_print_window_fallback=self.allow_print_window_fallback,
        )
        self._hwnd: int = 0
        self._width: int = 0
        self._height: int = 0
        self._hdc_src: int = 0
        self._hdc_mem: int = 0
        self._hbitmap: int = 0
        self._hbitmap_old: int = 0
        self._ppv_bits = ctypes.c_void_p()
        self._buf_size: int = 0
        self._raw_buf: bytearray | None = None
        self._dpi_ready = enable_per_monitor_v2_dpi()
        self.last_status: str = "init"
        self._verified_hwnd: int = 0
        self._verified_at: float = 0.0
        self._verify_interval_s: float = 2.0
        self._fail_streak: int = 0
        self._backoff_until: float = 0.0
        self.backoff_active: bool = False
        self._stream: WindowStream | None = None
        self._wgc_retry_at = 0.0
        self.capture_error = ""

    def _is_verified_hwnd(self, hwnd: int, now: float) -> bool:
        if not hwnd:
            self._verified_hwnd = 0
            self._verified_at = 0.0
            return False
        if hwnd == self._verified_hwnd and (now - self._verified_at) < self._verify_interval_s:
            return True
        ok = _is_target_process(hwnd, self.allowed_exes)
        if ok:
            self._verified_hwnd = hwnd
            self._verified_at = now
        elif hwnd == self._verified_hwnd:
            self._verified_hwnd = 0
            self._verified_at = 0.0
        return ok

    def _record_capture_failure(self, status: str, now: float) -> None:
        self.last_status = status
        self._fail_streak += 1
        delay_s = min(1.0, 0.15 * (2 ** min(self._fail_streak - 1, 3)))
        self._backoff_until = now + delay_s
        self.backoff_active = True

    def find_window(self) -> int:
        if sys.platform != "win32":
            return 0
        user32 = ctypes.windll.user32
        now = time.monotonic()
        for title in self.window_titles:
            hwnd = user32.FindWindowW(None, title)
            if hwnd and self._is_verified_hwnd(int(hwnd), now):
                self._hwnd = int(hwnd)
                return self._hwnd
        return 0

    def _release_gdi(self) -> None:
        if sys.platform != "win32":
            return
        gdi32 = ctypes.windll.gdi32
        user32 = ctypes.windll.user32
        if self._hdc_mem and self._hbitmap_old:
            gdi32.SelectObject(self._hdc_mem, self._hbitmap_old)
            self._hbitmap_old = 0
        if self._hbitmap:
            gdi32.DeleteObject(self._hbitmap)
            self._hbitmap = 0
        if self._hdc_mem:
            gdi32.DeleteDC(self._hdc_mem)
            self._hdc_mem = 0
        if self._hdc_src:
            user32.ReleaseDC(0, self._hdc_src)
            self._hdc_src = 0
        self._width = 0
        self._height = 0
        self._buf_size = 0
        self._raw_buf = None

    def _ensure_buffer(self, width: int, height: int) -> None:
        if self._width == width and self._height == height and self._hbitmap:
            return
        self._release_gdi()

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
            _fields_ = [
                ("bmiHeader", BITMAPINFOHEADER),
                ("bmiColors", ctypes.c_uint32 * 3),
            ]

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        self._hdc_src = user32.GetDC(0)
        self._hdc_mem = gdi32.CreateCompatibleDC(self._hdc_src)

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        self._ppv_bits = ctypes.c_void_p()
        self._hbitmap = gdi32.CreateDIBSection(
            self._hdc_mem,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
            ctypes.byref(self._ppv_bits),
            None,
            0,
        )
        if not self._hbitmap or not self._ppv_bits.value:
            self._release_gdi()
            raise RuntimeError("CreateDIBSection failed for target window")

        self._hbitmap_old = gdi32.SelectObject(self._hdc_mem, self._hbitmap)
        self._width = width
        self._height = height
        self._buf_size = width * height * 4
        self._raw_buf = bytearray(self._buf_size)

    def grab(self) -> tuple[Image.Image | None, CaptureMetrics | None]:
        if sys.platform != "win32":
            self.last_status = "unsupported"
            return None, None
        t0 = time.perf_counter()
        now = time.monotonic()
        if now < self._backoff_until:
            self.backoff_active = True
            return None, None
        self.backoff_active = False

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32

        hwnd = self._hwnd
        if not hwnd or not user32.IsWindow(hwnd) or not self._is_verified_hwnd(hwnd, now):
            self._verified_hwnd = 0
            self._verified_at = 0.0
            hwnd = self.find_window()
        if self._stream is not None and hwnd != self._stream.hwnd:
            self._close_stream()
        if not hwnd:
            self.last_status = "not_found"
            return None, None

        if user32.IsIconic(hwnd):
            self.last_status = "minimized"
            return None, None

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        rect = RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            self._hwnd = 0
            self.last_status = "not_found"
            return None, None

        width = rect.right - rect.left
        height = rect.bottom - rect.top
        if width <= 0 or height <= 0:
            self.last_status = "minimized"
            return None, None

        if now >= self._wgc_retry_at:
            try:
                new = self._stream is None
                if new:
                    self._stream = WindowStream(hwnd)
                frame = self._stream.take(width, height, 0.4 if new else 0.025)
                if frame is None:
                    self.last_status = "waiting_frame"
                    return None, None
                self._fail_streak = 0
                self.capture_error = ""
                self.last_status = "ok"
                return frame, CaptureMetrics(
                    backend="wgc_hwnd", width=width, height=height,
                    tier=FrameQuality.evaluate(width, height).tier,
                    elapsed_ms=(time.perf_counter() - t0) * 1000, used_fallback=False,
                    captured_at=getattr(self._stream, "captured_at", None),
                )
            except TimeoutError as exc:
                # A static loading screen may deliver no WGC frames for seconds.
                # Keep the HWND stream open instead of racing native teardown.
                if self._stream is not None:
                    self.last_status = "waiting_frame"
                    self.capture_error = "WGC: " + str(exc)
                    return None, None
                self.capture_error = "WGC start: " + str(exc)
                self._wgc_retry_at = now + 3
            except Exception as exc:
                self.capture_error = f"WGC: {type(exc).__name__}: {exc}"
                self._close_stream()
                self._wgc_retry_at = now + (60 if isinstance(exc, ImportError) else 3)
        if not self.allow_print_window_fallback:
            self._record_capture_failure("capture_failed", now)
            return None, None
        self._ensure_buffer(width, height)

        # Strictly capture the target HWND via PrintWindow(PW_CLIENTONLY | PW_RENDERFULLCONTENT).
        # Never call BitBlt on the shared desktop DC (GetDC(0)), so occluded windows
        # never leak browser/Gemini pixels into OCR.
        print_window = ctypes.WinDLL("user32", use_last_error=True).PrintWindow
        print_window.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
        ctypes.set_last_error(0)
        captured_at = time.monotonic()
        pw_ok = bool(print_window(hwnd, self._hdc_mem, PW_CLIENT_FULL))
        if not pw_ok:
            pw_ok = bool(print_window(hwnd, self._hdc_mem, PW_RENDERFULLCONTENT))
        if not pw_ok:
            err = ctypes.get_last_error()
            self._record_capture_failure("access_denied" if err == 5 else "capture_failed", now)
            return None, None

        gdi32.GdiFlush()
        if self._raw_buf is None or len(self._raw_buf) != self._buf_size:
            self._raw_buf = bytearray(self._buf_size)
        buf_c = (ctypes.c_char * self._buf_size).from_buffer(self._raw_buf)
        ctypes.memmove(buf_c, self._ppv_bits, self._buf_size)
        if _is_frame_mostly_black(self._raw_buf):
            self._record_capture_failure("black_frame", now)
            return None, None

        img = Image.frombuffer("RGB", (width, height), memoryview(self._raw_buf), "raw", "BGRX", 0, 1).copy()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        quality = FrameQuality.evaluate(width, height)
        self._fail_streak = 0
        self._backoff_until = 0.0
        self.backoff_active = False
        self.last_status = "ok"
        return img, CaptureMetrics(
            backend="print_window_hwnd",
            width=width,
            height=height,
            tier=quality.tier,
            elapsed_ms=elapsed_ms,
            used_fallback=True,
            captured_at=captured_at,
        )

    def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass

    def close(self) -> None:
        self._close_stream()
        self._release_gdi()

    def __enter__(self) -> "Win32BitBltCapture":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class MockCaptureSource:
    def __init__(self, frame_factory: Callable[[], Image.Image]) -> None:
        self._factory = frame_factory

    def grab(self) -> tuple[Image.Image, CaptureMetrics]:
        t0 = time.perf_counter()
        img = self._factory()
        w, h = img.size
        quality = FrameQuality.evaluate(w, h)
        return img, CaptureMetrics(
            backend="mock",
            width=w,
            height=h,
            tier=quality.tier,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def close(self) -> None:
        return None
