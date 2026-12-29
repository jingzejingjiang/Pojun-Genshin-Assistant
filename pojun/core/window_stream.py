"""A single, HWND-scoped Windows Graphics Capture session. Never capture a monitor."""
from __future__ import annotations

import threading
import time

from PIL import Image


class WindowStream:
    def __init__(self, hwnd: int):
        if not hwnd:
            raise ValueError("Window capture requires a verified HWND")
        from windows_capture import WindowsCapture

        self.hwnd = hwnd
        self._ready = threading.Event()
        self.closed = False
        self._latest = None
        self._last = time.monotonic()
        self.captured_at = None
        self._capture = WindowsCapture(
            window_hwnd=hwnd, cursor_capture=False, draw_border=False, minimum_update_interval=50,
        )
        self._capture.frame_handler = self._receive
        self._capture.closed_handler = self._closed
        self._control = self._capture.start_free_threaded()

    def _receive(self, frame, control):
        # The mapped texture is valid only during this callback. Bound the queue
        # to one frame and copy only when the consumer has taken the last one.
        if self.closed or self._ready.is_set():
            return
        self._latest = (time.monotonic(), frame.width, frame.height, frame.frame_buffer.tobytes())
        self._ready.set()

    def _closed(self):
        self.closed = True
        self._ready.set()

    def take(self, width: int, height: int, timeout: float = 0.025):
        if not self._ready.wait(timeout):
            if time.monotonic() - self._last > 2.0:
                raise TimeoutError("Game window stopped delivering frames")
            return None
        if self.closed:
            raise RuntimeError("Window closed")
        stamp, w, h, raw = self._latest
        self._latest = None
        self._ready.clear()
        if time.monotonic() - stamp > 0.5:
            return None
        self._last = stamp
        if w < width or h < height:
            raise ValueError("Game client size changed")
        if not any(max(raw[i::4092], default=0) > 4 for i in range(3)):
            # A transient black frame is common when opening a modal or
            # loading a fight. Keep the healthy capture session alive.
            return None
        img = Image.frombytes("RGB", (w, h), raw, "raw", "BGRX")
        if (w, h) != (width, height):
            # WGC includes the title bar in windowed mode.
            left = (w - width) // 2
            top = max(0, h - height - min(left, h - height))
            img = img.crop((left, top, left + width, top + height))
        self.captured_at = stamp
        return img

    def close(self):
        if self._control is not None:
            control, self._control = self._control, None
            self._closed()
            control.stop()
