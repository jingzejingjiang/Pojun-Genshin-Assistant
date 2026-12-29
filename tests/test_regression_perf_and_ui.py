"""Regression suite 4: Performance/CPU/memory budgets, dirty-check UI & F9 hotkey."""

from __future__ import annotations

import pathlib
import sys
import time
import tracemalloc
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from conftest import (  # noqa: E402
    DirtyCheckedOverlayUI,
    HotkeyRouter,
    RapidOCRSessionRegistry,
    ReusableFrameBuffer,
    compute_dhash64,
    make_synthetic_frame,
)


class TestPerformanceBudgetsAndUI(unittest.TestCase):
    def test_single_rapidocr_session_reused_across_ticks(self) -> None:
        registry = RapidOCRSessionRegistry()
        for i in range(100):
            _ = registry.run(f"tick-{i}")
        self.assertEqual(registry.init_count, 1, "RapidOCR ONNX session must initialize only once")
        self.assertEqual(registry.get_session()["calls"], 100)

    def test_frame_buffer_reused_without_reallocation(self) -> None:
        # Simulated 2560x1440 cropped ROI payload
        payload = bytes(1024 * 64)
        fb = ReusableFrameBuffer(len(payload))
        initial_id = fb.buffer_identity
        for _ in range(200):
            view = fb.write(payload)
            self.assertEqual(len(view), len(payload))
        self.assertEqual(fb.alloc_count, 1)
        self.assertEqual(fb.buffer_identity, initial_id)

    def test_dirty_check_ui_never_recreates_tk_labels(self) -> None:
        ui = DirtyCheckedOverlayUI(max_labels=5)
        self.assertEqual(ui.label_create_count, 5)
        self.assertEqual(ui.label_destroy_count, 0)

        lines_v1 = ["开幕角色: 1..6 识别中", "状态: 队伍配置", "建议: 保持当前编队", "延迟: 18ms"]
        self.assertTrue(ui.render(lines_v1))
        updates_after_first = ui.text_update_count

        # 50 identical ticks must perform ZERO redraws and ZERO Label recreations
        for _ in range(50):
            self.assertFalse(ui.render(lines_v1))

        self.assertEqual(ui.text_update_count, updates_after_first)
        self.assertEqual(ui.label_create_count, 5, "Must reuse fixed Tk Label pool")
        self.assertEqual(ui.label_destroy_count, 0)

    def test_f9_single_responsibility_no_act_conflict(self) -> None:
        router = HotkeyRouter()
        self.assertEqual(router.current_act, 1)
        self.assertFalse(router.overlay_expanded)

        action1 = router.press("F9")
        self.assertEqual(action1, "toggle_overlay_expand")
        self.assertTrue(router.overlay_expanded)
        self.assertEqual(router.current_act, 1, "F9 must NEVER advance or change current act")

        action2 = router.press("F9")
        self.assertEqual(action2, "toggle_overlay_expand")
        self.assertFalse(router.overlay_expanded)
        self.assertEqual(router.current_act, 1)

        # Act navigation lives exclusively on F10/F11
        self.assertEqual(router.press("F10"), "act_next")
        self.assertEqual(router.current_act, 2)
        self.assertEqual(router.press("F11"), "act_prev")
        self.assertEqual(router.current_act, 1)

    def test_dhash64_pipeline_latency_and_memory_budget(self) -> None:
        grid = make_synthetic_frame(2560, 1440, fill=100, pattern_seed=7)
        tracemalloc.start()
        t0 = time.perf_counter()
        iterations = 1000
        for _ in range(iterations):
            _ = compute_dhash64(grid)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        _curr, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        avg_ms = elapsed_ms / iterations
        self.assertLess(avg_ms, 0.5, f"dhash64 avg latency too high: {avg_ms:.4f} ms")
        self.assertLess(peak_bytes, 2 * 1024 * 1024, f"Unexpected allocation spike: {peak_bytes} B")


if __name__ == "__main__":
    unittest.main()
