"""Regression suite 2: Exclusive state-machine routing, anti-flicker & dhash64 skip."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from conftest import (  # noqa: E402
    ReferenceSceneGate,
    compute_dhash64,
    make_synthetic_frame,
)


class TestStateMachineExclusiveRouting(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = ReferenceSceneGate(confirm_frames=2, hamming_threshold=4, max_skip_frames=15)

    def _hash(self, seed: int) -> int:
        return compute_dhash64(make_synthetic_frame(2560, 1440, fill=80, pattern_seed=seed))

    def test_team_setup_strictly_blocks_stage_card_ocr(self) -> None:
        d1 = self.gate.evaluate(self._hash(1), ["队伍配置", "开幕角色"])
        self.assertEqual(d1.active_state, "unknown", "Single frame must not transition")
        d2 = self.gate.evaluate(self._hash(2), ["队伍配置", "开幕角色"])
        self.assertEqual(d2.active_state, "team_setup")
        self.assertTrue(self.gate.is_recognizer_allowed("opening_cast_onnx"))
        self.assertFalse(self.gate.is_recognizer_allowed("stage_card_ocr"))
        with self.assertRaises(RuntimeError):
            self.gate.assert_recognizer_allowed("stage_card_ocr")

    def test_run_confirm_modal_blocks_stage_card_and_onnx(self) -> None:
        self.gate.evaluate(self._hash(10), ["队伍配置", "开幕角色"])
        self.gate.evaluate(self._hash(11), ["队伍配置", "开幕角色"])
        self.assertEqual(self.gate.active_state, "team_setup")

        self.gate.overlay_lines.append("旧页面建议")
        self.gate.evaluate(self._hash(12), ["伍配", "月谕模式", "挑战开始后"])
        d = self.gate.evaluate(self._hash(13), ["伍配", "月谕模式", "挑战开始后"])
        self.assertEqual(d.active_state, "run_confirm_modal")
        self.assertTrue(d.cleared_overlay, "Entering confirm modal must clear stale overlay lines")
        self.assertEqual(self.gate.overlay_lines, [])
        self.assertFalse(self.gate.is_recognizer_allowed("stage_card_ocr"))
        self.assertFalse(self.gate.is_recognizer_allowed("opening_cast_onnx"))
        self.assertTrue(self.gate.is_recognizer_allowed("confirm_modal_ocr"))

    def test_weak_residual_tokens_never_trigger_alone(self) -> None:
        for idx, token in enumerate(("伍配", "队配")):
            with self.subTest(token=token):
                gate = ReferenceSceneGate(confirm_frames=2)
                gate.evaluate(self._hash(20 + idx * 3), [token], modal_dimmed=True)
                d = gate.evaluate(self._hash(21 + idx * 3), [token], modal_dimmed=True)
                self.assertEqual(d.active_state, "unknown")
                self.assertFalse(gate.is_recognizer_allowed("run_confirm_modal"))
                self.assertFalse(gate.is_recognizer_allowed("stage_card_ocr"))

    def test_two_frame_debounce_filters_single_frame_glitches(self) -> None:
        self.gate.evaluate(self._hash(30), ["队伍配置", "开幕角色"])
        self.gate.evaluate(self._hash(31), ["队伍配置", "开幕角色"])
        self.assertEqual(self.gate.active_state, "team_setup")

        # Single-frame glitch claiming stage card selection
        self.gate.evaluate(self._hash(32), ["选择事件", "演出选择"])
        self.assertEqual(self.gate.active_state, "team_setup")

        # Back to team_setup resets streak
        self.gate.evaluate(self._hash(33), ["队伍配置", "开幕角色"])
        self.assertEqual(self.gate.active_state, "team_setup")

    def test_dhash64_static_frame_skip_and_forced_reeval(self) -> None:
        h_static = self._hash(40)
        self.gate.evaluate(h_static, ["选择事件", "演出选择"])
        skipped_count = 0
        forced_reeval = False
        for _ in range(16):
            d = self.gate.evaluate(h_static, ["选择事件", "演出选择"])
            if d.skipped_static:
                skipped_count += 1
            else:
                forced_reeval = True
        self.assertEqual(skipped_count, 15, "Must skip up to max_skip_frames=15 static frames")
        self.assertTrue(forced_reeval, "Frame 16 must force re-evaluation to avoid getting stuck")

    def test_unknown_requires_3_frames_and_clears_overlay(self) -> None:
        self.gate.evaluate(self._hash(50), ["选择事件", "演出选择"])
        self.gate.evaluate(self._hash(51), ["选择事件", "演出选择"])
        self.assertEqual(self.gate.active_state, "stage_card_select")
        self.gate.overlay_lines.append("选卡推荐")

        self.gate.evaluate(self._hash(52), [])
        self.gate.evaluate(self._hash(53), [])
        self.assertEqual(self.gate.active_state, "stage_card_select")

        d3 = self.gate.evaluate(self._hash(54), [])
        self.assertEqual(d3.active_state, "unknown")
        self.assertEqual(self.gate.overlay_lines, [])
        self.assertEqual(len(d3.active_state) > 0, True)


if __name__ == "__main__":
    unittest.main()
