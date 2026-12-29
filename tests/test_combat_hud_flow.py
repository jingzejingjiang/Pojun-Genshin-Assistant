from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.games.genshin_theater.hud_theme import build_genshin_hud_view_model
from pojun.overlay_layered import LayeredHudRenderer, OverlayState


class TestCombatHudFlow(unittest.TestCase):
    def test_combat_status_and_progress_fit_minimum_size(self) -> None:
        state = OverlayState(
            in_combat=True, source_tag="在线规划", squad_line="甲、乙、丙、丁",
            summary_line="在线 · 2轮 3/12 · 那维莱特 · 重击 剩余 3.5 秒",
            keycap_steps=[("3", "E"), ("2", "重击"), ("1", "切人")], active_step_idx=1,
        )
        state.automation_status = "自动中 · F8 停"
        state.combat_progress_text = "击败 1/4 · 挑战剩 26秒 · 敌血 46%/81%"
        vm = build_genshin_hud_view_model(state, status_text="在线规划", inferring=True)
        self.assertFalse(vm.inferring)
        self.assertEqual(vm.status_tone, "ok")
        self.assertEqual(vm.headline, state.combat_progress_text)
        renderer = LayeredHudRenderer(360, 150)
        with patch.object(ImageDraw.ImageDraw, "text", autospec=True) as draw:
            renderer.render_view_model(vm)
        rows = [call.args[2] for call in draw.call_args_list]
        self.assertIn("自动中 · F8 停", rows)
        self.assertTrue(any("重击" in s and "3.5 秒" in s and "2轮" in s for s in rows))
        self.assertTrue(any("击败 1/4" in s and "26秒" in s for s in rows))
        self.assertIn("2  重击", rows)
        self.assertIn("切 1", rows)
        self.assertNotIn("3  E", rows)
        self.assertFalse(any("发图" in s for s in rows))

    def test_stopped_automation_without_rotation(self) -> None:
        state = OverlayState(in_combat=True, summary_line="等待确认当前出战角色")
        state.automation_status = "自动已停 · 等待确认"
        state.combat_progress_text = "击败 0/0"
        vm = build_genshin_hud_view_model(state)
        self.assertEqual(vm.status_tone, "warn")
        self.assertEqual(vm.status_text, state.automation_status)
        self.assertEqual(LayeredHudRenderer(360, 150).render_view_model(vm).size, (360, 150))

    def test_keycaps_are_visible_when_rotation_is_absent(self) -> None:
        state = OverlayState(
            in_combat=True,
            squad_line="甲、乙、丙、丁",
            summary_line="先手开E",
            llm_detail="随后切换爆发",
            keycap_steps=[("2", "E"), ("3", "Q")],
            active_step_idx=1,
        )
        vm = build_genshin_hud_view_model(state)
        self.assertEqual([step.name for step in vm.steps], ["2", "3"])
        self.assertEqual([step.action for step in vm.steps], ["E", "Q"])
        self.assertEqual(vm.active_step_idx, 1)
        self.assertEqual(len(vm.groups), 1)
        self.assertEqual(vm.groups[0].label, "当前队伍")
        self.assertNotIn("留 2", vm.groups[0].label)
        self.assertIn("随后切换爆发", vm.summary_line)

    def test_rotation_steps_take_precedence_and_render_in_combat(self) -> None:
        state = OverlayState(
            in_combat=True,
            squad_line="甲、乙、丙、丁、戊、己",
            summary_line="破盾后接Q",
            rotation_steps=[
                {"name": "2 名字", "action": "E", "element": "", "burst_ready": False},
                {"name": "3 名字", "action": "Q", "element": "", "burst_ready": False},
            ],
            keycap_steps=[("9", "X")],
            active_step_idx=1,
        )
        vm = build_genshin_hud_view_model(state)
        self.assertEqual([step.name for step in vm.steps], ["2 名字", "3 名字"])
        self.assertEqual(vm.active_step_idx, 1)
        self.assertIsInstance(LayeredHudRenderer(548, 196).render_view_model(vm), Image.Image)

    def test_non_combat_labels_remain_unchanged(self) -> None:
        vm = build_genshin_hud_view_model(OverlayState(squad_line="甲、乙、丙、丁、戊、己"))
        self.assertEqual([group.label for group in vm.groups], ["先上 4", "留 2"])


if __name__ == "__main__":
    unittest.main()
