"""One-shot inventory handoff from the live frame loop. No desktop polling."""
from __future__ import annotations

import ctypes
import math
import threading
import time

from . import hub_inventory as inv
from .games.genshin_theater.account_sync import get_account_sync
from .games.genshin_theater.live_session import LiveStep, _world_shortcuts

_job = None


def _protect_children():
    """The hub may terminate its overlay abruptly. Do not orphan scanner input."""
    global _job
    if _job is not None:
        return
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise OSError("job creation failed")
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, BasicLimitInformation.LimitFlags.
    data = ctypes.create_string_buffer(144 if ctypes.sizeof(w.HANDLE) == 8 else 112)
    w.DWORD.from_buffer(data, 16).value = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (not kernel.SetInformationJobObject(job, 9, data, ctypes.sizeof(data))
            or not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())):
        kernel.CloseHandle(job)
        raise OSError("scanner lifetime could not be bounded")
    _job = job  # Non-inherited handle kept until this overlay process exits.


class OverlayInventory:
    """Reserve capture and combat inputs from countdown until the worker exits."""

    def __init__(self, session, flow, hwnd, admin, clock=time.monotonic):
        self.s, self.flow, self.hwnd = session, flow, hwnd
        self.admin, self.clock = admin, clock
        self.lock = threading.RLock()
        self.closed = self.visible = False
        self.worker = self.login = self.candidate = None
        self.attempted = set()
        self.retried = set()
        self.pending_retry = None
        self.next_check = self.last = self.finish_until = 0.
        self.notice = ""
        self.started = False

    def _blocked(self):
        uid, hwnd, pid = self.login
        auto = self.s.auto
        if (self.closed or not self.visible or self.flow.target or auto.requested or auto.enabled
                or self.hwnd() != hwnd or not inv._in_foreground(hwnd)
                or self.s._uid != uid or self.s.store.get_active_uid() != uid
                or self.s.store.get_state(inv._SETTING) != self.mode):
            return "前台、账号或扫描设置已变化"
        return ""

    def handle_input(self, toggle, select, visible, cancel, emergency, right_button=False):
        with self.lock:
            self.visible = bool(visible)
            if self.pending_retry and (toggle or select or emergency or right_button or not visible):
                self._drop_retry()
            if self.login:
                # The scanner itself uses Esc for menu navigation.
                if toggle or select or (cancel and not self.started) or right_button or emergency or not visible:
                    self.cancel()
                return True
            self.flow.handle_input(toggle, select, visible, cancel)
            return False

    def cancel(self):
        with self.lock:
            self.candidate = None
            self._drop_retry()
            if self.login and not self.cancelled:
                self.cancelled = True
                self.worker.cancel()
                self.s.diagnostics.emit("inventory_cancel")

    def _drop_retry(self):
        if self.pending_retry:
            self.pending_retry = None
            self.finish_until = 0
            self.candidate = None
            self.s.diagnostics.emit("inventory_retry_cancel")

    def close(self):
        self.closed = True
        self.cancel()
        if self.worker:
            self.worker.close()

    def _message(self, text, label="背包扫描"):
        hint = "右键或 F12 停止" if self.started else "Esc 取消 · 暂停战斗输入"
        return LiveStep(False, "planning", text, source="account", stage_label=label,
                        automation_status=hint if self.login else "")

    def _finish(self, message, now):
        with self.lock:
            self.login = None
            self.finish_until, self.notice = now + 12, message
        self.s.diagnostics.emit("inventory_result", message=message)
        return self._message(message)

    def result_notice(self, step, now):
        """Keep the scan result visible on a menu without blocking scene detection."""
        if (not step or step.in_combat or not self.notice or
                step.stage_label not in ("", "unknown", "日常", "剧诗待命") or
                (now >= self.finish_until and not self.pending_retry)):
            return step
        if step.stage_label == "日常":
            from dataclasses import replace
            return replace(step, summary=self.notice)
        result = self._message(self.notice, "库存核对")
        if self.pending_retry:
            result.automation_status = "退出菜单后重试 · F12 取消"
        return result

    def _safe_login(self, frame):
        s = self.s
        hwnd = self.hwnd()
        if (not self.visible or self.closed or not hwnd or not inv._in_foreground(hwnd)
                or not s._world_active or s._world_engaged or s._uid_in_flight
                or s.auto.enabled or s.auto.requested or self.flow.target
                or not _world_shortcuts(frame)):
            return None
        try:
            inv._check_scene(frame)
        except ValueError:
            return None
        uid = inv.read_uid(frame)
        if not uid or uid != s._uid or uid != s.store.get_active_uid():
            return None
        pid = inv.windows._trusted_pid(hwnd)
        return (uid, hwnd, pid) if pid else None

    def observe(self, frame, stamp):
        now = self.clock()
        try:
            return self._observe(frame, stamp, now)
        except Exception as exc:
            self.cancel()
            self.s.diagnostics.emit("inventory_error", reason=type(exc).__name__)
            self.next_check = now + 5
            if self.worker and self.worker.running:
                return self._message("正在中止扫描")
            return self._finish("扫描未完成，请核对背包和账号", now)

    def _observe(self, frame, stamp, now):
        if self.login:
            if self._blocked():
                self.cancel()
            if self.started:
                state = self.worker.status()
                if state["running"]:
                    elapsed = int(now - self.scan_start)
                    return self._message("正在取消" if self.cancelled else f"{state['message']} · {elapsed}秒")
                if state["status"] == "complete":
                    self.s._init_missing_vigor_entries(self.login[0])
                    self.s._grid_sig = None
                    self.s._last_screen_ocr_ms = -1e9
                    return self._finish(state["message"], now)
                if not self.cancelled and state["status"] == "error" and self.worker.retryable:
                    key = self.login[:2]
                    if key not in self.retried:
                        self.retried.add(key)
                        self.pending_retry = self.login
                        self.candidate = None
                        self.next_check = now + 5
                        self.s.diagnostics.emit("inventory_retry_pending", reason=state["message"])
                        return self._finish(state["message"] + " · 回到安全大世界后重试一次", now)
                return self._finish("背包扫描已取消" if self.cancelled else state["message"], now)
            if self.cancelled or not 0 <= now-stamp < .5 or stamp-self.last > .8:
                return self._finish("背包扫描已取消", now)
            self.last = stamp
            if not _world_shortcuts(frame):
                return self._finish("离开大世界，扫描已取消", now)
            if now >= self.next_check:
                if self._safe_login(frame) != self.login:
                    return self._finish("未确认安全场景或账号，扫描已取消", now)
                self.next_check = min(now + .5, self.deadline)
            if now < self.deadline:
                return self._message(f"{math.ceil(self.deadline-now)} 秒后自动扫描背包 · Esc 取消")
            if self.cancelled or self._blocked() or self.clock()-stamp >= .5:
                return self._finish("背包扫描已取消", now)
            try:
                _protect_children()
            except OSError:
                return self._finish("无法保护扫描进程，已取消", now)
            self.started = True
            self.scan_start = now
            result = self.worker.start(self.login)
            if not result["ok"]:
                return self._finish(result["error"], now)
            self.s.diagnostics.emit("inventory_start")
            return self._message("正在复核游戏账号")
        if self.pending_retry and self._blocked_retry():
            self._drop_retry()
        if (self.closed or not self.s._world_active or self.s.auto.requested
                or self.s.auto.enabled or self.flow.target or not self.visible):
            self.candidate = None
            return
        if now < self.next_check or not 0 <= now-stamp < .5:
            return
        self.next_check = now + .55
        if self.s._uid and (self.s._uid, self.hwnd()) in self.attempted and not self.pending_retry:
            return
        mode = self.s.store.get_state(inv._SETTING)
        if mode not in ("1", "each_login"):
            self.candidate = None
            return
        login = self._safe_login(frame)
        if self.pending_retry and login and login != self.pending_retry:
            self._drop_retry()
            return
        if not login or login != self.candidate or stamp-self.last > 1.2:
            self.candidate, self.last = login, stamp
            return
        uid, hwnd, _ = login
        self.pending_retry = None
        self.worker = inv.HubInventory(self.s.store, self._blocked, self.admin, overlay=True)
        self.attempted.add((uid, hwnd))
        if not self.worker.needs_scan(uid, get_account_sync(self.s.store)):
            return
        with self.lock:
            self.mode, self.login = mode, login
            self.cancelled = self.started = False
            if self._blocked():
                return self._finish("前台或设置已变化，扫描已取消", now)
            self.last = stamp
            self.deadline = self.clock() + 5
            self.s.diagnostics.emit("inventory_countdown", seconds=5)
        return self._message("5 秒后自动扫描背包 · Esc 取消")

    def _blocked_retry(self):
        uid, hwnd, _ = self.pending_retry
        return (self.closed or not self.visible or self.flow.target or self.s.auto.requested
                or self.s.auto.enabled or self.s._world_engaged or self.hwnd() != hwnd
                or self.s._uid != uid or self.s.store.get_state(inv._SETTING) != self.mode)
