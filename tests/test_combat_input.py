"""Synthetic input only. Never access the real desktop or keyboard."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater import combat_input
from pojun.games.genshin_theater.combat_coach import CombatCoach


class CombatInputTest(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.foreground = True
        self.down = False
        self.calls = []

        def peek(key):
            self.calls.append(key)
            return self.down

        for field, replacement in [
            ("_foreground", lambda hwnd: hwnd == 9 and self.foreground),
            ("_down", peek),
            ("time", self),
        ]:
            swap = patch.object(combat_input, field, replacement)
            swap.start()
            self.addCleanup(swap.stop)

        self.coach = CombatCoach()
        self.coach.set_input(combat_input.CombatInput(lambda: 9))
        self.party = {1: "甲", 2: "乙", 3: "丙", 4: "丁"}

    def monotonic(self):
        return self.now / 1000

    def plan(self, *steps):
        self.assertTrue(self.coach.set_online_rotation(list(self.party.values()), list(steps)))

    def sample(self, ms, down):
        self.now = ms
        self.down = down
        self.coach.sample_input()

    def cue(self, ms, slot=1, *, e=False, q=False, scene="combat"):
        self.now = ms
        snapshot = HudSnapshot("test", scene, active_slot=slot, skill_ready=e, burst_ready=q)
        return self.coach.update(snapshot, self.party, ms)

    def first(self, *args, **kwargs):
        return self.cue(*args, **kwargs)["steps"][0]["action"]

    def test_no_read_without_visible_fresh_foreground_cue(self):
        self.plan("甲 普攻", "乙 Q")
        self.sample(0, False)
        self.cue(10)
        self.foreground = False
        self.sample(20, True)
        self.foreground = True
        self.sample(500, False)
        self.cue(600, slot=None)
        self.sample(610, True)
        self.cue(700, scene="menu")
        self.sample(710, False)
        self.assertEqual(self.calls, [])

    def test_normal_attack_one_step_only_and_switch_requires_actual_slot(self):
        self.plan("甲 普攻", "甲 普攻", "乙 Q", "丙 E")
        self.assertEqual(self.first(0), "普攻")
        self.sample(12, False)
        self.sample(33, True)
        self.sample(66, True)
        self.assertIn("2/4", self.cue(100)["summary"])
        self.sample(110, True)
        self.sample(125, True)
        self.assertIn("2/4", self.cue(150)["summary"])
        self.sample(165, False)
        self.sample(180, True)
        self.assertEqual(self.first(200), "切人")
        self.assertEqual(set(self.calls), {0x01})
        self.calls.clear()
        self.sample(210, False)
        self.sample(220, True)
        self.assertEqual(self.first(300), "切人")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.first(400, slot=2, q=True), "Q")
        self.sample(420, False)
        self.assertEqual(self.calls, [0x51])

    def test_charged_attack_requires_sustained_press_and_release(self):
        self.plan("甲 重击", "甲 普攻", "乙 E")
        self.cue(0)
        self.sample(10, False)
        self.sample(30, True)
        self.sample(60, False)
        self.assertEqual(self.first(100), "重击")
        self.sample(130, True)
        self.assertEqual(self.first(300), "重击")
        self.sample(410, True)
        self.assertEqual(self.first(450), "重击")
        self.sample(490, False)
        self.assertEqual(self.first(500), "普攻")
        self.sample(530, False)
        self.assertEqual(self.first(600), "普攻")

    def test_focus_loss_held_button_pause_and_expired_input_drop(self):
        self.plan("甲 普攻", "甲 E")
        self.cue(0)
        self.sample(15, False)
        self.sample(20, True)
        self.foreground = False
        self.assertEqual(self.first(100, e=True), "普攻")
        self.sample(120, False)
        self.foreground = True
        self.sample(160, True)
        self.assertEqual(self.first(200, e=True), "普攻")
        self.sample(230, False)
        self.sample(260, True)
        self.coach.pause_input()
        self.assertEqual(self.first(300, e=True), "普攻")
        self.sample(320, False)
        self.sample(330, True)
        self.assertEqual(self.first(700, e=True), "普攻")

    def test_key_press_waits_for_hud_confirmation_and_never_double_advances(self):
        self.plan("甲 E", "甲 普攻", "乙 Q")
        self.assertEqual(self.first(0, e=True), "E")
        self.sample(12, False)
        self.sample(32, True)
        self.sample(65, False)
        self.assertEqual(set(self.calls), {0x45})
        self.assertEqual(self.first(100, e=True), "E")
        self.assertEqual(self.first(200, e=False), "等待")
        self.assertEqual(self.first(300, e=True), "E")
        self.assertEqual(self.first(400, e=False), "等待")
        self.assertEqual(self.first(500, e=False), "普攻")
        self.sample(530, True)
        self.assertEqual(self.first(600), "普攻")
        self.sample(620, False)
        self.sample(650, True)
        self.assertEqual(self.first(700), "切人")

    def test_missed_click_and_unrelated_skill_cannot_skip_a_step(self):
        self.plan("甲 普攻", "甲 E", "乙 Q")
        self.cue(0, e=True)
        self.sample(10, False)
        self.cue(100, e=False)
        self.assertEqual(self.first(200, e=False), "普攻")
        self.sample(240, False)
        self.sample(270, True)
        self.assertEqual(self.first(300, slot=2, q=True), "Q")
        self.sample(320, False)
        self.assertEqual(self.calls[-1], 0x51)

    def test_loop_only_rolls_after_final_press_and_does_not_reuse_held_button(self):
        self.plan("甲 普攻", "甲 普攻")
        self.cue(0)
        self.sample(15, False)
        self.sample(35, True)
        self.assertIn("2/2", self.cue(100)["summary"])
        self.sample(120, False)
        self.sample(150, True)
        self.assertIn("第 2 轮", self.cue(200)["summary"])
        self.sample(225, True)
        self.sample(250, True)
        self.assertIn("1/2", self.cue(300)["summary"])

    def test_rejected_skill_does_not_advance_on_timeout(self):
        self.plan("甲 Q", "乙 E")
        self.cue(0, q=True)
        self.sample(30, False)
        self.sample(60, True)
        self.assertIn("冷却确认", self.cue(100, q=True)["summary"])
        for ms in range(200, 1200, 100):
            self.assertEqual(self.first(ms, q=True), "Q")
        self.assertNotIn("冷却确认", self.cue(1200, q=True)["summary"])
