"""Short, local-only account checks requested by the control hub."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import queue
import threading
import time
from pathlib import PureWindowsPath

from PIL import Image

from .core.capture import DEFAULT_ALLOWED_EXES, Win32BitBltCapture

_TIMEOUT = 180.0
_INTERVAL = 1.0
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _trusted_pid(hwnd: int) -> int:
    # The ordinary window finder permits a title-only fallback if process
    # queries fail. Importing personal data needs positive process verification.
    if not hwnd:
        return 0
    user = ctypes.WinDLL("user32")
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = wt.HANDLE
    window = wt.HWND(hwnd)
    pid = wt.DWORD()
    if not user.IsWindowVisible(window) or user.IsIconic(window):
        return 0
    if not user.GetWindowThreadProcessId(window, ctypes.byref(pid)) or not pid.value:
        return 0
    handle = kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return 0
    try:
        path = ctypes.create_unicode_buffer(1024)
        length = wt.DWORD(len(path))
        if not kernel.QueryFullProcessImageNameW(wt.HANDLE(handle), 0, path, ctypes.byref(length)):
            return 0
        if PureWindowsPath(path.value).name.casefold() not in {n.casefold() for n in DEFAULT_ALLOWED_EXES}:
            return 0
        return pid.value
    finally:
        kernel.CloseHandle(wt.HANDLE(handle))


def _game_window() -> tuple[int, int]:
    with Win32BitBltCapture() as finder:
        hwnd = finder.find_window()
        return hwnd, _trusted_pid(hwnd)


def _capture(hwnd):
    from windows_capture import WindowsCapture
    return WindowsCapture(window_hwnd=hwnd, cursor_capture=False, draw_border=False,
                          minimum_update_interval=1000)


def _client_image(hwnd: int, frame) -> Image.Image:
    # WGC textures are valid only inside the callback. Exclude the title bar
    # so that the existing bottom-right UID reader uses client coordinates.
    w, h = frame.width, frame.height
    rect = wt.RECT()
    if not ctypes.windll.user32.GetClientRect(wt.HWND(hwnd), ctypes.byref(rect)):
        raise RuntimeError("Missing game client")
    cw, ch = rect.right, rect.bottom
    if not (0 < cw <= w and 0 < ch <= h):
        raise RuntimeError("Game client resized")
    x = (w - cw) // 2
    y = h - ch - min(x, h - ch)
    raw = frame.frame_buffer[y:y + ch, x:x + cw].tobytes()
    return Image.frombytes("RGB", (cw, ch), raw, "raw", "BGRX")


class _LoginCapture:
    """One bounded frame queue. No timer or periodic desktop reads."""

    def __init__(self):
        self.frames = queue.Queue(maxsize=1)
        self.cancelled = threading.Event()
        self.closed = threading.Event()
        self.next_frame = 0.0

    def close(self):
        self.closed.set()
        try:
            self.frames.put_nowait(None)
        except queue.Full:
            pass

    def cancel(self):
        self.cancelled.set()
        self.close()

    def read(self, hwnd, pid, read_uid):
        deadline = time.monotonic() + _TIMEOUT
        capture = _capture(hwnd)

        def receive(frame, _control):
            now = time.monotonic()
            if self.closed.is_set() or now < self.next_frame or now >= deadline or self.frames.full():
                return
            self.next_frame = now + _INTERVAL
            try:
                image = _client_image(hwnd, frame)
                self.frames.put_nowait(image)
            except Exception:
                self.close()

        capture.frame_handler = receive
        capture.closed_handler = self.close
        control = capture.start_free_threaded()
        previous = ""
        try:
            while not self.closed.is_set():
                try:
                    image = self.frames.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    raise TimeoutError from None
                if image is None or self.closed.is_set():
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if _trusted_pid(hwnd) != pid:
                    break
                uid = read_uid(image)
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if uid and uid == previous and not self.closed.is_set() and _trusted_pid(hwnd) == pid:
                    return uid
                previous = uid
            return ""
        finally:
            self.closed.set()
            control.stop()
            capture.frame_handler = capture.closed_handler = None


class HubAccountSync:
    def __init__(self, store):
        self.store = store
        self._lock = threading.Lock()
        self._job = None
        self._thread = None
        self._notice = {}
        self._closed = False
        self.on_login = None

    def status(self):
        from .games.genshin_theater.account_sync import get_account_sync
        from .importers.showcase_sync import state as showcase_state
        state = get_account_sync(self.store)
        uid = self.store.get_active_uid()
        remote = showcase_state(self.store, uid) if uid else {}
        with self._lock:
            fields = {key: state.get(key) for key in ("status", "message", "counts", "observed_count")}
            if remote:
                fields["showcase"] = remote
                if state["status"] in ("waiting", "not_found"):
                    fields["message"] = "未发现完整库存文件。下列数量含已导入的展示柜数据。"
                    fields["counts"] = remote.get("counts", fields.get("counts"))
            return {**fields, **self._notice}

    def request(self, *, export=False):
        with self._lock:
            if self._closed:
                return {"ok": False, "error": "控制中心正在关闭"}
            running = self._job is not None
            if not running:
                self._notice = {"status": "waiting", "message": "正在核对游戏 UID，请登录并保持游戏窗口可见。"}
                self._job = _LoginCapture()
                self._job.export_once = export
                self._thread = threading.Thread(target=self._run, args=(self._job,), daemon=True,
                                                name="hub-local-account")
                self._thread.start()
        return {"ok": True, "already_running": running, "account_sync": self.status()}

    def _run(self, job):
        notice = {}
        try:
            from .games.genshin_theater.account_sync import read_uid, sync_local
            hwnd, pid = _game_window()
            if not pid or job.cancelled.is_set():
                notice = {"status": "waiting_game", "message": "未能确认游戏窗口。请打开原神后重新核对。"}
                return
            uid = job.read(hwnd, pid, read_uid)
            if not uid or job.cancelled.is_set():
                notice = {"status": "waiting_game", "message": "游戏窗口已关闭或变更，请重新核对。"}
                return
            with self._lock:
                if job.cancelled.is_set():
                    return
                self._notice = {"status": "importing", "message": "已核对游戏 UID，正在检查本地 GOOD 文件。"}
            result = sync_local(self.store, uid)
            from .importers.showcase_sync import OPT_IN, export_and_import
            if not job.cancelled.is_set() and (job.export_once or self.store.get_state(OPT_IN) == "1"):
                with self._lock:
                    self._notice = {"status":"importing", "message":"正在导出展示柜 GOOD 并回读"}
                def cancelled():
                    return (job.cancelled.is_set() or _trusted_pid(hwnd) != pid
                            or (not job.export_once and self.store.get_state(OPT_IN) != "1"))
                export_and_import(self.store, uid, cancelled=cancelled)
            if self.on_login and not job.cancelled.is_set():
                self.on_login(uid,hwnd,pid,result)
        except TimeoutError:
            notice = {"status": "timeout", "message": "等待登录已超时。进入游戏后可点击「重新核对」。"}
        except Exception:
            # Do not log OCR output, game identifiers or import paths.
            notice = {"status": "error", "message": "本地核对未完成，请检查游戏窗口和抓图权限后重试。"}
        finally:
            with self._lock:
                self._notice = {} if job.cancelled.is_set() else notice
                self._job = None

    def cancel(self, *, shutdown=False):
        with self._lock:
            self._closed = self._closed or shutdown
            if self._job:
                self._job.cancel()
            worker = self._thread
            self._notice = {}
        if worker and worker.is_alive():
            worker.join(timeout=1)
