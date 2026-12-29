"""Non-combat auto-navigation module prototype for ``Pojun-Genshin-Assistant``.

Compliance Red Lines (BetterGI-aligned, strictly enforced):
- ZERO memory R/W APIs used
- ZERO DLL injection or low-level global hooks (uses polling APIs only)
- ZERO packet capture or network modification
- ZERO game file modification
- ZERO combat automation (SceneGate strictly allowlists non-combat theater UI scenes)

Supported non-combat actions:
- Character selection clicks / menu clicks
- Scroll (wheel notches)
- Confirm dialog clicks
- Safe UI key taps (strict allowlist, e.g. ESC)

Coordinates are ALWAYS normalized through a 1920x1080 reference canvas and mapped
to the target HWND client area resolution with DPI awareness and virtual desktop
normalization before calling Windows ``SendInput``.
"""

from __future__ import annotations

import ctypes
import json
import math
import sys
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Callable, Deque, Dict, FrozenSet, List, Optional, Protocol, Tuple

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

REF_WIDTH: int = 1920
REF_HEIGHT: int = 1080
DEFAULT_DPI: int = 96
WHEEL_DELTA: int = 120
VK_F12: int = 0x7B

# Windows SendInput constants
INPUT_MOUSE: int = 0
INPUT_KEYBOARD: int = 1

MOUSEEVENTF_MOVE: int = 0x0001
MOUSEEVENTF_LEFTDOWN: int = 0x0002
MOUSEEVENTF_LEFTUP: int = 0x0004
MOUSEEVENTF_WHEEL: int = 0x0800
MOUSEEVENTF_VIRTUALDESK: int = 0x4000
MOUSEEVENTF_ABSOLUTE: int = 0x8000

KEYEVENTF_KEYUP: int = 0x0002

# Process query limited info (metadata/elevation token only, NO memory reading)
PROCESS_QUERY_LIMITED_INFORMATION: int = 0x1000
TOKEN_QUERY: int = 0x0008
TOKEN_ELEVATION_CLASS: int = 20
ERROR_ACCESS_DENIED: int = 5

# Virtual screen system metrics
SM_XVIRTUALSCREEN: int = 76
SM_YVIRTUALSCREEN: int = 77
SM_CXVIRTUALSCREEN: int = 78
SM_CYVIRTUALSCREEN: int = 79


# ---------------------------------------------------------------------------
# Enums & Allowlists
# ---------------------------------------------------------------------------

class NonCombatScene(str, Enum):
    """Strict allowlist of non-combat Imaginarium Theater UI scenes."""

    THEATER_CHARACTER_SELECT = "THEATER_CHARACTER_SELECT"
    THEATER_TEAM_BUILD = "THEATER_TEAM_BUILD"
    THEATER_EVENT_CARD = "THEATER_EVENT_CARD"
    THEATER_CONFIRM_DIALOG = "THEATER_CONFIRM_DIALOG"
    THEATER_MENU = "THEATER_MENU"


ALLOWED_NON_COMBAT_SCENES: FrozenSet[str] = frozenset(s.value for s in NonCombatScene)

# Strict allowlist of safe non-combat UI virtual keys (e.g., ESC, Enter)
ALLOWED_UI_KEYS: FrozenSet[int] = frozenset(
    {
        0x1B,  # VK_ESCAPE
        0x0D,  # VK_RETURN
    }
)


class AspectMode(str, Enum):
    """How a 1920x1080 reference canvas maps into non-16:9 client areas."""

    LETTERBOX_16_9 = "letterbox_16_9"
    STRETCH = "stretch"


class NavigatorState(str, Enum):
    """Safety state machine states."""

    IDLE = "IDLE"
    RUNNING = "RUNNING"
    PAUSED_FOCUS_LOST = "PAUSED_FOCUS_LOST"
    PAUSED_MINIMIZED = "PAUSED_MINIMIZED"
    STOPPED_EMERGENCY = "STOPPED_EMERGENCY"
    STOPPED_MOUSE_ABORT = "STOPPED_MOUSE_ABORT"
    STOPPED_UIPI_BLOCKED = "STOPPED_UIPI_BLOCKED"
    STOPPED_WINDOW_INVALID = "STOPPED_WINDOW_INVALID"


class ActionType(str, Enum):
    CLICK = "click"
    SCROLL = "scroll"
    MOVE = "move"
    KEY_TAP = "key_tap"


class ActionStatus(str, Enum):
    OK = "OK"
    DRY_RUN = "DRY_RUN"
    BLOCKED_EMERGENCY = "BLOCKED_EMERGENCY"
    BLOCKED_MOUSE_ABORT = "BLOCKED_MOUSE_ABORT"
    BLOCKED_UIPI = "BLOCKED_UIPI"
    BLOCKED_WINDOW_INVALID = "BLOCKED_WINDOW_INVALID"
    BLOCKED_FOCUS_LOST = "BLOCKED_FOCUS_LOST"
    BLOCKED_MINIMIZED = "BLOCKED_MINIMIZED"
    BLOCKED_SCENE_GATE = "BLOCKED_SCENE_GATE"
    BLOCKED_COOLDOWN = "BLOCKED_COOLDOWN"
    BLOCKED_COORD_OUT_OF_RANGE = "BLOCKED_COORD_OUT_OF_RANGE"
    BLOCKED_KEY_NOT_ALLOWED = "BLOCKED_KEY_NOT_ALLOWED"
    ERROR_INPUT_DISPATCH = "ERROR_INPUT_DISPATCH"


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ClientGeometry:
    """Actual game window client area geometry in screen coordinates."""

    origin_x: int
    origin_y: int
    width: int
    height: int
    dpi: int = DEFAULT_DPI
    virtual_left: int = 0
    virtual_top: int = 0
    virtual_width: int = REF_WIDTH
    virtual_height: int = REF_HEIGHT


@dataclass(frozen=True)
class MappedPoint:
    """Full coordinate mapping trace from 1920x1080 reference canvas to SendInput."""

    ref_x: float
    ref_y: float
    norm_x: float
    norm_y: float
    client_x: int
    client_y: int
    screen_x: int
    screen_y: int
    sendinput_x: int
    sendinput_y: int
    dpi: int
    dpi_scale: float


@dataclass(frozen=True)
class UIPIStatus:
    """User Interface Privilege Isolation compatibility check result."""

    compatible: bool
    self_elevated: bool
    target_elevated: bool
    reason: str


@dataclass(frozen=True)
class SceneSnapshot:
    """Latest recognized UI scene from the vision pipeline."""

    scene: str
    confidence: float
    timestamp_monotonic: float
    source: str = "scene_classifier"

    def age_seconds(self, now_monotonic: float) -> float:
        return max(0.0, now_monotonic - self.timestamp_monotonic)


@dataclass(frozen=True)
class NavigatorConfig:
    """Runtime configuration for AutoNavigator."""

    emergency_hotkey_vk: int = VK_F12
    mouse_abort_threshold_px: float = 18.0
    min_scene_confidence: float = 0.75
    max_scene_age_s: float = 1.5
    min_action_interval_s: float = 0.35
    per_target_cooldown_s: float = 1.0
    click_hold_s: float = 0.04
    auto_resume_on_focus: bool = True
    aspect_mode: AspectMode = AspectMode.LETTERBOX_16_9
    dpi_aware: bool = True
    dry_run: bool = False
    audit_log_path: Optional[Path] = None
    audit_memory_limit: int = 500
    allowed_scenes: FrozenSet[str] = ALLOWED_NON_COMBAT_SCENES
    allowed_ui_keys: FrozenSet[int] = ALLOWED_UI_KEYS


@dataclass
class AuditEntry:
    """Structured audit record written for every attempted action."""

    timestamp_iso: str
    action_id: int
    action_type: str
    action_tag: str
    status: str
    navigator_state: str
    detail: str
    scene: Optional[str] = None
    scene_confidence: Optional[float] = None
    ref_point: Optional[Tuple[float, float]] = None
    norm_point: Optional[Tuple[float, float]] = None
    screen_point: Optional[Tuple[int, int]] = None
    sendinput_abs: Optional[Tuple[int, int]] = None
    client_size: Optional[Tuple[int, int]] = None
    dpi: Optional[int] = None
    scroll_delta: Optional[int] = None
    key_vk: Optional[int] = None

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class ActionResult:
    """Outcome of a single guarded non-combat action attempt."""

    ok: bool
    status: ActionStatus
    state: NavigatorState
    detail: str
    mapped: Optional[MappedPoint] = None
    uipi: Optional[UIPIStatus] = None
    audit_id: Optional[int] = None


# ---------------------------------------------------------------------------
# Coordinate Normalization & Mapping
# ---------------------------------------------------------------------------

class CanvasMapper:
    """Maps 1920x1080 reference coordinates to HWND client area + SendInput space."""

    def __init__(
        self,
        aspect_mode: AspectMode = AspectMode.LETTERBOX_16_9,
        dpi_aware: bool = True,
    ) -> None:
        self.aspect_mode = aspect_mode
        self.dpi_aware = dpi_aware

    def map_ref_point(
        self,
        ref_x: float,
        ref_y: float,
        geom: ClientGeometry,
    ) -> MappedPoint:
        if not (0.0 <= ref_x <= REF_WIDTH and 0.0 <= ref_y <= REF_HEIGHT):
            raise ValueError(
                f"Reference point ({ref_x}, {ref_y}) out of 1920x1080 bounds"
            )
        if geom.width <= 0 or geom.height <= 0:
            raise ValueError(
                f"Invalid client geometry size: {geom.width}x{geom.height}"
            )
        if geom.virtual_width <= 0 or geom.virtual_height <= 0:
            raise ValueError(
                f"Invalid virtual screen size: {geom.virtual_width}x{geom.virtual_height}"
            )

        norm_x = ref_x / float(REF_WIDTH)
        norm_y = ref_y / float(REF_HEIGHT)
        dpi = geom.dpi if geom.dpi > 0 else DEFAULT_DPI
        dpi_scale = dpi / float(DEFAULT_DPI)

        if self.aspect_mode == AspectMode.STRETCH:
            client_x_f = norm_x * geom.width
            client_y_f = norm_y * geom.height
        else:
            ref_aspect = REF_WIDTH / float(REF_HEIGHT)
            client_aspect = geom.width / float(geom.height)
            if client_aspect > ref_aspect:
                # Pillarbox (e.g. 21:9 ultrawide): fit height, center horizontally
                active_h = float(geom.height)
                active_w = active_h * ref_aspect
                offset_x = (geom.width - active_w) * 0.5
                offset_y = 0.0
            else:
                # Letterbox (e.g. 16:10 or 4:3): fit width, center vertically
                active_w = float(geom.width)
                active_h = active_w / ref_aspect
                offset_x = 0.0
                offset_y = (geom.height - active_h) * 0.5
            client_x_f = offset_x + norm_x * active_w
            client_y_f = offset_y + norm_y * active_h

        client_x = int(round(max(0.0, min(geom.width - 1, client_x_f))))
        client_y = int(round(max(0.0, min(geom.height - 1, client_y_f))))

        if self.dpi_aware:
            screen_x = geom.origin_x + client_x
            screen_y = geom.origin_y + client_y
        else:
            # Non-DPI-aware fallback: scale only client offset to physical pixels (origin is already screen-space)
            screen_x = geom.origin_x + int(round(client_x * dpi_scale))
            screen_y = geom.origin_y + int(round(client_y * dpi_scale))

        # Normalize to [0, 65535] over virtual desktop for multi-monitor SendInput
        rel_x = (screen_x - geom.virtual_left) / float(max(1, geom.virtual_width - 1))
        rel_y = (screen_y - geom.virtual_top) / float(max(1, geom.virtual_height - 1))
        sendinput_x = int(round(max(0.0, min(1.0, rel_x)) * 65535.0))
        sendinput_y = int(round(max(0.0, min(1.0, rel_y)) * 65535.0))

        return MappedPoint(
            ref_x=ref_x,
            ref_y=ref_y,
            norm_x=norm_x,
            norm_y=norm_y,
            client_x=client_x,
            client_y=client_y,
            screen_x=screen_x,
            screen_y=screen_y,
            sendinput_x=sendinput_x,
            sendinput_y=sendinput_y,
            dpi=dpi,
            dpi_scale=dpi_scale,
        )


# ---------------------------------------------------------------------------
# Audit Logging
# ---------------------------------------------------------------------------

class AuditLogger:
    """Thread-safe structured audit log (in-memory ring buffer + optional JSONL file)."""

    MAX_AUDIT_FILE_BYTES: int = 2 * 1024 * 1024  # 2 MB single-backup rotation (.jsonl.1)

    def __init__(self, path: Optional[Path] = None, memory_limit: int = 500) -> None:
        self._path = Path(path) if path is not None else None
        self._lock = threading.Lock()
        self._entries: Deque[AuditEntry] = deque(maxlen=max(1, memory_limit))
        self._next_id: int = 1
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)

    def _rotate_if_needed(self) -> None:
        if self._path is None:
            return
        try:
            if self._path.exists() and self._path.stat().st_size >= self.MAX_AUDIT_FILE_BYTES:
                backup = self._path.with_name(self._path.name + ".1")
                self._path.replace(backup)
        except OSError:
            pass

    def record(
        self,
        *,
        action_type: ActionType,
        action_tag: str,
        status: ActionStatus,
        navigator_state: NavigatorState,
        detail: str,
        scene_snapshot: Optional[SceneSnapshot] = None,
        mapped: Optional[MappedPoint] = None,
        client_size: Optional[Tuple[int, int]] = None,
        scroll_delta: Optional[int] = None,
        key_vk: Optional[int] = None,
    ) -> AuditEntry:
        with self._lock:
            entry = AuditEntry(
                timestamp_iso=datetime.now(timezone.utc).isoformat(),
                action_id=self._next_id,
                action_type=action_type.value,
                action_tag=action_tag,
                status=status.value,
                navigator_state=navigator_state.value,
                detail=detail,
                scene=scene_snapshot.scene if scene_snapshot else None,
                scene_confidence=scene_snapshot.confidence if scene_snapshot else None,
                ref_point=(mapped.ref_x, mapped.ref_y) if mapped else None,
                norm_point=(round(mapped.norm_x, 6), round(mapped.norm_y, 6)) if mapped else None,
                screen_point=(mapped.screen_x, mapped.screen_y) if mapped else None,
                sendinput_abs=(mapped.sendinput_x, mapped.sendinput_y) if mapped else None,
                client_size=client_size,
                dpi=mapped.dpi if mapped else None,
                scroll_delta=scroll_delta,
                key_vk=key_vk,
            )
            self._next_id += 1
            self._entries.append(entry)
            if self._path is not None:
                self._rotate_if_needed()
                with self._path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")
            return entry

    def recent(self, limit: int = 50) -> List[AuditEntry]:
        with self._lock:
            items = list(self._entries)
        return items[-max(1, limit) :]


# ---------------------------------------------------------------------------
# Win32 Backend Abstraction & Real Windows SendInput Implementation
# ---------------------------------------------------------------------------

class Win32Backend(Protocol):
    """Minimal OS boundary interface, easily mocked in offline pytest suites."""

    def is_window(self, hwnd: int) -> bool: ...
    def is_minimized(self, hwnd: int) -> bool: ...
    def get_foreground_window(self) -> int: ...
    def get_client_geometry(self, hwnd: int) -> ClientGeometry: ...
    def get_cursor_pos(self) -> Tuple[int, int]: ...
    def is_key_down(self, vk: int) -> bool: ...
    def check_uipi(self, hwnd: int) -> UIPIStatus: ...
    def send_mouse_move(self, abs_x: int, abs_y: int) -> bool: ...
    def send_mouse_button(self, down: bool) -> bool: ...
    def send_mouse_wheel(self, delta: int) -> bool: ...
    def send_key(self, vk: int, down: bool) -> bool: ...


class WindowsSendInputBackend:
    """Real Windows ``SendInput`` backend using ``ctypes`` (zero memory read/write).

    Instantiates cleanly only on Windows; raises ``RuntimeError`` on non-Windows
    platforms so offline callers get a clear error instead of AttributeError.
    """

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError(
                "WindowsSendInputBackend requires Windows (sys.platform == 'win32'). "
                "Inject a mock Win32Backend for offline testing on Linux/macOS."
            )
        from ctypes import wintypes

        self._wintypes = wintypes
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        self._setup_structs()

    def _setup_structs(self) -> None:
        ulong_ptr = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
        wintypes = self._wintypes

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ulong_ptr),
            ]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ulong_ptr),
            ]

        class _INPUTUNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

        class TOKEN_ELEVATION(ctypes.Structure):
            _fields_ = [("TokenIsElevated", wintypes.DWORD)]

        self._MOUSEINPUT = MOUSEINPUT
        self._KEYBDINPUT = KEYBDINPUT
        self._INPUT = INPUT
        self._TOKEN_ELEVATION = TOKEN_ELEVATION

    def _dispatch(self, inp: object) -> bool:
        sent = self._user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(self._INPUT))
        return bool(sent == 1)

    def is_window(self, hwnd: int) -> bool:
        return bool(hwnd and self._user32.IsWindow(hwnd))

    def is_minimized(self, hwnd: int) -> bool:
        return bool(hwnd and self._user32.IsIconic(hwnd))

    def get_foreground_window(self) -> int:
        return int(self._user32.GetForegroundWindow() or 0)

    def get_client_geometry(self, hwnd: int) -> ClientGeometry:
        wintypes = self._wintypes
        rect = wintypes.RECT()
        if not self._user32.GetClientRect(hwnd, ctypes.byref(rect)):
            raise OSError("GetClientRect failed")
        origin = wintypes.POINT(0, 0)
        if not self._user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            raise OSError("ClientToScreen failed")

        dpi = DEFAULT_DPI
        get_dpi_fn = getattr(self._user32, "GetDpiForWindow", None)
        if get_dpi_fn is not None:
            detected = int(get_dpi_fn(hwnd) or 0)
            if detected > 0:
                dpi = detected

        vx = int(self._user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        vy = int(self._user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        vw = int(self._user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        vh = int(self._user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        return ClientGeometry(
            origin_x=int(origin.x),
            origin_y=int(origin.y),
            width=int(rect.right - rect.left),
            height=int(rect.bottom - rect.top),
            dpi=dpi,
            virtual_left=vx,
            virtual_top=vy,
            virtual_width=vw if vw > 0 else REF_WIDTH,
            virtual_height=vh if vh > 0 else REF_HEIGHT,
        )

    def get_cursor_pos(self) -> Tuple[int, int]:
        pt = self._wintypes.POINT()
        if not self._user32.GetCursorPos(ctypes.byref(pt)):
            raise OSError("GetCursorPos failed")
        return int(pt.x), int(pt.y)

    def is_key_down(self, vk: int) -> bool:
        return bool(self._user32.GetAsyncKeyState(vk) & 0x8000)

    def _query_token_elevated(self, h_process: int) -> Optional[bool]:
        h_token = self._wintypes.HANDLE()
        if not self._advapi32.OpenProcessToken(
            h_process, TOKEN_QUERY, ctypes.byref(h_token)
        ):
            return None
        try:
            elev = self._TOKEN_ELEVATION()
            ret_len = self._wintypes.DWORD(0)
            ok = self._advapi32.GetTokenInformation(
                h_token,
                TOKEN_ELEVATION_CLASS,
                ctypes.byref(elev),
                ctypes.sizeof(elev),
                ctypes.byref(ret_len),
            )
            if not ok:
                return None
            return bool(elev.TokenIsElevated)
        finally:
            self._kernel32.CloseHandle(h_token)

    def check_uipi(self, hwnd: int) -> UIPIStatus:
        self_elev = bool(self._query_token_elevated(self._kernel32.GetCurrentProcess()))
        pid = self._wintypes.DWORD(0)
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == 0:
            return UIPIStatus(
                compatible=False,
                self_elevated=self_elev,
                target_elevated=False,
                reason="无法获取目标窗口 PID（窗口句柄可能已失效）",
            )

        h_proc = self._kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value
        )
        if not h_proc:
            err = ctypes.get_last_error()
            if err == ERROR_ACCESS_DENIED and not self_elev:
                return UIPIStatus(
                    compatible=False,
                    self_elevated=False,
                    target_elevated=True,
                    reason=(
                        "UIPI 权限拦截：目标游戏窗口以管理员权限运行，当前助手为普通权限，"
                        "Windows 将静默丢弃 SendInput。请以管理员身份重启助手。"
                    ),
                )
            return UIPIStatus(
                compatible=self_elev,
                self_elevated=self_elev,
                target_elevated=False,
                reason=f"无法查询目标进程令牌 (WinError={err})",
            )

        try:
            target_elev = self._query_token_elevated(h_proc)
            if target_elev is None:
                return UIPIStatus(
                    compatible=self_elev,
                    self_elevated=self_elev,
                    target_elevated=False,
                    reason="无法读取目标进程提权状态",
                )
            if target_elev and not self_elev:
                return UIPIStatus(
                    compatible=False,
                    self_elevated=False,
                    target_elevated=True,
                    reason=(
                        "UIPI 权限拦截：目标游戏窗口以管理员权限运行，当前助手为普通权限，"
                        "Windows 将静默丢弃 SendInput。请以管理员身份重启助手。"
                    ),
                )
            return UIPIStatus(
                compatible=True,
                self_elevated=self_elev,
                target_elevated=target_elev,
                reason="OK",
            )
        finally:
            self._kernel32.CloseHandle(h_proc)

    def send_mouse_move(self, abs_x: int, abs_y: int) -> bool:
        mi = self._MOUSEINPUT(
            dx=abs_x,
            dy=abs_y,
            mouseData=0,
            dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
            time=0,
            dwExtraInfo=0,
        )
        inp = self._INPUT(type=INPUT_MOUSE, mi=mi)
        return self._dispatch(inp)

    def send_mouse_button(self, down: bool) -> bool:
        flag = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
        mi = self._MOUSEINPUT(
            dx=0, dy=0, mouseData=0, dwFlags=flag, time=0, dwExtraInfo=0
        )
        inp = self._INPUT(type=INPUT_MOUSE, mi=mi)
        return self._dispatch(inp)

    def send_mouse_wheel(self, delta: int) -> bool:
        mi = self._MOUSEINPUT(
            dx=0,
            dy=0,
            mouseData=ctypes.c_uint32(delta).value,
            dwFlags=MOUSEEVENTF_WHEEL,
            time=0,
            dwExtraInfo=0,
        )
        inp = self._INPUT(type=INPUT_MOUSE, mi=mi)
        return self._dispatch(inp)

    def send_key(self, vk: int, down: bool) -> bool:
        flag = 0 if down else KEYEVENTF_KEYUP
        ki = self._KEYBDINPUT(
            wVk=vk, wScan=0, dwFlags=flag, time=0, dwExtraInfo=0
        )
        inp = self._INPUT(type=INPUT_KEYBOARD, ki=ki)
        return self._dispatch(inp)


# ---------------------------------------------------------------------------
# SceneGate Validation
# ---------------------------------------------------------------------------

class SceneGate:
    """Rejects actions whenever the game is not in an approved fresh non-combat scene."""

    def __init__(
        self,
        allowed_scenes: FrozenSet[str] = ALLOWED_NON_COMBAT_SCENES,
        min_confidence: float = 0.75,
        max_age_s: float = 1.5,
    ) -> None:
        self.allowed_scenes = allowed_scenes
        self.min_confidence = min_confidence
        self.max_age_s = max_age_s

    def check(
        self,
        snapshot: Optional[SceneSnapshot],
        now_monotonic: float,
        expected_scenes: Optional[FrozenSet[str]] = None,
    ) -> Tuple[bool, str]:
        if snapshot is None:
            return False, "SceneGate 拦截：缺少当前场景快照"
        if snapshot.scene not in self.allowed_scenes:
            return (
                False,
                f"SceneGate 拦截：场景 '{snapshot.scene}' 不在非战斗白名单内（禁止战斗或未知界面操作）",
            )
        if expected_scenes is not None and snapshot.scene not in expected_scenes:
            return (
                False,
                f"SceneGate 拦截：当前场景 '{snapshot.scene}' 与动作要求 {sorted(expected_scenes)} 不匹配",
            )
        if snapshot.confidence < self.min_confidence:
            return (
                False,
                f"SceneGate 拦截：场景置信度过低 ({snapshot.confidence:.2f} < {self.min_confidence:.2f})",
            )
        age = snapshot.age_seconds(now_monotonic)
        if age > self.max_age_s:
            return (
                False,
                f"SceneGate 拦截：场景快照已过期 ({age:.2f}s > {self.max_age_s:.2f}s)",
            )
        return True, "OK"


# ---------------------------------------------------------------------------
# Main Safety Controller: AutoNavigator
# ---------------------------------------------------------------------------

class AutoNavigator:
    """Guarded non-combat input controller for ``Pojun-Genshin-Assistant``."""

    def __init__(
        self,
        hwnd: int,
        backend: Optional[Win32Backend] = None,
        config: Optional[NavigatorConfig] = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.hwnd = hwnd
        self.config = config or NavigatorConfig()
        self.backend: Win32Backend = backend if backend is not None else WindowsSendInputBackend()
        self._clock = clock
        self._sleeper = sleeper

        self.mapper = CanvasMapper(
            aspect_mode=self.config.aspect_mode,
            dpi_aware=self.config.dpi_aware,
        )
        self.scene_gate = SceneGate(
            allowed_scenes=self.config.allowed_scenes,
            min_confidence=self.config.min_scene_confidence,
            max_age_s=self.config.max_scene_age_s,
        )
        self.audit = AuditLogger(
            path=self.config.audit_log_path,
            memory_limit=self.config.audit_memory_limit,
        )

        self._lock = threading.RLock()
        self._state: NavigatorState = NavigatorState.IDLE
        self._state_reason: str = "init"
        self._last_action_ts: Optional[float] = None
        self._last_target_ts: Dict[str, float] = {}
        self._last_sent_cursor: Optional[Tuple[int, int]] = None
        self._stop_latched: bool = False

    @property
    def state(self) -> NavigatorState:
        with self._lock:
            return self._state

    @property
    def state_reason(self) -> str:
        with self._lock:
            return self._state_reason

    def set_hwnd(self, hwnd: int) -> None:
        with self._lock:
            self.hwnd = hwnd
            self._last_sent_cursor = None

    def trigger_emergency_stop(self, reason: str = "手动触发急停") -> None:
        with self._lock:
            self._stop_latched = True
            self._state = NavigatorState.STOPPED_EMERGENCY
            self._state_reason = reason

    def reset(self) -> None:
        """Clear latched emergency / mouse-abort stop after explicit user action."""
        with self._lock:
            self._stop_latched = False
            self._last_sent_cursor = None
            self._state = NavigatorState.IDLE
            self._state_reason = "user_reset"

    def _check_safety_gates(
        self,
        *,
        action_type: ActionType,
        action_tag: str,
        scene_snapshot: Optional[SceneSnapshot],
        expected_scenes: Optional[FrozenSet[str]],
        now: float,
    ) -> Tuple[Optional[ActionStatus], str, Optional[UIPIStatus]]:
        # 1. Latched emergency stop or hotkey poll (F12)
        if self._stop_latched or self._state == NavigatorState.STOPPED_EMERGENCY:
            return ActionStatus.BLOCKED_EMERGENCY, self._state_reason or "急停已触发", None
        if self.backend.is_key_down(self.config.emergency_hotkey_vk):
            self.trigger_emergency_stop(
                f"检测到全局急停热键 (VK=0x{self.config.emergency_hotkey_vk:02X})"
            )
            return ActionStatus.BLOCKED_EMERGENCY, self._state_reason, None

        # 2. Latched mouse-move abort
        if self._state == NavigatorState.STOPPED_MOUSE_ABORT:
            return ActionStatus.BLOCKED_MOUSE_ABORT, self._state_reason, None
        if self._last_sent_cursor is not None:
            cur_x, cur_y = self.backend.get_cursor_pos()
            lx, ly = self._last_sent_cursor
            dist = math.hypot(cur_x - lx, cur_y - ly)
            if dist > self.config.mouse_abort_threshold_px:
                self._state = NavigatorState.STOPPED_MOUSE_ABORT
                self._state_reason = (
                    f"检测到人工鼠标移动 ({dist:.1f}px > {self.config.mouse_abort_threshold_px:.1f}px)，已自动中断"
                )
                return ActionStatus.BLOCKED_MOUSE_ABORT, self._state_reason, None

        # 3. Window existence, minimized, focus-loss auto-pause
        if not self.backend.is_window(self.hwnd):
            self._state = NavigatorState.STOPPED_WINDOW_INVALID
            self._state_reason = f"游戏窗口句柄无效 (hwnd={self.hwnd})"
            return ActionStatus.BLOCKED_WINDOW_INVALID, self._state_reason, None

        if self.backend.is_minimized(self.hwnd):
            self._state = NavigatorState.PAUSED_MINIMIZED
            self._state_reason = "游戏窗口已最小化，自动暂停"
            return ActionStatus.BLOCKED_MINIMIZED, self._state_reason, None

        if self.backend.get_foreground_window() != self.hwnd:
            self._state = NavigatorState.PAUSED_FOCUS_LOST
            self._state_reason = "游戏窗口失焦，自动暂停"
            return ActionStatus.BLOCKED_FOCUS_LOST, self._state_reason, None

        if self._state in (NavigatorState.PAUSED_FOCUS_LOST, NavigatorState.PAUSED_MINIMIZED):
            if not self.config.auto_resume_on_focus:
                return (
                    ActionStatus.BLOCKED_FOCUS_LOST,
                    "窗口已恢复焦点，但 auto_resume_on_focus=False，等待手动 reset()",
                    None,
                )

        # 4. UIPI privilege compatibility check
        uipi = self.backend.check_uipi(self.hwnd)
        if not uipi.compatible:
            self._state = NavigatorState.STOPPED_UIPI_BLOCKED
            self._state_reason = uipi.reason
            return ActionStatus.BLOCKED_UIPI, uipi.reason, uipi

        # 5. SceneGate check (non-combat allowlist + confidence + freshness)
        gate_ok, gate_reason = self.scene_gate.check(
            scene_snapshot, now_monotonic=now, expected_scenes=expected_scenes
        )
        if not gate_ok:
            return ActionStatus.BLOCKED_SCENE_GATE, gate_reason, uipi

        # 6. Cooldown anti-double-click (global + per target tag)
        if self._last_action_ts is not None:
            elapsed = now - self._last_action_ts
            if elapsed < self.config.min_action_interval_s:
                return (
                    ActionStatus.BLOCKED_COOLDOWN,
                    f"全局冷却中 ({elapsed:.2f}s < {self.config.min_action_interval_s:.2f}s)",
                    uipi,
                )
        last_tag_ts = self._last_target_ts.get(action_tag)
        if last_tag_ts is not None:
            elapsed_tag = now - last_tag_ts
            if elapsed_tag < self.config.per_target_cooldown_s:
                return (
                    ActionStatus.BLOCKED_COOLDOWN,
                    f"目标 '{action_tag}' 冷却防连点中 ({elapsed_tag:.2f}s < {self.config.per_target_cooldown_s:.2f}s)",
                    uipi,
                )

        self._state = NavigatorState.RUNNING
        self._state_reason = "running"
        return None, "OK", uipi

    def _finish_audit(
        self,
        *,
        action_type: ActionType,
        action_tag: str,
        status: ActionStatus,
        detail: str,
        scene_snapshot: Optional[SceneSnapshot],
        mapped: Optional[MappedPoint] = None,
        client_size: Optional[Tuple[int, int]] = None,
        scroll_delta: Optional[int] = None,
        key_vk: Optional[int] = None,
        uipi: Optional[UIPIStatus] = None,
    ) -> ActionResult:
        entry = self.audit.record(
            action_type=action_type,
            action_tag=action_tag,
            status=status,
            navigator_state=self._state,
            detail=detail,
            scene_snapshot=scene_snapshot,
            mapped=mapped,
            client_size=client_size,
            scroll_delta=scroll_delta,
            key_vk=key_vk,
        )
        ok = status in (ActionStatus.OK, ActionStatus.DRY_RUN)
        return ActionResult(
            ok=ok,
            status=status,
            state=self._state,
            detail=detail,
            mapped=mapped,
            uipi=uipi,
            audit_id=entry.action_id,
        )

    def _map_point_safe(
        self, ref_x: float, ref_y: float
    ) -> Tuple[Optional[MappedPoint], Optional[ClientGeometry], Optional[str]]:
        try:
            geom = self.backend.get_client_geometry(self.hwnd)
            mapped = self.mapper.map_ref_point(ref_x, ref_y, geom)
            return mapped, geom, None
        except Exception as exc:  # noqa: BLE001
            return None, None, str(exc)

    def click_ref(
        self,
        ref_x: float,
        ref_y: float,
        *,
        scene_snapshot: Optional[SceneSnapshot],
        action_tag: Optional[str] = None,
        expected_scenes: Optional[FrozenSet[str]] = None,
    ) -> ActionResult:
        """Click a point specified on the 1920x1080 reference canvas."""
        tag = action_tag or f"click:{int(round(ref_x))}x{int(round(ref_y))}"
        with self._lock:
            now = self._clock()
            blocked, reason, uipi = self._check_safety_gates(
                action_type=ActionType.CLICK,
                action_tag=tag,
                scene_snapshot=scene_snapshot,
                expected_scenes=expected_scenes,
                now=now,
            )
            if blocked is not None:
                return self._finish_audit(
                    action_type=ActionType.CLICK,
                    action_tag=tag,
                    status=blocked,
                    detail=reason,
                    scene_snapshot=scene_snapshot,
                    uipi=uipi,
                )

            mapped, geom, map_err = self._map_point_safe(ref_x, ref_y)
            if map_err or mapped is None or geom is None:
                return self._finish_audit(
                    action_type=ActionType.CLICK,
                    action_tag=tag,
                    status=ActionStatus.BLOCKED_COORD_OUT_OF_RANGE,
                    detail=f"坐标映射失败：{map_err}",
                    scene_snapshot=scene_snapshot,
                    uipi=uipi,
                )

            client_size = (geom.width, geom.height)
            if self.config.dry_run:
                self._last_action_ts = now
                self._last_target_ts[tag] = now
                return self._finish_audit(
                    action_type=ActionType.CLICK,
                    action_tag=tag,
                    status=ActionStatus.DRY_RUN,
                    detail="dry_run: 通过全部安全校验，未实际下发 SendInput",
                    scene_snapshot=scene_snapshot,
                    mapped=mapped,
                    client_size=client_size,
                    uipi=uipi,
                )

            hold_s = self.config.click_hold_s
            ok_move = self.backend.send_mouse_move(mapped.sendinput_x, mapped.sendinput_y)
            self._last_sent_cursor = (mapped.screen_x, mapped.screen_y)
            if not ok_move:
                return self._finish_audit(
                    action_type=ActionType.CLICK,
                    action_tag=tag,
                    status=ActionStatus.ERROR_INPUT_DISPATCH,
                    detail="SendInput 下发点击失败",
                    scene_snapshot=scene_snapshot,
                    mapped=mapped,
                    client_size=client_size,
                    uipi=uipi,
                )

        # Perform button press, hold sleep, and guaranteed release outside _lock
        # so trigger_emergency_stop() is never blocked by click_hold_s.
        button_down = False
        ok_up = False
        try:
            with self._lock:
                button_down = bool(self.backend.send_mouse_button(True))
            if button_down and hold_s > 0:
                self._sleeper(hold_s)
        finally:
            if button_down:
                try:
                    ok_up = bool(self.backend.send_mouse_button(False))
                except Exception:  # noqa: BLE001
                    ok_up = False

        with self._lock:
            if not button_down or not ok_up:
                return self._finish_audit(
                    action_type=ActionType.CLICK,
                    action_tag=tag,
                    status=ActionStatus.ERROR_INPUT_DISPATCH,
                    detail="SendInput 下发点击失败",
                    scene_snapshot=scene_snapshot,
                    mapped=mapped,
                    client_size=client_size,
                    uipi=uipi,
                )

            self._last_action_ts = now
            self._last_target_ts[tag] = now
            return self._finish_audit(
                action_type=ActionType.CLICK,
                action_tag=tag,
                status=ActionStatus.OK,
                detail="OK",
                scene_snapshot=scene_snapshot,
                mapped=mapped,
                client_size=client_size,
                uipi=uipi,
            )

    def scroll_ref(
        self,
        ref_x: float,
        ref_y: float,
        notches: int,
        *,
        scene_snapshot: Optional[SceneSnapshot],
        action_tag: Optional[str] = None,
        expected_scenes: Optional[FrozenSet[str]] = None,
    ) -> ActionResult:
        """Scroll mouse wheel at a 1920x1080 reference coordinate (positive=up, negative=down)."""
        tag = action_tag or f"scroll:{int(round(ref_x))}x{int(round(ref_y))}"
        delta = int(notches) * WHEEL_DELTA
        with self._lock:
            now = self._clock()
            blocked, reason, uipi = self._check_safety_gates(
                action_type=ActionType.SCROLL,
                action_tag=tag,
                scene_snapshot=scene_snapshot,
                expected_scenes=expected_scenes,
                now=now,
            )
            if blocked is not None:
                return self._finish_audit(
                    action_type=ActionType.SCROLL,
                    action_tag=tag,
                    status=blocked,
                    detail=reason,
                    scene_snapshot=scene_snapshot,
                    scroll_delta=delta,
                    uipi=uipi,
                )

            mapped, geom, map_err = self._map_point_safe(ref_x, ref_y)
            if map_err or mapped is None or geom is None:
                return self._finish_audit(
                    action_type=ActionType.SCROLL,
                    action_tag=tag,
                    status=ActionStatus.BLOCKED_COORD_OUT_OF_RANGE,
                    detail=f"坐标映射失败：{map_err}",
                    scene_snapshot=scene_snapshot,
                    scroll_delta=delta,
                    uipi=uipi,
                )

            client_size = (geom.width, geom.height)
            if self.config.dry_run:
                self._last_action_ts = now
                self._last_target_ts[tag] = now
                return self._finish_audit(
                    action_type=ActionType.SCROLL,
                    action_tag=tag,
                    status=ActionStatus.DRY_RUN,
                    detail="dry_run: 通过全部安全校验，未实际下发滚动",
                    scene_snapshot=scene_snapshot,
                    mapped=mapped,
                    client_size=client_size,
                    scroll_delta=delta,
                    uipi=uipi,
                )

            ok_move = self.backend.send_mouse_move(mapped.sendinput_x, mapped.sendinput_y)
            self._last_sent_cursor = (mapped.screen_x, mapped.screen_y)
            ok_wheel = ok_move and self.backend.send_mouse_wheel(delta)
            if not ok_wheel:
                return self._finish_audit(
                    action_type=ActionType.SCROLL,
                    action_tag=tag,
                    status=ActionStatus.ERROR_INPUT_DISPATCH,
                    detail="SendInput 下发滚动失败",
                    scene_snapshot=scene_snapshot,
                    mapped=mapped,
                    client_size=client_size,
                    scroll_delta=delta,
                    uipi=uipi,
                )

            self._last_action_ts = now
            self._last_target_ts[tag] = now
            return self._finish_audit(
                action_type=ActionType.SCROLL,
                action_tag=tag,
                status=ActionStatus.OK,
                detail="OK",
                scene_snapshot=scene_snapshot,
                mapped=mapped,
                client_size=client_size,
                scroll_delta=delta,
                uipi=uipi,
            )

    def tap_ui_key(
        self,
        vk: int,
        *,
        scene_snapshot: Optional[SceneSnapshot],
        action_tag: Optional[str] = None,
        expected_scenes: Optional[FrozenSet[str]] = None,
    ) -> ActionResult:
        """Tap an allowlisted non-combat UI key (default: ESC / Enter only)."""
        tag = action_tag or f"key:0x{vk:02X}"
        with self._lock:
            now = self._clock()
            if vk not in self.config.allowed_ui_keys:
                return self._finish_audit(
                    action_type=ActionType.KEY_TAP,
                    action_tag=tag,
                    status=ActionStatus.BLOCKED_KEY_NOT_ALLOWED,
                    detail=f"按键 VK=0x{vk:02X} 不在非战斗 UI 按键白名单内",
                    scene_snapshot=scene_snapshot,
                    key_vk=vk,
                )

            blocked, reason, uipi = self._check_safety_gates(
                action_type=ActionType.KEY_TAP,
                action_tag=tag,
                scene_snapshot=scene_snapshot,
                expected_scenes=expected_scenes,
                now=now,
            )
            if blocked is not None:
                return self._finish_audit(
                    action_type=ActionType.KEY_TAP,
                    action_tag=tag,
                    status=blocked,
                    detail=reason,
                    scene_snapshot=scene_snapshot,
                    key_vk=vk,
                    uipi=uipi,
                )

            if self.config.dry_run:
                self._last_action_ts = now
                self._last_target_ts[tag] = now
                return self._finish_audit(
                    action_type=ActionType.KEY_TAP,
                    action_tag=tag,
                    status=ActionStatus.DRY_RUN,
                    detail="dry_run: 通过全部安全校验，未实际下发按键",
                    scene_snapshot=scene_snapshot,
                    key_vk=vk,
                    uipi=uipi,
                )

            ok = self.backend.send_key(vk, True) and self.backend.send_key(vk, False)
            if not ok:
                return self._finish_audit(
                    action_type=ActionType.KEY_TAP,
                    action_tag=tag,
                    status=ActionStatus.ERROR_INPUT_DISPATCH,
                    detail="SendInput 下发按键失败",
                    scene_snapshot=scene_snapshot,
                    key_vk=vk,
                    uipi=uipi,
                )

            self._last_action_ts = now
            self._last_target_ts[tag] = now
            return self._finish_audit(
                action_type=ActionType.KEY_TAP,
                action_tag=tag,
                status=ActionStatus.OK,
                detail="OK",
                scene_snapshot=scene_snapshot,
                key_vk=vk,
                uipi=uipi,
            )
