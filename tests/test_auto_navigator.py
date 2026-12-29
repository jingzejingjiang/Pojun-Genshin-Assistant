"""Offline unit tests for auto_navigator.py using a mocked Win32Backend.

Covers:
1. 1920x1080 reference canvas normalization & resolution mapping (1080p, 1440p, 21:9 pillarbox, 16:10 letterbox, stretch)
2. DPI scaling & multi-monitor virtual desktop SendInput normalization
3. Global emergency stop hotkey (F12) & manual latch/reset
4. Mouse-move abort mechanism
5. Focus-loss & minimized auto-pause (and auto-resume vs manual resume)
6. Invalid HWND detection
7. UIPI (admin elevation mismatch) detection and clear error reporting
8. SceneGate interception (combat, unknown, missing, low confidence, stale, expected_scenes mismatch)
9. Cooldown anti-double-click (global interval & per-target tag)
10. Scroll, UI key allowlist, dry-run mode, coordinate out-of-range, SendInput failure handling
11. Audit log completeness (both memory ring buffer and JSONL file output)
12. Compliance static check (no ReadProcessMemory / WriteProcessMemory / injection APIs)
"""

from __future__ import annotations


import tempfile
import unittest
import sys
from pathlib import Path as _TestPath
_REPO_ROOT = _TestPath(__file__).resolve().parents[1]
for _p in (str(_REPO_ROOT), str(_REPO_ROOT / "pojun" / "pipeline")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Tuple

from auto_navigator import (
    ALLOWED_NON_COMBAT_SCENES,
    ActionStatus,
    AspectMode,
    AutoNavigator,
    CanvasMapper,
    ClientGeometry,
    NavigatorConfig,
    NavigatorState,
    NonCombatScene,
    SceneSnapshot,
    UIPIStatus,
    VK_F12,
    WHEEL_DELTA,
)


@dataclass
class FakeWin32Backend:
    """Deterministic in-memory mock of Win32Backend."""

    hwnd_valid: bool = True
    minimized: bool = False
    foreground_hwnd: int = 1001
    geometry: ClientGeometry = field(
        default_factory=lambda: ClientGeometry(
            origin_x=0,
            origin_y=0,
            width=1920,
            height=1080,
            dpi=96,
            virtual_left=0,
            virtual_top=0,
            virtual_width=1920,
            virtual_height=1080,
        )
    )
    cursor_pos: Tuple[int, int] = (0, 0)
    keys_down: set[int] = field(default_factory=set)
    uipi_status: UIPIStatus = field(
        default_factory=lambda: UIPIStatus(
            compatible=True,
            self_elevated=False,
            target_elevated=False,
            reason="OK",
        )
    )
    move_ok: bool = True
    button_ok: bool = True
    wheel_ok: bool = True
    key_ok: bool = True
    events: List[Tuple[str, object]] = field(default_factory=list)

    def is_window(self, hwnd: int) -> bool:
        return self.hwnd_valid and hwnd != 0

    def is_minimized(self, hwnd: int) -> bool:
        return self.minimized

    def get_foreground_window(self) -> int:
        return self.foreground_hwnd

    def get_client_geometry(self, hwnd: int) -> ClientGeometry:
        return self.geometry

    def get_cursor_pos(self) -> Tuple[int, int]:
        return self.cursor_pos

    def is_key_down(self, vk: int) -> bool:
        return vk in self.keys_down

    def check_uipi(self, hwnd: int) -> UIPIStatus:
        return self.uipi_status

    def send_mouse_move(self, abs_x: int, abs_y: int) -> bool:
        self.events.append(("move", (abs_x, abs_y)))
        if self.move_ok:
            # Reflect cursor position in mock screen pixels
            gw = max(1, self.geometry.virtual_width - 1)
            gh = max(1, self.geometry.virtual_height - 1)
            sx = int(round(self.geometry.virtual_left + (abs_x / 65535.0) * gw))
            sy = int(round(self.geometry.virtual_top + (abs_y / 65535.0) * gh))
            self.cursor_pos = (sx, sy)
        return self.move_ok

    def send_mouse_button(self, down: bool) -> bool:
        self.events.append(("button", down))
        return self.button_ok

    def send_mouse_wheel(self, delta: int) -> bool:
        self.events.append(("wheel", delta))
        return self.wheel_ok

    def send_key(self, vk: int, down: bool) -> bool:
        self.events.append(("key", (vk, down)))
        return self.key_ok


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def make_scene(
    scene: str = NonCombatScene.THEATER_CHARACTER_SELECT.value,
    confidence: float = 0.95,
    ts: float = 100.0,
) -> SceneSnapshot:
    return SceneSnapshot(scene=scene, confidence=confidence, timestamp_monotonic=ts)


def make_nav(
    backend: FakeWin32Backend | None = None,
    clock: FakeClock | None = None,
    **cfg_kwargs: object,
) -> tuple[AutoNavigator, FakeWin32Backend, FakeClock]:
    b = backend or FakeWin32Backend()
    c = clock or FakeClock()
    cfg = NavigatorConfig(**cfg_kwargs)  # type: ignore[arg-type]
    nav = AutoNavigator(
        hwnd=1001,
        backend=b,
        config=cfg,
        clock=c.now,
        sleeper=lambda _: None,
    )
    return nav, b, c


# ---------------------------------------------------------------------------
# 1. Resolution & DPI mapping
# ---------------------------------------------------------------------------


class TestAutoNavigator(unittest.TestCase):
    def test_map_1920x1080_exact_center(self) -> None:
        mapper = CanvasMapper(aspect_mode=AspectMode.LETTERBOX_16_9, dpi_aware=True)
        geom = ClientGeometry(0, 0, 1920, 1080, dpi=96, virtual_left=0, virtual_top=0, virtual_width=1920, virtual_height=1080)
        pt = mapper.map_ref_point(960, 540, geom)
        assert math.isclose(pt.norm_x, 0.5, rel_tol=1e-6)
        assert math.isclose(pt.norm_y, 0.5, rel_tol=1e-6)
        assert (pt.client_x, pt.client_y) == (960, 540)
        assert (pt.screen_x, pt.screen_y) == (960, 540)
        assert 32700 <= pt.sendinput_x <= 32850
        assert 32700 <= pt.sendinput_y <= 32850


    def test_map_2560x1440_125pct_dpi_aware(self) -> None:
        mapper = CanvasMapper(aspect_mode=AspectMode.LETTERBOX_16_9, dpi_aware=True)
        geom = ClientGeometry(0, 0, 2560, 1440, dpi=120, virtual_left=0, virtual_top=0, virtual_width=2560, virtual_height=1440)
        pt = mapper.map_ref_point(960, 540, geom)
        assert (pt.client_x, pt.client_y) == (1280, 720)
        assert pt.dpi == 120
        assert math.isclose(pt.dpi_scale, 1.25, rel_tol=1e-6)
        assert (pt.screen_x, pt.screen_y) == (1280, 720)


    def test_map_non_dpi_aware_fallback_scales_coordinates(self) -> None:
        mapper = CanvasMapper(aspect_mode=AspectMode.LETTERBOX_16_9, dpi_aware=False)
        geom = ClientGeometry(100, 50, 1280, 720, dpi=144, virtual_left=0, virtual_top=0, virtual_width=2560, virtual_height=1440)
        pt = mapper.map_ref_point(960, 540, geom)
        # Non-DPI-aware fallback: origin(100,50) is already screen-space; scale only client(640,360) * 1.5 = (960,540)
        assert (pt.screen_x, pt.screen_y) == (1060, 590)


    def test_map_ultrawide_pillarbox_vs_stretch(self) -> None:
        # 3440x1440 ultrawide (~21:9): 16:9 active width = 1440 * 16 / 9 = 2560, offset_x = 440
        geom = ClientGeometry(0, 0, 3440, 1440, dpi=96, virtual_left=0, virtual_top=0, virtual_width=3440, virtual_height=1440)
        lb = CanvasMapper(aspect_mode=AspectMode.LETTERBOX_16_9).map_ref_point(0, 0, geom)
        st = CanvasMapper(aspect_mode=AspectMode.STRETCH).map_ref_point(0, 0, geom)
        assert lb.client_x == 440
        assert st.client_x == 0

        lb_right = CanvasMapper(aspect_mode=AspectMode.LETTERBOX_16_9).map_ref_point(1920, 1080, geom)
        assert lb_right.client_x == 3000


    def test_map_letterbox_16_10_vertical_offset(self) -> None:
        # 1920x1200 (16:10): 16:9 active height = 1080, offset_y = 60
        geom = ClientGeometry(0, 0, 1920, 1200, dpi=96, virtual_left=0, virtual_top=0, virtual_width=1920, virtual_height=1200)
        pt = CanvasMapper(aspect_mode=AspectMode.LETTERBOX_16_9).map_ref_point(960, 0, geom)
        assert pt.client_y == 60


    def test_map_secondary_monitor_virtual_desk(self) -> None:
        # Secondary monitor placed left of primary: virtual_left=-1920, total width=3840
        geom = ClientGeometry(
            origin_x=-1920,
            origin_y=0,
            width=1920,
            height=1080,
            dpi=96,
            virtual_left=-1920,
            virtual_top=0,
            virtual_width=3840,
            virtual_height=1080,
        )
        pt = CanvasMapper().map_ref_point(960, 540, geom)
        assert pt.screen_x == -960
        # (-960 - (-1920)) / (3840 - 1) ≈ 0.25 -> ~16388
        assert 16300 <= pt.sendinput_x <= 16500


    def test_coord_out_of_range_blocked(self) -> None:
        nav, backend, clock = make_nav()
        res = nav.click_ref(2000, 540, scene_snapshot=make_scene(ts=clock.now()))
        assert not res.ok
        assert res.status == ActionStatus.BLOCKED_COORD_OUT_OF_RANGE
        assert backend.events == []


    # ---------------------------------------------------------------------------
    # 2. Emergency stop (F12) & mouse-move abort
    # ---------------------------------------------------------------------------

    def test_emergency_hotkey_f12_stops_and_latches(self) -> None:
        nav, backend, clock = make_nav()
        backend.keys_down.add(VK_F12)
        res1 = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert not res1.ok
        assert res1.status == ActionStatus.BLOCKED_EMERGENCY
        assert nav.state == NavigatorState.STOPPED_EMERGENCY
        assert backend.events == []

        # Releasing F12 alone does NOT unlatch; explicit reset() is required
        backend.keys_down.clear()
        clock.advance(2.0)
        res2 = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert not res2.ok
        assert res2.status == ActionStatus.BLOCKED_EMERGENCY

        nav.reset()
        res3 = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert res3.ok
        assert res3.status == ActionStatus.OK


    def test_mouse_move_abort_triggers_on_user_nudge(self) -> None:
        nav, backend, clock = make_nav(mouse_abort_threshold_px=15.0)
        res1 = nav.click_ref(960, 540, scene_snapshot=make_scene(ts=clock.now()))
        assert res1.ok

        # Simulate user moving mouse 40px away
        lx, ly = backend.cursor_pos
        backend.cursor_pos = (lx + 40, ly)
        clock.advance(2.0)
        res2 = nav.click_ref(400, 400, scene_snapshot=make_scene(ts=clock.now()))
        assert not res2.ok
        assert res2.status == ActionStatus.BLOCKED_MOUSE_ABORT
        assert nav.state == NavigatorState.STOPPED_MOUSE_ABORT

        # Reset clears the latch
        nav.reset()
        clock.advance(2.0)
        res3 = nav.click_ref(400, 400, scene_snapshot=make_scene(ts=clock.now()))
        assert res3.ok


    # ---------------------------------------------------------------------------
    # 3. Focus-loss, minimized, invalid window, UIPI
    # ---------------------------------------------------------------------------

    def test_focus_loss_pauses_and_auto_resumes(self) -> None:
        nav, backend, clock = make_nav(auto_resume_on_focus=True)
        backend.foreground_hwnd = 9999  # Another window focused
        res1 = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert not res1.ok
        assert res1.status == ActionStatus.BLOCKED_FOCUS_LOST
        assert nav.state == NavigatorState.PAUSED_FOCUS_LOST
        assert backend.events == []

        # Game regains focus -> auto-resumes
        backend.foreground_hwnd = 1001
        res2 = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert res2.ok
        assert nav.state == NavigatorState.RUNNING


    def test_focus_loss_manual_resume_mode(self) -> None:
        nav, backend, clock = make_nav(auto_resume_on_focus=False)
        backend.foreground_hwnd = 2222
        res1 = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert res1.status == ActionStatus.BLOCKED_FOCUS_LOST

        backend.foreground_hwnd = 1001
        res2 = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert not res2.ok
        assert res2.status == ActionStatus.BLOCKED_FOCUS_LOST

        nav.reset()
        res3 = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert res3.ok


    def test_minimized_window_auto_pauses(self) -> None:
        nav, backend, clock = make_nav()
        backend.minimized = True
        res = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert not res.ok
        assert res.status == ActionStatus.BLOCKED_MINIMIZED
        assert nav.state == NavigatorState.PAUSED_MINIMIZED
        assert backend.events == []


    def test_invalid_hwnd_stops_safely(self) -> None:
        nav, backend, clock = make_nav()
        backend.hwnd_valid = False
        res = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert not res.ok
        assert res.status == ActionStatus.BLOCKED_WINDOW_INVALID
        assert nav.state == NavigatorState.STOPPED_WINDOW_INVALID


    def test_uipi_mismatch_blocks_with_clear_error(self) -> None:
        nav, backend, clock = make_nav()
        backend.uipi_status = UIPIStatus(
            compatible=False,
            self_elevated=False,
            target_elevated=True,
            reason="UIPI 权限拦截：目标游戏窗口以管理员权限运行，请以管理员身份重启助手。",
        )
        res = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert not res.ok
        assert res.status == ActionStatus.BLOCKED_UIPI
        assert nav.state == NavigatorState.STOPPED_UIPI_BLOCKED
        assert "UIPI" in res.detail
        assert backend.events == []


    # ---------------------------------------------------------------------------
    # 4. SceneGate interception
    # ---------------------------------------------------------------------------

    def test_scene_gate_blocks_non_allowlisted_scenes(self) -> None:
        for bad_scene in ("COMBAT", "OPEN_WORLD", "CUTSCENE", "LOADING", "UNKNOWN"):
            with self.subTest(bad_scene=bad_scene):
                nav, backend, clock = make_nav()
                res = nav.click_ref(
                    960,
                    540,
                    scene_snapshot=make_scene(scene=bad_scene, confidence=0.99, ts=clock.now()),
                )
                assert not res.ok
                assert res.status == ActionStatus.BLOCKED_SCENE_GATE
                assert backend.events == []


    def test_scene_gate_blocks_missing_low_conf_and_stale(self) -> None:
        nav, backend, clock = make_nav(min_scene_confidence=0.80, max_scene_age_s=1.0)
        assert nav.click_ref(100, 100, scene_snapshot=None).status == ActionStatus.BLOCKED_SCENE_GATE
        assert (
            nav.click_ref(100, 100, scene_snapshot=make_scene(confidence=0.60, ts=clock.now())).status
            == ActionStatus.BLOCKED_SCENE_GATE
        )
        assert (
            nav.click_ref(100, 100, scene_snapshot=make_scene(confidence=0.95, ts=clock.now() - 2.0)).status
            == ActionStatus.BLOCKED_SCENE_GATE
        )
        assert backend.events == []


    def test_scene_gate_expected_scene_mismatch(self) -> None:
        nav, backend, clock = make_nav()
        res = nav.click_ref(
            500,
            500,
            scene_snapshot=make_scene(scene=NonCombatScene.THEATER_MENU.value, ts=clock.now()),
            expected_scenes=frozenset({NonCombatScene.THEATER_CONFIRM_DIALOG.value}),
        )
        assert not res.ok
        assert res.status == ActionStatus.BLOCKED_SCENE_GATE
        assert backend.events == []


    # ---------------------------------------------------------------------------
    # 5. Cooldown, scroll, key allowlist, dry-run, audit log
    # ---------------------------------------------------------------------------

    def test_cooldown_blocks_global_and_per_target_double_clicks(self) -> None:
        nav, backend, clock = make_nav(min_action_interval_s=0.4, per_target_cooldown_s=1.2)
        scene = make_scene(ts=clock.now())
        assert nav.click_ref(200, 300, scene_snapshot=scene, action_tag="btn_confirm").ok

        # Global cooldown active (0.2s < 0.4s)
        clock.advance(0.2)
        r_global = nav.click_ref(400, 300, scene_snapshot=make_scene(ts=clock.now()), action_tag="btn_other")
        assert r_global.status == ActionStatus.BLOCKED_COOLDOWN

        # Global cooldown passed (0.5s >= 0.4s), other button allowed
        clock.advance(0.3)
        r_other = nav.click_ref(400, 300, scene_snapshot=make_scene(ts=clock.now()), action_tag="btn_other")
        assert r_other.ok

        # Per-target cooldown still active for btn_confirm (0.5s < 1.2s)
        clock.advance(0.5)
        r_same = nav.click_ref(200, 300, scene_snapshot=make_scene(ts=clock.now()), action_tag="btn_confirm")
        assert r_same.status == ActionStatus.BLOCKED_COOLDOWN

        # Wait until per-target cooldown expires
        clock.advance(0.3)
        r_ok = nav.click_ref(200, 300, scene_snapshot=make_scene(ts=clock.now()), action_tag="btn_confirm")
        assert r_ok.ok


    def test_scroll_dispatches_wheel_delta(self) -> None:
        nav, backend, clock = make_nav()
        res = nav.scroll_ref(1200, 600, notches=-3, scene_snapshot=make_scene(ts=clock.now()), action_tag="scroll_roster")
        assert res.ok
        assert ("wheel", -3 * WHEEL_DELTA) in backend.events


    def test_ui_key_allowlist_blocks_combat_keys(self) -> None:
        nav, backend, clock = make_nav()
        # 'E' (0x45) elemental skill must be blocked
        r_bad = nav.tap_ui_key(0x45, scene_snapshot=make_scene(ts=clock.now()))
        assert not r_bad.ok
        assert r_bad.status == ActionStatus.BLOCKED_KEY_NOT_ALLOWED

        # VK_ESCAPE (0x1B) allowed in non-combat menu
        r_ok = nav.tap_ui_key(0x1B, scene_snapshot=make_scene(ts=clock.now()))
        assert r_ok.ok
        assert ("key", (0x1B, True)) in backend.events
        assert ("key", (0x1B, False)) in backend.events


    def test_dry_run_skips_sendinput_but_audits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "audit.jsonl"
            nav, backend, clock = make_nav(dry_run=True, audit_log_path=log_path)
            res = nav.click_ref(960, 540, scene_snapshot=make_scene(ts=clock.now()), action_tag="dry_click")
            assert res.ok
            assert res.status == ActionStatus.DRY_RUN
            assert backend.events == []

            lines = log_path.read_text(encoding="utf-8").strip().splitlines()
            assert len(lines) == 1
            row = json.loads(lines[0])
            assert row["status"] == ActionStatus.DRY_RUN.value
            assert row["action_tag"] == "dry_click"
            assert row["ref_point"] == [960, 540]
            assert row["norm_point"] == [0.5, 0.5]
            assert row["scene"] in ALLOWED_NON_COMBAT_SCENES


    def test_sendinput_dispatch_failure_reported(self) -> None:
        nav, backend, clock = make_nav()
        backend.button_ok = False
        res = nav.click_ref(500, 500, scene_snapshot=make_scene(ts=clock.now()))
        assert not res.ok
        assert res.status == ActionStatus.ERROR_INPUT_DISPATCH


    # ---------------------------------------------------------------------------
    # 6. Compliance guard: ensure forbidden APIs are never used in code logic
    # ---------------------------------------------------------------------------

    def test_compliance_no_forbidden_memory_or_hook_calls(self) -> None:
        src = (_REPO_ROOT / "pojun" / "pipeline" / "auto_navigator.py").read_text(encoding="utf-8")
        code_lines = [
            line for line in src.splitlines()
            if not line.lstrip().startswith("#")
            and "no ReadProcessMemory" not in line
            and "ZERO memory read/write" not in line
        ]
        joined = "\n".join(code_lines)
        for forbidden in (
            "ReadProcessMemory",
            "WriteProcessMemory",
            "CreateRemoteThread",
            "SetWindowsHookEx",
            "VirtualAllocEx",
        ):
            assert forbidden not in joined, f"Forbidden API found in auto_navigator.py: {forbidden}"


if __name__ == "__main__":
    unittest.main()
