"""Shared offline regression fixtures, mocks, and synthetic frame helpers.

Zero third-party dependencies beyond Python stdlib (numpy used opportunistically
when installed). Safe to run on Linux CI, macOS, and Windows python-embed
without touching any live game process or Win32 window.
"""

from __future__ import annotations

import hashlib
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# 1. Window Capture & HRGN Leak-Tracking Fakes
# ---------------------------------------------------------------------------

GAME_PROCESS_NAMES = frozenset({"yuanshen.exe", "genshinimpact.exe"})
EXCLUDED_WINDOW_CLASSES = frozenset(
    {
        "chrome_widgetwin_1",
        "mozilla_windowclass",
        "applicationframewindow",
        "msedge",
    }
)
EXCLUDED_TITLE_TOKENS = (
    "chrome",
    "edge",
    "firefox",
    "bilibili",
    "youtube",
    "visual studio code",
    "explorer",
)


@dataclass
class FakeWindow:
    hwnd: int
    title: str
    process_name: str
    class_name: str
    width: int = 2560
    height: int = 1440
    is_visible: bool = True
    is_minimized: bool = False
    is_black_frame: bool = False
    dpi: int = 120


class HandleTracker:
    """Tracks synthetic GDI HRGN / HDC allocations to detect leaks."""

    def __init__(self) -> None:
        self._next_id = 100
        self.live_hrgn: Dict[int, str] = {}
        self.live_hdc: Dict[int, str] = {}
        self.peak_hrgn = 0
        self.total_created_hrgn = 0
        self.total_deleted_hrgn = 0

    def create_round_rect_rgn(self, label: str = "overlay") -> int:
        self._next_id += 1
        handle = self._next_id
        self.live_hrgn[handle] = label
        self.total_created_hrgn += 1
        if len(self.live_hrgn) > self.peak_hrgn:
            self.peak_hrgn = len(self.live_hrgn)
        return handle

    def delete_object(self, handle: int) -> bool:
        if handle in self.live_hrgn:
            del self.live_hrgn[handle]
            self.total_deleted_hrgn += 1
            return True
        return False

    def create_dc(self, label: str = "print_window") -> int:
        self._next_id += 1
        handle = self._next_id
        self.live_hdc[handle] = label
        return handle

    def release_dc(self, handle: int) -> bool:
        return self.live_hdc.pop(handle, None) is not None

    @property
    def leaked_hrgn_count(self) -> int:
        return len(self.live_hrgn)

    @property
    def leaked_hdc_count(self) -> int:
        return len(self.live_hdc)


def select_game_window(windows: Sequence[FakeWindow]) -> Optional[FakeWindow]:
    """Reference HWND selector mirroring BetterGI game-only window lock."""
    for win in windows:
        if not win.is_visible or win.is_minimized:
            continue
        if win.width <= 0 or win.height <= 0:
            continue
        proc = win.process_name.lower()
        cls = win.class_name.lower()
        title = win.title.lower()
        if cls in EXCLUDED_WINDOW_CLASSES:
            continue
        if any(tok in title for tok in EXCLUDED_TITLE_TOKENS):
            continue
        if proc in GAME_PROCESS_NAMES:
            return win
    return None


def make_synthetic_frame(
    width: int,
    height: int,
    *,
    fill: int = 128,
    pattern_seed: int = 0,
) -> List[List[int]]:
    """Create a lightweight 8x9 grayscale proxy grid (or full bytes marker).

    Returns a compact 9x8 (height x width) luminance grid for deterministic
    dhash64 calculation without allocating multi-megabyte buffers inside pure
    unit tests.
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid dimensions: {width}x{height}")
    if fill == 0 and pattern_seed == 0:
        return [[0] * 9 for _ in range(8)]
    grid: List[List[int]] = []
    for r in range(8):
        row: List[int] = []
        for c in range(9):
            val = (fill + (r * 17 + c * 31 + pattern_seed * 53)) % 256
            row.append(val)
        grid.append(row)
    return grid


def is_black_frame(grid_8x9: Sequence[Sequence[int]], threshold: float = 2.0) -> bool:
    """Detect pure-black / PrintWindow occlusion frames by mean luminance."""
    total = 0
    count = 0
    for row in grid_8x9:
        for px in row:
            total += px
            count += 1
    if count == 0:
        return True
    return (total / count) <= threshold


def compute_dhash64(grid_8x9: Sequence[Sequence[int]]) -> int:
    """Compute 64-bit difference hash from an 8x9 grayscale grid."""
    if len(grid_8x9) != 8 or any(len(row) != 9 for row in grid_8x9):
        raise ValueError("compute_dhash64 expects an 8x9 grayscale grid")
    bits = 0
    for r in range(8):
        row = grid_8x9[r]
        for c in range(8):
            bits = (bits << 1) | (1 if row[c] < row[c + 1] else 0)
    return bits


def hamming_distance64(a: int, b: int) -> int:
    return (a ^ b).bit_count()


# ---------------------------------------------------------------------------
# 2. Scene Gate / State Machine Reference Model
# ---------------------------------------------------------------------------

RECOGNIZER_ALLOWLIST: Dict[str, frozenset[str]] = {
    "run_confirm_modal": frozenset({"confirm_modal_ocr", "modal_mask_probe"}),
    "arcana_challenge": frozenset(
        {"arcana_ocr", "arcana_card_ocr", "badge_trial_support_tpl"}
    ),
    "summary": frozenset({"summary_ocr", "summary_stats_ocr"}),
    "stage_card_select": frozenset(
        {
            "stage_card_ocr",
            "stage_card_title_ocr",
            "stage_card_effect_ocr",
            "badge_trial_support_tpl",
        }
    ),
    "team_setup": frozenset(
        {
            "team_setup_header_ocr",
            "opening_cast_onnx",
            "standby_pool_onnx",
            "badge_trial_support_tpl",
        }
    ),
    "difficulty_select": frozenset({"difficulty_header_ocr"}),
    "combat": frozenset(
        {"combat_hud_probe", "combat_energy_hud_tpl", "combat_timer_ocr"}
    ),
    "unknown": frozenset(),
}

STATE_PRIORITY: Dict[str, int] = {
    "run_confirm_modal": 1000,
    "arcana_challenge": 850,
    "summary": 800,
    "stage_card_select": 700,
    "team_setup": 600,
    "difficulty_select": 500,
    "combat": 400,
    "unknown": 0,
}

WEAK_AUX_TOKENS = ("伍配", "队配")
CONFIRM_MODAL_STRONG_TOKENS = ("月谕模式", "卓越模式", "挑战开始后")


@dataclass
class GateDecision:
    active_state: str
    skipped_static: bool
    cleared_overlay: bool
    candidate_state: str
    confirm_streak: int
    dhash64: int


class ReferenceSceneGate:
    """Offline reference implementation matching scene_gate.py invariants."""

    def __init__(
        self,
        *,
        confirm_frames: int = 2,
        hamming_threshold: int = 4,
        max_skip_frames: int = 15,
    ) -> None:
        self.confirm_frames = confirm_frames
        self.hamming_threshold = hamming_threshold
        self.max_skip_frames = max_skip_frames
        self.active_state = "unknown"
        self._pending_state = "unknown"
        self._pending_streak = 0
        self._last_hash: Optional[int] = None
        self._skip_streak = 0
        self.overlay_clear_count = 0
        self.overlay_lines: List[str] = []

    def classify_raw_ocr(self, ocr_texts: Sequence[str], modal_dimmed: bool = False) -> str:
        joined = " ".join(ocr_texts)
        has_strong_modal = any(tok in joined for tok in CONFIRM_MODAL_STRONG_TOKENS)
        has_weak_aux = any(tok in joined for tok in WEAK_AUX_TOKENS)

        # Weak residual tokens like "伍配"/"队配" MUST NEVER trigger alone.
        if has_strong_modal:
            return "run_confirm_modal"
        if "圣牌挑战" in joined:
            return "arcana_challenge"
        if "演出回溯" in joined or "本次演出结算" in joined:
            return "summary"
        if any(tok in joined for tok in ("选择事件", "伙伴事件", "辉彩祝福", "演出选择")):
            return "stage_card_select"
        if any(tok in joined for tok in ("队伍配置", "开幕角色", "特邀角色", "主要对手")):
            return "team_setup"
        if has_weak_aux and not modal_dimmed:
            # Weak aux alone stays unknown to prevent cross-page misrouting.
            return "unknown"
        if has_weak_aux and modal_dimmed:
            # Dimmed modal without strong confirmation text MUST NOT guess state.
            return "unknown"
        if any(tok in joined for tok in ("选择难度", "难度选择")):
            return "difficulty_select"
        if "combat_hud" in joined:
            return "combat"
        return "unknown"

    def evaluate(
        self,
        frame_hash: int,
        ocr_texts: Sequence[str],
        *,
        modal_dimmed: bool = False,
    ) -> GateDecision:
        if (
            self._last_hash is not None
            and hamming_distance64(self._last_hash, frame_hash) <= self.hamming_threshold
            and self._skip_streak < self.max_skip_frames
        ):
            self._skip_streak += 1
            return GateDecision(
                active_state=self.active_state,
                skipped_static=True,
                cleared_overlay=False,
                candidate_state=self.active_state,
                confirm_streak=self._pending_streak,
                dhash64=frame_hash,
            )

        self._last_hash = frame_hash
        self._skip_streak = 0
        candidate = self.classify_raw_ocr(ocr_texts, modal_dimmed=modal_dimmed)

        if candidate == self._pending_state:
            self._pending_streak += 1
        else:
            self._pending_state = candidate
            self._pending_streak = 1

        required = 3 if candidate in ("combat", "unknown") else self.confirm_frames
        cleared = False
        if candidate != self.active_state and self._pending_streak >= required:
            self.active_state = candidate
            self.overlay_lines.clear()
            self.overlay_clear_count += 1
            cleared = True

        return GateDecision(
            active_state=self.active_state,
            skipped_static=False,
            cleared_overlay=cleared,
            candidate_state=candidate,
            confirm_streak=self._pending_streak,
            dhash64=frame_hash,
        )

    def is_recognizer_allowed(self, recognizer_id: str) -> bool:
        return recognizer_id in RECOGNIZER_ALLOWLIST.get(self.active_state, frozenset())

    def assert_recognizer_allowed(self, recognizer_id: str) -> None:
        if not self.is_recognizer_allowed(recognizer_id):
            raise RuntimeError(
                f"Cross-page violation: recognizer '{recognizer_id}' forbidden in state '{self.active_state}'"
            )


# ---------------------------------------------------------------------------
# 3. Resolution & DPI Reference Geometry Helper
# ---------------------------------------------------------------------------

REF_WIDTH = 1920.0
REF_HEIGHT = 1080.0
REF_ASPECT = REF_WIDTH / REF_HEIGHT


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float


def compute_active_16_9_viewport(client_w: int, client_h: int) -> Rect:
    aspect = client_w / client_h
    if math.isclose(aspect, REF_ASPECT, rel_tol=1e-4):
        return Rect(0.0, 0.0, float(client_w), float(client_h))
    if aspect > REF_ASPECT:
        # Ultrawide (e.g. 21:9): pillarbox left/right
        active_w = client_h * REF_ASPECT
        offset_x = (client_w - active_w) / 2.0
        return Rect(offset_x, 0.0, active_w, float(client_h))
    # Taller than 16:9 (e.g. 16:10): letterbox top/bottom
    active_h = client_w / REF_ASPECT
    offset_y = (client_h - active_h) / 2.0
    return Rect(0.0, offset_y, float(client_w), active_h)


def ref_to_client_rect(ref_rect: Rect, client_w: int, client_h: int) -> Rect:
    vp = compute_active_16_9_viewport(client_w, client_h)
    scale = vp.w / REF_WIDTH
    return Rect(
        vp.x + ref_rect.x * scale,
        vp.y + ref_rect.y * scale,
        ref_rect.w * scale,
        ref_rect.h * scale,
    )


def client_to_ref_rect(client_rect: Rect, client_w: int, client_h: int) -> Rect:
    vp = compute_active_16_9_viewport(client_w, client_h)
    scale = vp.w / REF_WIDTH
    return Rect(
        (client_rect.x - vp.x) / scale,
        (client_rect.y - vp.y) / scale,
        client_rect.w / scale,
        client_rect.h / scale,
    )


def logical_to_physical(value: float, dpi_percent: int) -> float:
    if dpi_percent <= 0:
        raise ValueError(f"Invalid DPI percent: {dpi_percent}")
    return value * (dpi_percent / 100.0)


def physical_to_logical(value: float, dpi_percent: int) -> float:
    if dpi_percent <= 0:
        raise ValueError(f"Invalid DPI percent: {dpi_percent}")
    return value / (dpi_percent / 100.0)


def clamp_rect_to_work_area(rect: Rect, work_area: Rect, margin: float = 4.0) -> Rect:
    max_w = max(1.0, work_area.w - 2 * margin)
    max_h = max(1.0, work_area.h - 2 * margin)
    w = min(rect.w, max_w)
    h = min(rect.h, max_h)
    min_x = work_area.x + margin
    min_y = work_area.y + margin
    max_x = work_area.x + work_area.w - margin - w
    max_y = work_area.y + work_area.h - margin - h
    x = min(max(rect.x, min_x), max_x)
    y = min(max(rect.y, min_y), max_y)
    return Rect(x, y, w, h)


# ---------------------------------------------------------------------------
# 4. Performance, RapidOCR Singleton, Dirty-Check UI & F9 Hotkey Fakes
# ---------------------------------------------------------------------------

class RapidOCRSessionRegistry:
    """Guarantees a single RapidOCR ONNX session per process."""

    def __init__(self) -> None:
        self.init_count = 0
        self._instance: Optional[Dict[str, Any]] = None

    def get_session(self) -> Dict[str, Any]:
        if self._instance is None:
            self.init_count += 1
            self._instance = {"id": f"rapidocr-session-{self.init_count}", "calls": 0}
        return self._instance

    def run(self, text_hint: str = "") -> str:
        sess = self.get_session()
        sess["calls"] += 1
        return text_hint


class ReusableFrameBuffer:
    """Pre-allocated bytearray buffer reused across capture ticks."""

    def __init__(self, byte_size: int) -> None:
        self._buf = bytearray(byte_size)
        self.alloc_count = 1
        self._buf_id = id(self._buf)

    def write(self, data: bytes) -> memoryview:
        if len(data) > len(self._buf):
            raise ValueError("Incoming frame exceeds pre-allocated buffer")
        self._buf[: len(data)] = data
        return memoryview(self._buf)[: len(data)]

    @property
    def buffer_identity(self) -> int:
        return self._buf_id


class DirtyCheckedOverlayUI:
    """Simulates Fluent Dark Tk Label rendering with content-digest dirty check."""

    def __init__(self, max_labels: int = 5) -> None:
        self.max_labels = max_labels
        self.label_create_count = 0
        self.label_destroy_count = 0
        self.text_update_count = 0
        self._labels: List[str] = []
        self._last_digest: Optional[str] = None
        # Allocate fixed pool once
        for _ in range(max_labels):
            self.label_create_count += 1
            self._labels.append("")

    def render(self, lines: Sequence[str]) -> bool:
        normalized = tuple(lines[: self.max_labels])
        digest = hashlib.blake2b("\n".join(normalized).encode("utf-8"), digest_size=8).hexdigest()
        if digest == self._last_digest:
            return False  # Dirty check skipped redraw
        self._last_digest = digest
        for idx in range(self.max_labels):
            new_text = normalized[idx] if idx < len(normalized) else ""
            if self._labels[idx] != new_text:
                self._labels[idx] = new_text
                self.text_update_count += 1
        return True


class HotkeyRouter:
    """Enforces single-responsibility F9 binding with zero act-switching conflict."""

    def __init__(self) -> None:
        self.current_act = 1
        self.overlay_expanded = False
        self.scan_triggered = 0
        self.bindings: Dict[str, str] = {
            "F9": "toggle_overlay_expand",
            "F10": "act_next",
            "F11": "act_prev",
        }

    def press(self, key: str) -> str:
        action = self.bindings.get(key)
        if action == "toggle_overlay_expand":
            self.overlay_expanded = not self.overlay_expanded
            return action
        if action == "act_next":
            self.current_act = min(10, self.current_act + 1)
            return action
        if action == "act_prev":
            self.current_act = max(1, self.current_act - 1)
            return action
        return "noop"
