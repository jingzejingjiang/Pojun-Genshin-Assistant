"""Unit tests for v0.2 cross-vendor GPU selector and V2 minimalist overlay state."""

from __future__ import annotations

import unittest

from pojun.core.hardware import select_execution_provider
from pojun.core.plugin import ActionCommand, HudSnapshot
from pojun.overlay_v2 import OverlayV2State, compute_overlay_geometry


class TestV02OverlayAndGpu(unittest.TestCase):
    def test_gpu_provider_selection_nvidia_amd_intel_cpu(self) -> None:
        nv = select_execution_provider("nvidia", ["CUDAExecutionProvider", "CPUExecutionProvider"])
        self.assertEqual(nv.provider, "CUDAExecutionProvider")
        self.assertEqual(nv.recommended_opset, 21)

        amd = select_execution_provider("amd", ["DmlExecutionProvider", "CPUExecutionProvider"])
        self.assertEqual(amd.provider, "DmlExecutionProvider")
        self.assertTrue(amd.requires_global_lock)

        intel = select_execution_provider("intel", ["OpenVINOExecutionProvider", "CPUExecutionProvider"])
        self.assertEqual(intel.provider, "OpenVINOExecutionProvider")
        self.assertTrue(intel.static_shape_required)
        self.assertEqual(intel.provider_options.get("device_type"), "GPU_FP16")

        cpu = select_execution_provider("cpu", ["CUDAExecutionProvider", "CPUExecutionProvider"])
        self.assertEqual(cpu.provider, "CPUExecutionProvider")

    def test_overlay_v2_zero_debug_telemetry_and_collapsible_llm(self) -> None:
        snap = HudSnapshot(
            game_id="genshin_theater",
            scene="combat",
            active_slot=2,
            burst_ready_slots=[1],
            skill_ready=True,
            burst_ready=False,
        )
        cmds = [
            ActionCommand(kind="switch_slot", target="1", reason="切1号位芙宁娜开Q", priority=100),
            ActionCommand(kind="cast_skill", target="那维莱特", reason="那维莱特开E", priority=80),
        ]
        state = OverlayV2State.from_combat(
            snap,
            cmds,
            macro_note="第6幕 BOSS · 留仆人/火神",
            llm_detail="详细推理：先开芙宁娜Q叠层，再切那维莱特E重击。",
            cooldown_secs={3: 4.2},
        )
        self.assertFalse(state.detail_expanded)
        self.assertTrue(state.summary_with_triangle().startswith("▸ "))
        for forbidden in ("1080p", "ms", "FPS", "bitblt"):
            self.assertNotIn(forbidden, state.summary_with_triangle())
        self.assertTrue(state.toggle_detail())
        self.assertTrue(state.summary_with_triangle().startswith("▾ "))
        self.assertFalse(state.toggle_detail())

        by_slot = {b.slot: b for b in state.slot_badges}
        self.assertEqual(by_slot[1].kind, "target")
        self.assertEqual(by_slot[3].label, "4.2s")

    def test_overlay_geometry_scales_1080p_and_720p_below_minimap(self) -> None:
        g1080 = compute_overlay_geometry(1920, 1080)
        g720 = compute_overlay_geometry(1280, 720)
        self.assertGreaterEqual(g1080["left_pill"][1], 120)
        self.assertGreater(g1080["right_strip"][0], 1400)
        self.assertLess(g720["right_strip"][0], g1080["right_strip"][0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
