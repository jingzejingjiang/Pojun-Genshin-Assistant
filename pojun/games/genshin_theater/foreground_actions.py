"""Foreground-only combat input. No focus changes, cursor moves, or elevation."""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from collections.abc import Callable
from pathlib import PureWindowsPath

from ...pipeline.auto_navigator import PROCESS_QUERY_LIMITED_INFORMATION, WindowsSendInputBackend


_KEYS = {key: ord(key) for key in "1234EQ"}
_KEYS["LMB"] = 0x01
_KEYS["SPACE"] = 0x20
_MODIFIERS = (0x11, 0x12, 0x5B, 0x5C)  # Shift is sprint in combat.
_OBSERVED = {"SHIFT": 0x10, "RMB": 0x02, "Q": ord("Q"), "E": ord("E"), **_KEYS}
_TITLES = ("原神", "Genshin Impact")
_EXES = ("yuanshen.exe", "genshinimpact.exe")


class _GameInput(WindowsSendInputBackend):
    """Use the existing SendInput structures, but require positive process verification."""

    def __init__(self):
        super().__init__()
        w, u, k, a = self._wintypes, self._user32, self._kernel32, self._advapi32
        # ctypes defaults to 32-bit int. Never truncate process handles on Win64.
        k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        k.OpenProcess.restype = w.HANDLE
        k.GetCurrentProcess.restype = w.HANDLE
        k.CloseHandle.argtypes = [w.HANDLE]
        k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, w.LPDWORD]
        a.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
        a.GetTokenInformation.argtypes = [w.HANDLE, w.DWORD, w.LPVOID, w.DWORD, w.LPDWORD]
        u.GetForegroundWindow.restype = w.HWND
        u.GetWindowThreadProcessId.argtypes = [w.HWND, w.LPDWORD]
        u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
        u.WindowFromPoint.argtypes = [w.POINT]
        u.WindowFromPoint.restype = w.HWND
        u.ScreenToClient.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
        u.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
        for fn in (u.IsWindow, u.IsIconic, u.IsWindowVisible):
            fn.argtypes = [w.HWND]

    def _pid(self, hwnd: int) -> int:
        pid = self._wintypes.DWORD()
        if not self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or not pid.value:
            raise RuntimeError("无法确认原神窗口所属进程")
        return pid.value

    def verify_game(self, hwnd: int) -> None:
        if not (self.is_window(hwnd) and self._user32.IsWindowVisible(hwnd)
                and not self.is_minimized(hwnd) and self.get_foreground_window() == hwnd):
            raise RuntimeError("请将原神窗口切到前台")
        title = ctypes.create_unicode_buffer(128)
        self._user32.GetWindowTextW(hwnd, title, len(title))
        if title.value not in _TITLES:
            raise RuntimeError("前台窗口标题与原神不符")
        pid = self._pid(hwnd)
        k = self._kernel32
        process = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not process:
            raise RuntimeError("无法查询游戏进程，请检查窗口和进程权限")
        try:
            path = ctypes.create_unicode_buffer(1024)
            size = self._wintypes.DWORD(len(path))
            if not k.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)):
                raise RuntimeError("无法验证游戏进程路径，请检查进程权限")
            if PureWindowsPath(path.value).name.lower() not in _EXES:
                raise RuntimeError("前台窗口不属于原神进程")
            target = self._query_token_elevated(process)
            current = self._query_token_elevated(k.GetCurrentProcess())
            if target is None or current is None:
                raise RuntimeError("无法核实游戏和助手的权限，已阻止按键")
            if target and not current:
                raise RuntimeError("原神权限高于助手，Windows 会拦截按键，请检查游戏启动权限")
        finally:
            k.CloseHandle(process)
        if self._pid(hwnd) != pid:
            raise RuntimeError("原神窗口所属进程已变更")

    def cursor_inside(self, hwnd: int) -> bool:
        u, w = self._user32, self._wintypes
        point, rect = w.POINT(), w.RECT()
        # A topmost overlay or another app may cover the game even inside its rectangle.
        return bool(u.GetCursorPos(ctypes.byref(point)) and u.WindowFromPoint(point) == hwnd
                    and u.ScreenToClient(hwnd, ctypes.byref(point))
                    and u.GetClientRect(hwnd, ctypes.byref(rect))
                    and rect.left <= point.x < rect.right and rect.top <= point.y < rect.bottom)


class ForegroundActions:
    """The caller supplies the HWND from the game capture, never from foreground lookup."""

    def __init__(self, hwnd_fn: Callable[[], int]):
        self._hwnd = hwnd_fn
        self._api = _GameInput() if sys.platform == "win32" else None
        self._held: dict[str, None] = {}
        self._released_until: dict[str, float] = {}
        self._lock = threading.RLock()
        self.last_error = ""

    def ready(self) -> bool:
        return self._check()

    def manual_action(self) -> str:
        """Observe only game actions. Ignore movement and keys owned by us."""
        with self._lock:
            hwnd = self._hwnd()
            if not self._api or not hwnd or self._api.get_foreground_window() != hwnd:
                return ""
            return self._read_action()

    def _read_action(self):
        now = time.monotonic()
        for key, vk in _OBSERVED.items():
            if key in self._held:
                continue
            if not self._api.is_key_down(vk):
                self._released_until.pop(key, None)
            elif now >= self._released_until.get(key, 0):
                return key
        return ""

    def _check(self, key: str | None = None) -> bool:
        with self._lock:
            try:
                if self._api is None:
                    raise RuntimeError("仅支持 Windows 原神客户端")
                hwnd = self._hwnd()
                if not hwnd:
                    raise RuntimeError("未找到原神窗口")
                self._api.verify_game(hwnd)
                if any(self._api.is_key_down(vk) for vk in _MODIFIERS):
                    raise RuntimeError("请先松开 Ctrl、Alt 和 Win 键")
                if key and (key in self._held or self._api.is_key_down(_KEYS[key])):
                    raise RuntimeError(f"{key} 已按下，请先松开")
                if key and self._read_action():
                    raise RuntimeError("玩家正在操作")
                if not self._api.cursor_inside(hwnd):
                    raise RuntimeError("请将鼠标移回原神游戏画面，避开浮窗")
                if self._hwnd() != hwnd or self._api.get_foreground_window() != hwnd:
                    raise RuntimeError("原神窗口已切换或失焦")
            except Exception as exc:
                self.last_error = str(exc) or "无法确认原神前台窗口"
                return False
            self.last_error = ""
            return True

    def _send(self, key: str, down: bool) -> None:
        ok = (self._api.send_mouse_button(down) if key == "LMB"
              else self._api.send_key(_KEYS[key], down))
        if not ok:
            action = "按下" if down else "松开"
            self.last_error = f"Windows 未能{action} {key}，请检查游戏与助手的权限"
            raise RuntimeError(self.last_error)

    def down(self, key: str) -> None:
        if key not in _KEYS:
            raise ValueError("仅支持 1、2、3、4、E、Q、SPACE 和 LMB")
        with self._lock:
            if not self._check(key):
                raise RuntimeError(self.last_error)
            self._send(key, True)
            self._held[key] = None

    def up(self, key: str) -> None:
        if key not in _KEYS:
            raise ValueError("仅支持 1、2、3、4、E、Q、SPACE 和 LMB")
        with self._lock:
            # Never release user-held keys. Release our keys even after Alt+Tab.
            if key in self._held:
                self._send(key, False)
                del self._held[key]
                # Ignore a delayed GetAsyncKeyState update after our own key-up.
                self._released_until[key] = time.monotonic() + .055

    def release_all(self) -> None:
        with self._lock:
            failures = []
            for key in reversed(tuple(self._held)):
                try:
                    self.up(key)
                except Exception as exc:
                    failures.append(str(exc))
            if failures:
                self.last_error = "；".join(failures)
                raise RuntimeError(self.last_error)
