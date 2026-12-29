"""Offline unittest unit tests for overlay_state_bridge.py."""

from __future__ import annotations


import unittest
import sys
from pathlib import Path as _TestPath
_REPO_ROOT = _TestPath(__file__).resolve().parents[1]
for _p in (str(_REPO_ROOT), str(_REPO_ROOT / "pojun" / "pipeline")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from dataclasses import FrozenInstanceError

from overlay_state_bridge import (
    InferencePhase,
    OverlayStateBridge,
    OverlayTheme,
)


class FakeClock:
    def __init__(self, start: float = 10.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class TestOverlayStateBridge(unittest.TestCase):
    def test_initial_snapshot_is_immutable(self) -> None:
        clock = FakeClock()
        bridge = OverlayStateBridge(clock=clock.now)
        snap = bridge.consume_if_dirty()
        assert snap is not None
        assert snap.theme == OverlayTheme.GENSHIN_GOLD
        assert snap.revision == 1

        # Frozen dataclass guarantees renderer cannot mutate shared state
        with self.assertRaises(FrozenInstanceError):
            snap.theme = OverlayTheme.FROSTED_MINIMAL  # type: ignore[misc]

        # Second consume without any change returns None (skip repaint)
        assert bridge.consume_if_dirty() is None


    def test_dual_layer_isolation_and_global_plan_dedup(self) -> None:
        clock = FakeClock()
        bridge = OverlayStateBridge(max_display_lines=5, clock=clock.now)
        initial = bridge.consume_if_dirty()
        assert initial is not None

        # Push foreground display + background global_plan (long text)
        s1 = bridge.apply_session_output(
            display={
                "title": "第 1 幕 · 选人建议",
                "lines": [
                    "行1",
                    "行2",
                    "行3",
                    "行4",
                    "行5",
                    "行6-应被截断",
                ],
                "scene_label": "选人界面",
                "act_label": "Act 1",
            },
            global_plan={"acts": [1, 2, 3, 4], "note": "background-only"},
        )
        assert s1.display.lines == ("行1", "行2", "行3", "行4", "行5")
        assert s1.has_global_plan is True
        assert s1.global_plan_version == 1
        assert "global_plan" not in s1.to_render_dict()
        assert bridge.get_global_plan() == {"acts": [1, 2, 3, 4], "note": "background-only"}
        assert bridge.consume_if_dirty() is not None

        # Updating ONLY global_plan while collapsed MUST NOT mark foreground dirty
        s2 = bridge.apply_session_output(global_plan={"acts": [1, 2, 3, 4, 5]})
        assert s2.revision == s1.revision
        assert bridge.consume_if_dirty() is None

        # Expanding panel exposes plan update -> marks dirty
        s3 = bridge.set_expanded(True)
        assert s3.expanded is True
        assert s3.revision == s1.revision + 1
        assert bridge.consume_if_dirty() is not None

        # Updating global_plan while expanded DOES mark dirty
        s4 = bridge.apply_session_output(global_plan={"acts": [1, 2, 3, 4, 5, 6]})
        assert s4.global_plan_version == 3
        assert s4.revision == s3.revision + 1
        assert bridge.consume_if_dirty() is not None


    def test_identical_display_update_does_not_repaint(self) -> None:
        bridge = OverlayStateBridge()
        bridge.apply_session_output(display={"title": "开幕", "lines": ["A", "B"]})
        first = bridge.consume_if_dirty()
        assert first is not None

        same = bridge.apply_session_output(display={"title": "开幕", "lines": ["A", "B"]})
        assert same.dirty_signature == first.dirty_signature
        assert same.revision == first.revision
        assert bridge.consume_if_dirty() is None


    def test_inference_progress_quantization_and_real_error(self) -> None:
        clock = FakeClock()
        bridge = OverlayStateBridge(progress_quantum_s=0.1, clock=clock.now)
        bridge.consume_if_dirty()

        s_start = bridge.start_inference()
        assert s_start.inference.phase == InferencePhase.RUNNING
        assert s_start.inference.label == "AI 推理中 0.0s…"
        assert bridge.consume_if_dirty() is not None

        # Advance 0.03s (< 0.1s quantum): no repaint
        clock.advance(0.03)
        s_same = bridge.snapshot()
        assert s_same.inference.label == "AI 推理中 0.0s…"
        assert bridge.consume_if_dirty() is None

        # Advance to 1.24s -> quantized label becomes "AI 推理中 1.2s…"
        clock.advance(1.21)
        s_tick = bridge.snapshot()
        assert s_tick.inference.label == "AI 推理中 1.2s…"
        assert bridge.consume_if_dirty() is not None

        # Failure surfaces real error verbatim (no local-fallback substitution)
        s_err = bridge.fail_inference("DeepSeek API HTTP 503: Service Unavailable")
        assert s_err.inference.phase == InferencePhase.ERROR
        assert s_err.inference.error_message == "DeepSeek API HTTP 503: Service Unavailable"
        assert "fallback" not in s_err.inference.error_message.lower()
        assert bridge.consume_if_dirty() is not None

        # Finish clears error & resets to READY
        s_ok = bridge.finish_inference()
        assert s_ok.inference.phase == InferencePhase.READY
        assert s_ok.inference.error_message == ""
        assert bridge.consume_if_dirty() is not None


    def test_theme_a_b_toggle_and_navigator_status(self) -> None:
        bridge = OverlayStateBridge(initial_theme=OverlayTheme.FROSTED_MINIMAL)
        s0 = bridge.consume_if_dirty()
        assert s0 is not None
        assert s0.theme == OverlayTheme.FROSTED_MINIMAL

        s1 = bridge.toggle_theme()
        assert s1.theme == OverlayTheme.GENSHIN_GOLD
        assert bridge.consume_if_dirty() is not None

        # Setting same theme does not trigger repaint
        s1_dup = bridge.set_theme("genshin_gold")
        assert s1_dup.revision == s1.revision
        assert bridge.consume_if_dirty() is None

        # Updating invalid theme raises ValueError
        with self.assertRaises(ValueError):
            bridge.set_theme("unknown_theme")

        # Navigator status updates trigger dirty repaint when changed
        s2 = bridge.set_navigator_status(
            state="STOPPED_UIPI_BLOCKED",
            reason="UIPI 权限拦截：请以管理员身份重启助手",
            dry_run=True,
        )
        assert s2.nav_state == "STOPPED_UIPI_BLOCKED"
        assert "UIPI" in s2.nav_reason
        assert s2.dry_run is True
        assert bridge.consume_if_dirty() is not None
        assert bridge.consume_if_dirty() is None


if __name__ == "__main__":
    unittest.main()
