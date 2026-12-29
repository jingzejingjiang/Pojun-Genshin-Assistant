from __future__ import annotations

import unittest

from PIL import Image, ImageDraw

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.combat_coach import CombatCoach


class CombatCoachTests(unittest.TestCase):
    def setUp(self) -> None:
        self.coach = CombatCoach()
        self.dragon = {1: "白术", 2: "那维莱特", 3: "枫原万叶", 4: "芙宁娜"}

    def cues(self, now, slot, *, party=None, e=False, q=False, others=()):
        frame = HudSnapshot("test", "combat", active_slot=slot, skill_ready=e,
                            burst_ready=q, burst_ready_slots=list(others))
        return self.coach.update(frame, party or {}, now)

    @staticmethod
    def actions(view):
        return [(int(step["name"][0]), step["action"]) for step in view["steps"]]

    def test_online_team_binds_only_confirmed_names_regardless_of_slot_order(self):
        team = ["甲", "乙", "丙", "丁"]
        keys = ["乙 Q", "乙 E", "丁 普攻", "丙 重击", "甲 E"]
        self.assertTrue(self.coach.set_online_rotation(team, keys))
        # A planning result arrives while the player is still in the menu.
        self.coach.reset()
        partial = self.cues(0, 3, party={3: "乙"}, e=True, q=True)
        self.assertEqual(self.actions(partial), [(3, "E"), (3, "Q")])
        actual = {1: "丁", 2: "丙", 3: "乙", 4: "甲"}
        first = self.cues(100, 4, party=actual, e=True)
        self.assertEqual(self.actions(first), [(3, "切人")])
        self.assertIn("在线", first["summary"])
        first = self.cues(200, 3, party=actual, e=True, q=True)
        self.assertEqual(self.actions(first), [(3, "Q"), (3, "E"), (1, "切人")])
        # A switch must never trigger a speculative unavailable burst.
        self.cues(300, 3, party=actual, e=True)
        next_cue = self.cues(400, 3, party=actual, e=True)
        self.assertEqual(self.actions(next_cue), [(3, "E"), (1, "切人")])
        attack = self.cues(500, 1, party=actual)
        self.assertEqual(self.actions(attack), [(1, "普攻"), (2, "切人")])
        swapped = self.cues(600, 3, party={**actual, 1: "戊"}, e=True, q=True)
        self.assertNotIn("在线", swapped["summary"])
        self.assertEqual(self.actions(swapped), [(3, "E"), (3, "Q")])

    def test_online_plan_changes_during_combat_and_can_be_cleared(self):
        self.cues(0, 2, party=self.dragon, e=True)
        self.assertTrue(self.coach.set_online_rotation(
            ["Baizhu", "Neuvillette", "Kazuha", "Furina"],
            ["那维莱特 重击", "芙宁娜 EQ", "白术 Q", "Kazuha 长按E"]))
        current = self.cues(100, 2, party=self.dragon, e=True)
        self.assertEqual(self.actions(current), [(2, "重击"), (4, "切人")])
        hold = self.cues(200, 3, party=self.dragon, e=True)
        self.assertEqual(self.actions(hold), [(3, "长按E"), (2, "切人")])
        self.coach.set_online_rotation([], [])
        back = self.cues(300, 2, party=self.dragon, e=True)
        self.assertEqual(self.actions(back), [(2, "E"), (4, "切人")])
        self.assertNotIn("在线", back["summary"])

    def test_model_output_rejected_for_unknown_members_unsupported_actions_or_duplicates(self):
        team = list(self.dragon.values())
        for keys in (None, [], "白术 E", [1], ["白术"], ["白术 E", "甲 Q"],
                     ["白术 按任意键"], ["白术 E"] * 65):
            with self.subTest(keys=keys):
                self.assertFalse(self.coach.set_online_rotation(team, keys))
        self.assertFalse(self.coach.set_online_rotation(team[:3] + ["Baizhu"], ["白术 E"]))
        self.assertFalse(self.coach.set_online_rotation(team[:3], ["白术 E"]))

    def test_online_rotation_keeps_tracking_on_repeated_publication(self):
        names = ["甲", "乙", "丙", "丁"]
        keys = ["甲 E", "乙 E", "甲 Q", "丙 E", "丁 E"]
        actual = dict(enumerate(names, start=1))
        for t, slot in enumerate((1, 2, 1)):
            self.coach.set_online_rotation(names, keys)
            view = self.cues(100*t, slot, party=actual, e=True, q=True)
        self.assertEqual(self.actions(view), [(1, "Q"), (3, "切人")])

    def test_named_plan_remaps_permuted_slots_without_inventing_offfield_skills(self):
        first = self.cues(0, 2, party=self.dragon, e=True, q=True, others=(1, 4))
        self.assertEqual(self.actions(first), [(2, "E"), (4, "切人")])
        # No timing drift during a long idle interval.
        same = self.cues(12000, 2, party=self.dragon, e=True, q=True)
        self.assertEqual(self.actions(same), self.actions(first))
        self.cues(12100, 2, party=self.dragon, q=True)
        switched = self.cues(12200, 2, party=self.dragon, q=True)
        self.assertEqual(self.actions(switched), [(4, "切人")])
        furina = self.cues(12300, 4, party=self.dragon, e=True, q=True)
        self.assertEqual(self.actions(furina), [(4, "E"), (4, "Q"), (3, "切人")])
        manual = self.cues(12400, 1, party=self.dragon, e=True)
        self.assertEqual(self.actions(manual), [(1, "E"), (2, "切人")])
        dragon = self.cues(12500, 2, party=self.dragon, q=True)
        self.assertEqual(self.actions(dragon)[:2], [(2, "重击"), (2, "Q")])

    def test_named_plan_aliases_and_missing_teammate(self):
        team = {1: "Baizhu", 2: "Neuvillette", 3: "Kazuha", 4: "Furina"}
        self.assertEqual(self.actions(self.cues(0, 2, party=team, e=True)), [(2, "E"), (4, "切人")])
        del team[4]
        self.assertEqual(self.actions(self.cues(100, 2, party=team, e=True)), [(2, "E")])

    def test_unknown_party_known_buttons_and_bounded_queue(self):
        view = self.cues(0, 3, e=True, q=True, others=(1, 2, 4))
        self.assertEqual(self.actions(view), [(3, "E"), (3, "Q"), (4, "切人"), (4, "Q")])
        self.assertEqual(view["active"], 0)
        view = self.cues(100, 4, others=(1, 2, 3))
        self.assertEqual(self.actions(view), [(1, "切人"), (1, "Q"), (2, "切人"), (2, "Q")])
        self.assertEqual(self.actions(self.cues(200, None)), [])
        self.assertEqual(self.actions(self.cues(300, 1)), [(1, "普攻")])

    def test_only_two_confirmed_absences_count_and_one_bright_flash_cannot_repeat(self):
        self.cues(0, 2, e=True)
        self.assertEqual(self.actions(self.cues(100, 2, others=(1,))), [(2, "等待")])
        self.assertEqual(self.actions(self.cues(200, 2, e=True)), [(2, "E")])
        self.cues(300, 2)
        self.cues(400, 2)
        self.assertEqual(self.actions(self.cues(500, 2, e=True)), [(2, "普攻")])
        self.assertEqual(self.actions(self.cues(600, 2, e=True)), [(2, "E")])

    def test_cycle_counter_requires_all_four_slots_with_no_pause_or_switch_artifact(self):
        for i in range(3):
            self.cues(i*300, i+1, e=True)
            self.cues(i*300+100, i+1)
            self.cues(i*300+200, i+1)
        self.cues(900, 4, q=True)
        self.cues(1000, 4)
        self.assertIn("第 1 轮", self.cues(3000, 4)["summary"])
        self.cues(3100, 4, q=True)
        self.cues(3200, 4, q=None)
        self.assertIn("第 1 轮", self.cues(3300, 4)["summary"])
        self.cues(3400, 4, q=True)
        self.cues(3500, 4)
        self.assertIn("第 2 轮", self.cues(3600, 4)["summary"])
        self.coach.reset()
        self.assertIn("第 1 轮", self.cues(3700, 1)["summary"])

    def test_non_combat_resets(self) -> None:
        result = self.coach.update(HudSnapshot("genshin_theater", "unknown"), {1: "甲"}, 1.0)
        self.assertEqual(result, {"steps": [], "active": 0, "summary": "非战斗，已重置"})

    def test_active_skill_and_following_switch_are_observation_driven(self) -> None:
        snapshot = HudSnapshot(
            "genshin_theater", "combat", active_slot=2, burst_ready_slots=[3],
            skill_ready=True,
        )
        result = self.coach.update(snapshot, {1: "未知甲", 2: "当前乙", 3: "未知丙"}, 100.0)
        self.assertEqual(result["active"], 0)
        self.assertEqual(result["steps"][0], {"name": "2 当前乙", "action": "E", "element": "", "burst_ready": False})
        self.assertEqual(result["steps"][1]["action"], "切人")
        self.assertEqual(result["steps"][2]["action"], "Q")
        self.assertIn("当前：当前乙", result["summary"])

    def test_ocr_supplement_skips_bad_slots_and_cooldowns(self):
        frame = HudSnapshot("test", "combat", active_slot=1, skill_ready=True, extra={
            "skill_cooldowns": {"1": None, "2": "?", "3": 12},
            "burst_ready_by_slot": {"unknown": True, 4: "false", "2": True},
            "burst_cooldowns": {"2": "4.0"},
        })
        self.assertEqual(self.actions(self.coach.update(frame, {}, 0)), [(1, "E")])

    def test_cooldown_suppresses_stale_skill(self) -> None:
        snapshot = HudSnapshot(
            "genshin_theater", "combat", active_slot=1, burst_ready=True,
            skill_ready=True, extra={"skill_cooldowns": {1: 500.0}},
        )
        result = self.coach.update(snapshot, {1: "甲"}, 200.0)
        self.assertEqual(result["steps"][0]["action"], "Q")
        self.assertTrue(result["steps"][0]["burst_ready"])

    def test_team_change_and_manual_deviation_follow_latest_hud(self) -> None:
        first = self.coach.update(HudSnapshot("genshin_theater", "combat", active_slot=1), {1: "甲", 2: "乙"}, 0)
        self.assertEqual(first["steps"][0]["name"], "1 甲")
        changed = self.coach.update(
            HudSnapshot("genshin_theater", "combat", active_slot=3, burst_ready_slots=[3]),
            {2: "新乙", 3: "新丙"},
            50,
        )
        self.assertEqual(changed["steps"][0]["name"], "3 新丙")
        self.assertEqual(changed["steps"][0]["action"], "Q")


class StrictSequenceTests(unittest.TestCase):
    def setUp(self):
        self.coach = CombatCoach(online_only=True)
        self.names = ["甲", "乙", "丙", "丁"]
        self.party = {1: "丙", 2: "甲", 3: "丁", 4: "乙"}

    def cue(self, ms, active=2, *, e=False, q=False, party=None, scene="combat",
            remaining_s=None, skill_icon=None):
        snapshot = HudSnapshot("test", scene, active_slot=active, skill_ready=e, burst_ready=q)
        return self.coach.update(snapshot, self.party if party is None else party, ms,
                                 remaining_s=remaining_s, skill_icon=skill_icon)

    def plan(self, *keys):
        self.assertTrue(self.coach.set_online_rotation(self.names, list(keys)))

    def test_only_exact_team_and_valid_plan_may_offer_an_action(self):
        self.assertIsNone(self.cue(0, e=True)["automation"])
        self.plan("甲 E", "乙 Q")
        self.assertTrue(self.coach.has_rotation(["丁", "乙", "甲", "丙"]))
        self.assertFalse(self.coach.has_rotation(["丁", "乙", "甲", "戊"]))
        self.assertFalse(self.coach.has_rotation(["甲"]*4))
        for party in ({}, {1: "甲"}, {**self.party, 4: "戊"}):
            self.assertIsNone(self.cue(100, e=True, party=party)["automation"])
        self.assertIsNone(self.cue(200, active=None, e=True)["automation"])
        self.assertEqual(self.cue(300, e=True)["automation"],
                         dict(slot=2, action="E", step=1, cycle=1, duration=0.0))
        self.assertFalse(self.coach.acknowledge_action(2, "Q", 300))
        self.assertFalse(self.coach.acknowledge_action(4, "E", 300))
        self.coach.set_online_rotation([], [])
        self.assertFalse(self.coach.acknowledge_action(2, "E", 300))
        self.assertFalse(self.coach.has_rotation(self.names))

    def test_switch_waits_for_same_required_slot_and_skill_does_not_skip(self):
        self.plan("乙 E", "乙 Q", "甲 重击@1.2")
        self.assertEqual(self.cue(0)["automation"],
                         dict(slot=4, action="切人", step=1, cycle=1, duration=0.0))
        self.assertTrue(self.coach.acknowledge_action(4, "切人", 0))
        self.assertIsNone(self.cue(100, 1, q=True)["automation"])
        self.assertIsNone(self.cue(200, 3, e=True)["automation"])
        for ms in (300, 800, 2400, 9000):
            result = self.cue(ms, 4, q=True)
            self.assertIsNone(result["automation"])
            self.assertIn("普攻过渡", result["summary"])
        self.assertEqual(self.cue(9200, 4, e=True)["automation"]["action"], "E")
        self.assertTrue(self.coach.acknowledge_action(4, "E", 9200))
        self.assertIsNone(self.cue(9300, 4, e=True)["automation"])
        self.assertIsNone(self.cue(9400, 4, q=True)["automation"])
        self.assertEqual(self.cue(9500, 4, q=True)["automation"]["step"], 2)
        self.assertTrue(self.coach.acknowledge_action(4, "Q", 9500))
        self.assertIsNone(self.cue(9600, 4)["automation"])
        self.assertEqual(self.cue(9700, 4)["automation"],
                         dict(slot=2, action="切人", step=3, cycle=1, duration=0.0))

    def test_skip_attacks_without_their_setup_at_different_limits(self):
        for seconds in (75,85,None):
            self.coach.reset()
            self.plan("甲 E", "甲 普攻@3.5", "甲 重击@1", "乙 E")
            for ms in (0, 100, 200, 300):
                cue = self.cue(ms, remaining_s=seconds)
                if cue["automation"]:
                    break
            self.assertEqual(cue["automation"]["slot"], 4)
            self.assertIn("跳过",cue["adjustment"])

    def test_flexible_attack_yields_only_to_stable_ready_after_minimum(self):
        self.plan("甲 普攻@0.5~3", "甲 E")
        cue = self.cue(0, e=True)
        self.assertEqual(self.coach.upcoming(self.party,0,2,cue)[0]["note"], "上限")
        self.assertTrue(self.coach.acknowledge_action(2,"普攻",0))
        for ms, ready in ((190,True),(400,True),(500,None),(600,True),(690,False),(780,True)):
            self.assertIsNotNone(self.cue(ms,e=ready)["in_progress"])
        cue = self.cue(860,e=True)
        self.assertEqual(cue["automation"]["action"],"E")
        self.assertIn("提前结束",cue["adjustment"])

    def test_flexible_attack_never_assumes_another_slots_ready(self):
        self.plan("甲 普攻@0.3~2", "乙 Q")
        self.cue(0)
        self.coach.acknowledge_action(2,"普攻",0)
        for ms in (350,600,900):
            self.assertIsNotNone(self.cue(ms,q=True,remaining_s=1)["in_progress"])
        self.assertEqual(self.cue(2000)["automation"]["slot"],4)

    def test_all_skills_dark_rejoins_live_ready_skill_without_switch_spam(self):
        self.plan("甲 E","甲 Q")
        for ms in range(0,1100,100):
            self.assertIsNone(self.cue(ms,remaining_s=30)["automation"])
        self.assertEqual(self.cue(1100,e=True,remaining_s=29)["automation"]["action"],"E")

    def test_timed_attack_starts_only_when_acknowledged_pauses_and_rolls_once(self):
        self.plan("甲 普攻@4.5", "甲 重击@1.2")
        for t in (0, 2000, 10000):
            self.assertEqual(self.cue(t)["automation"]["duration"], 4.5)
        self.assertTrue(self.coach.acknowledge_action(2, "普攻", 10000))
        self.assertFalse(self.coach.acknowledge_action(2, "普攻", 10010))
        during = self.cue(11500)
        self.assertIsNone(during["automation"])
        self.assertIn("剩余 3.0 秒", during["summary"])
        self.assertAlmostEqual(during["in_progress"]["remaining"], 3)
        self.assertIsNone(self.cue(12000, scene="unknown")["in_progress"])
        self.assertIsNone(self.cue(13000, party={})["automation"])
        self.assertAlmostEqual(self.cue(20000)["in_progress"]["remaining"], 3)
        self.assertIsNone(self.cue(22999)["automation"])
        charge = self.cue(23000)
        self.assertIsNone(charge["in_progress"])
        self.assertEqual(charge["automation"], dict(slot=2, action="重击", step=2, cycle=1, duration=1.2))
        self.assertTrue(self.coach.acknowledge_action(2, "重击", 23000))
        self.assertIsNone(self.cue(24199)["automation"])
        self.assertEqual(self.cue(24200)["automation"]["cycle"], 2)

    def test_hold_timer_cannot_confirm_success_and_gap_does_not_consume_it(self):
        self.plan("甲 长按E@0.7", "乙 普攻")
        self.assertEqual(self.cue(0, e=True)["automation"]["duration"], 0.7)
        self.coach.acknowledge_action(2, "长按E", 0)
        self.assertIsNone(self.cue(200, e=True)["automation"])
        self.coach.pause_input()
        self.assertAlmostEqual(self.cue(4000, e=True)["in_progress"]["remaining"], 0.5)
        self.assertIsNone(self.cue(4600, e=True)["automation"])
        self.assertEqual(self.cue(6000, e=True)["automation"]["step"], 1)
        self.coach.acknowledge_action(2, "长按E", 6000)
        self.cue(6200)
        self.assertIsNone(self.cue(6600)["automation"])
        self.assertEqual(self.cue(6700)["automation"]["step"], 2)

    def test_unacknowledged_flash_and_brief_wrong_slot_cannot_move_cursor(self):
        self.plan("甲 Q", "乙 E")
        self.assertEqual(self.cue(0, q=True)["automation"]["step"], 1)
        for ms in (100, 200, 300):
            self.assertIsNone(self.cue(ms)["automation"])
        self.assertIsNone(self.cue(400, active=4)["automation"])
        self.assertEqual(self.cue(500, q=True)["automation"]["step"], 1)
        self.assertTrue(self.coach.acknowledge_action(2, "Q", 500))
        self.assertIsNone(self.cue(600, active=None)["in_progress"])
        self.assertIsNone(self.cue(3100)["automation"])
        self.assertEqual(self.cue(3200)["automation"]["step"], 2)

    def test_visual_skill_cast_when_key_was_missed(self):
        for key in ("E", "Q", "长按E"):
            with self.subTest(key=key):
                self.plan(f"甲 {key}", "甲 普攻@0.6")
                for t in (0, 90, 180):
                    self.assertEqual(self.cue(t, e=True, q=True)["automation"]["action"], key)
                for t in (270, 360):
                    cue = self.cue(t)
                    self.assertEqual(cue["steps"][0]["action"], "普攻")
                    self.assertIsNone(cue["automation"])
                self.assertEqual(self.cue(450)["automation"]["step"], 2)

    def test_low_time_still_requires_multiple_bright_and_dark_frames(self):
        self.plan("甲 E", "甲 普攻@0.6")
        self.cue(0, e=True, remaining_s=53)
        for ms in (80, 160):
            self.assertIsNone(self.cue(ms, remaining_s=53)["automation"])
        for ms in (240, 320):
            self.assertEqual(self.cue(ms, e=True, remaining_s=53)["automation"]["action"], "E")
        self.assertIsNone(self.cue(400, remaining_s=53)["automation"])
        self.assertEqual(self.cue(480, remaining_s=53)["automation"]["step"], 2)

    def test_low_time_on_cooldown_or_uncharged_moves_to_next_online_action(self):
        for key in ("E", "Q"):
            with self.subTest(key=key):
                self.plan(f"甲 {key}", "乙 普攻@3")
                for t in (0, 80):
                    cue = self.cue(t, remaining_s=53)
                    self.assertIn("普攻过渡", cue["summary"])
                    self.assertNotIn("等待", cue["summary"])
                    self.assertIsNone(cue["automation"])
                self.assertEqual(self.cue(160, remaining_s=53)["automation"]["slot"], 4)

    def test_missing_probe_or_active_slot_breaks_cooldown_evidence(self):
        self.plan("甲 E", "甲 Q")
        self.cue(0, e=True)
        self.cue(100, e=True)
        self.cue(200)
        self.cue(300, e=None)
        self.cue(400)
        self.cue(500, active=1)
        for t in (600, 700, 800):
            self.assertIsNone(self.cue(t, q=True)["automation"])
        self.assertEqual(self.cue(900, q=True)["automation"]["action"], "Q")

    def test_no_spin_when_all_skills_unavailable(self):
        self.plan("甲 Q", "乙 Q")
        for t in (0, 100, 200):
            self.assertIsNone(self.cue(t)["automation"])
        self.assertEqual(self.cue(300)["automation"]["slot"], 4)
        for t in range(400, 2200, 100):
            self.assertIsNone(self.cue(t, active=4)["automation"])
        self.assertEqual(self.cue(2200, active=4, q=True)["automation"]["action"], "Q")

    @staticmethod
    def icon(value=245, *, horizontal=False):
        tile = Image.new("L", (72, 72), 140)
        rect = (8, 29, 64, 43) if horizontal else (29, 8, 43, 64)
        ImageDraw.Draw(tile).rectangle(rect, fill=value)
        return tile

    def test_stance_or_dim_lockout_confirms_issued_e_without_numerical_cd(self):
        for changed in (self.icon(175), self.icon(horizontal=True)):
            with self.subTest(icon=changed):
                self.coach.reset()
                self.plan("甲 E", "甲 普攻@2.5")
                self.cue(0, e=True, skill_icon=self.icon())
                self.assertTrue(self.coach.acknowledge_action(2, "E", 0))
                self.assertIsNone(self.cue(180, e=True, skill_icon=changed)["automation"])
                action = self.cue(300, e=True, skill_icon=changed)["automation"]
                self.assertEqual(action["action"], "普攻")

    def test_stance_requires_ack_and_stable_evidence(self):
        self.plan("甲 E", "乙 Q")
        changed = self.icon(horizontal=True)
        for t, icon in enumerate((self.icon(), changed, changed, self.icon())):
            self.assertEqual(self.cue(100*t, e=True, skill_icon=icon)["automation"]["step"], 1)
        self.assertTrue(self.coach.acknowledge_action(2, "E", 300))
        for t, icon in enumerate((changed, None, changed, self.icon(),
                                  Image.new("L", (72, 72)), Image.new("L", (72, 72), 255))):
            self.assertIsNone(self.cue(500+100*t, e=True, skill_icon=icon)["automation"])
        self.assertEqual(self.cue(1600, e=True, skill_icon=self.icon())["automation"]["step"], 1)

    def test_burst_animation_preserves_ack_and_progress_without_reissuing(self):
        self.plan("甲 Q", "甲 E")
        self.cue(0, q=True)
        self.assertFalse(self.coach.burst_pending(0))
        self.assertTrue(self.coach.acknowledge_action(2, "Q", 100))
        for t in range(200, 4300, 100):
            self.assertIsNone(self.cue(t, scene="unknown")["automation"])
            self.assertTrue(self.coach.burst_pending(t))
        self.assertFalse(self.coach.burst_pending(4500))
        self.assertIsNone(self.cue(4300, e=True)["automation"])
        self.assertEqual(self.cue(4400, e=True)["automation"]["step"], 2)
        self.assertFalse(self.coach.burst_pending(4400))

    def test_reoffer_after_two_attempts_only_allows_same_action_once(self):
        for action in ("E", "Q", "长按E"):
            with self.subTest(action=action):
                self.plan(f"甲 {action}", "甲 普攻", "乙 E")
                for ms in (0, 2100):
                    self.cue(ms, e=True, q=True)
                    self.assertFalse(self.coach.skip_unconfirmed(2, action, ms))
                    self.assertTrue(self.coach.acknowledge_action(2, action, ms))
                self.assertFalse(self.coach.skip_unconfirmed(2, action, 2200))
                self.cue(4200, e=True, q=True)
                self.assertFalse(self.coach.skip_unconfirmed(4, action, 4200))
                self.assertFalse(self.coach.skip_unconfirmed(2, "切人", 4200))
                self.assertFalse(self.coach.skip_unconfirmed(2, action, 4600))
                self.cue(4700, e=True, q=True)
                self.assertTrue(self.coach.skip_unconfirmed(2, action, 4700))
                self.assertFalse(self.coach.skip_unconfirmed(2, action, 4700))
                follow = self.cue(4800)["automation"]
                if action == "Q":
                    self.assertEqual(follow["duration"], 0.2)
                    self.assertTrue(self.coach.acknowledge_action(2, "普攻", 4800))
                    follow = self.cue(5010, e=True, q=True)["automation"]
                self.assertEqual((follow["slot"],follow["action"]), (4,"切人"))

    def test_failed_switch_defers_whole_block_and_does_not_spin(self):
        self.plan("乙 Q", "乙 E", "乙 普攻@2", "丁 Q", "丁 E")
        for slot, start, expected in ((4, 0, True), (3, 4000, False)):
            for t in (start, start+1300):
                self.assertEqual(self.cue(t)["automation"]["slot"], slot)
                self.assertTrue(self.coach.acknowledge_action(slot, "切人", t))
            self.cue(start+2600)
            self.assertEqual(self.coach.skip_unconfirmed(slot, "切人", start+2600), expected)

    def test_manual_switch_joins_nearest_planned_character_after_two_frames(self):
        self.plan("甲 普攻@3", "乙 E", "丁 Q", "乙 Q")
        self.cue(0)
        self.assertTrue(self.coach.acknowledge_action(2, "普攻", 0))
        self.assertIsNone(self.cue(100, active=4)["automation"])
        self.assertIsNone(self.cue(200, active=3)["automation"])
        self.assertEqual(self.cue(300, active=3, q=True)["automation"]["step"], 3)
        self.cue(400, active=4)
        self.assertEqual(self.cue(500, active=4, q=True)["automation"]["step"], 4)
        self.cue(600, active=2)
        self.assertEqual(self.cue(700, active=2)["automation"]["cycle"], 2)

    def test_intended_switch_does_not_follow_source_back(self):
        self.plan("乙 Q", "甲 E")
        for ms in (0, 100, 200, 300):
            self.assertEqual(self.cue(ms, e=True)["automation"]["slot"], 4)

    def test_cooldowns_start_at_press_after_burst_animation_and_ignore_rejections(self):
        self.names = ["兹白", "乙", "丙", "丁"]
        self.party[2] = "兹白"
        self.plan("兹白 Q", "兹白 E", "乙 普攻")
        self.cue(0, q=True)
        self.assertTrue(self.coach.acknowledge_action(2, "Q", 100))
        self.cue(200, scene="unknown")
        self.assertEqual(self.coach.cooldowns(3000), {})
        self.cue(3300, e=True)
        self.cue(3400, e=True)
        self.assertEqual(self.coach.cooldowns(3400), {"兹白": {"Q": 11700}})
        self.coach.acknowledge_action(2, "E", 3500)
        self.assertEqual(self.cue(4800, e=True)["automation"]["action"], "E")
        self.assertEqual(self.coach.cooldowns(4800), {"兹白": {"Q": 10300}})
        self.coach.acknowledge_action(2, "E", 4900)
        self.cue(5100)
        self.cue(5200)
        self.coach.pause_input()
        self.assertEqual(self.coach.cooldowns(6100), {"兹白": {"Q": 9000, "E": 16800}})
        self.assertEqual(self.coach.cooldowns(22900), {})

    def test_hold_cd_and_live_readiness_override(self):
        self.names = ["钟离", "乙", "丙", "丁"]
        self.party[2] = "钟离"
        self.plan("钟离 长按E@0.7")
        self.cue(0, e=True)
        self.coach.acknowledge_action(2, "长按E", 50)
        self.cue(750)
        self.cue(850)
        self.assertEqual(self.coach.cooldowns(1050), {"钟离": {"E": 11000}})
        self.assertEqual(self.cue(1100, e=True)["automation"]["action"], "长按E")

    def test_background_single_use_skipped_multi_charge_remains_eligible(self):
        for actor, key, slot in (("希诺宁", "E", 4), ("娜维娅", "Q", 4), ("娜维娅", "E", 2)):
            with self.subTest(actor=actor, key=key):
                self.names = [actor, "乙", "丙", "丁"]
                self.party[2] = actor
                self.plan(f"{actor} {key}", "乙 普攻")
                self.cue(0, e=True, q=True)
                self.assertTrue(self.coach.acknowledge_action(2, key, 10))
                self.cue(100)
                self.cue(200)
                self.cue(300, active=4)
                self.assertTrue(self.coach.acknowledge_action(4, "普攻", 320))
                self.assertEqual(self.cue(540, active=4)["automation"]["slot"], slot)

    def test_background_e_cooldown_defers_its_followup_attack_block(self):
        self.names = ["希诺宁", "乙", "丙", "丁"]
        self.party[2] = "希诺宁"
        self.plan("希诺宁 E", "希诺宁 普攻", "希诺宁 重击@0.3", "乙 普攻")
        self.cue(0, e=True)
        self.coach.acknowledge_action(2, "E", 10)
        self.cue(110)
        self.cue(210)
        self.coach.acknowledge_action(2, "普攻", 220)
        self.cue(430)
        self.coach.acknowledge_action(2, "重击", 440)
        self.cue(750)
        self.cue(850, active=4)
        self.coach.acknowledge_action(4, "普攻", 860)
        action = self.cue(1070, active=4, e=True)["automation"]
        self.assertEqual((action["cycle"], action["step"], action["slot"]), (2, 4, 4))

    def test_upcoming_current_switch_is_not_duplicated_and_wraps(self):
        self.plan("乙 E", "乙 Q", "甲 普攻@1.5")
        cue = self.cue(0)
        rows = self.coach.upcoming(self.party, 0, 2, cue)
        self.assertIsInstance(rows, tuple)
        self.assertEqual([(r["slot"], r["action"], r["step"], r["cycle"]) for r in rows], [
            (4, "切人", 1, 1), (4, "E", 1, 1), (4, "Q", 2, 1),
            (2, "切人", 3, 1), (2, "普攻", 3, 1), (4, "切人", 1, 2)])
        self.assertEqual(rows[0]["name"], "乙")
        self.assertEqual(rows[4]["seconds"], 1.5)
        self.assertTrue(all(len(r["note"]) <= 12 for r in rows))
        self.assertTrue(self.coach.acknowledge_action(4, "切人", 10))
        self.assertIn("已按", self.coach.upcoming(self.party, 20, 2, self.cue(20))[0]["note"])

    def test_upcoming_preserves_running_timer_and_does_not_advance(self):
        self.plan("甲 普攻@4.5", "甲 重击@1.2")
        self.cue(0)
        self.coach.acknowledge_action(2, "普攻", 0)
        cue = self.cue(1300)
        rows = self.coach.upcoming(self.party, 1300, 2, cue)
        self.assertEqual([r["action"] for r in rows], ["普攻", "重击"] * 3)
        self.assertEqual(rows[0]["seconds"], 3.2)
        self.assertEqual(rows[2]["seconds"], 4.5)
        self.assertEqual(rows[5]["cycle"], 3)
        self.assertEqual(self.coach.upcoming(self.party, 1300, 2, cue), rows)
        self.assertEqual(self.cue(1400)["in_progress"]["step"], 1)
        self.assertFalse(self.coach.upcoming({}, 1500, 2, cue))
        self.assertFalse(self.coach.upcoming(self.party, 1600, 2, self.cue(1600, scene="unknown")))

    def test_upcoming_first_row_uses_live_attack_bridge_and_predicted_cooldown(self):
        self.names = ["希诺宁", "乙", "丙", "丁"]
        self.party[2] = "希诺宁"
        self.plan("希诺宁 E")
        self.cue(0, e=True)
        self.coach.acknowledge_action(2, "E", 0)
        cue = self.cue(100)
        self.assertIn("已按", self.coach.upcoming(self.party, 100, 2, cue)[0]["note"])
        cue = self.cue(200)
        now = self.coach.upcoming(self.party, 200, 2, cue)[0]
        self.assertEqual(now["action"], "普攻")
        self.assertIn("冷却约6.8秒", now["note"])
        self.assertEqual(now["seconds"], 0.0)

    def test_charge_elapsed_while_hud_is_dim_uses_release_time(self):
        self.plan("甲 重击@0.5", "甲 E")
        self.cue(0)
        self.coach.acknowledge_action(2, "重击", 10)
        self.cue(250)
        self.coach.pause_input()
        self.coach.charge_released(10, 525)
        self.assertEqual(self.cue(950, e=True)["automation"]["action"], "E")

    def test_wrong_charge_receipt_never_completes_current_hold(self):
        self.plan("甲 重击@1.2", "乙 普攻")
        self.cue(0)
        self.coach.acknowledge_action(2, "重击", 100)
        self.coach.charge_released(80, 1200)
        self.assertAlmostEqual(self.cue(300)["in_progress"]["remaining"], 1)
        self.coach.charge_released(100, 275)
        result = self.cue(420)
        self.assertIn("重击中断", result["adjustment"])
        self.assertEqual(result["automation"]["action"], "切人")
        self.assertNotIn("confirmed", result)

    def test_manual_off_axis_burst_cd_survives_switch_without_advancing_step(self):
        self.names = ["芙宁娜", "乙", "丙", "丁"]
        self.party[2] = "芙宁娜"
        self.plan("芙宁娜 普攻@0.5", "乙 普攻@2", "芙宁娜 Q", "丙 E")
        for t, ready in ((0, True), (100, True), (200, False), (300, False)):
            frame = HudSnapshot("test", "combat", active_slot=2, burst_ready=ready,
                                extra={"checks": {"q_cd": not ready}})
            result = self.coach.update(frame, self.party, t)
            self.assertEqual(result["automation"]["step"], 1)
            if t == 200:
                self.assertFalse(self.coach.cooldowns(t))
        self.assertEqual(self.coach.cooldowns(300), {"芙宁娜": {"Q": 14900}})
        self.coach.acknowledge_action(2, "普攻", 300)
        self.cue(810)
        self.cue(900, active=4)
        self.coach.acknowledge_action(4, "普攻", 900)
        result = self.cue(2950, active=4)
        self.assertEqual(result["automation"]["slot"], 1)
        self.assertEqual(result["automation"]["step"], 4)

    def test_q_dark_edge_at_timeout_preserves_two_frame_confirmation(self):
        self.plan("甲 Q", "乙 E")
        def observe(t, ready, cd=False):
            hud = HudSnapshot("test", "combat", active_slot=2, burst_ready=ready,
                              extra={"checks": {"q_cd": cd}})
            return self.coach.update(hud, self.party, t)
        observe(0, True)
        self.assertTrue(self.coach.acknowledge_action(2, "Q", 0))
        observe(1000, True)
        for t, cd in ((1140, False), (1250, False), (1350, True)):
            self.assertIsNone(observe(t, False, cd)["automation"])
        result = observe(1450, False, True)
        self.assertEqual(result["confirmed"]["action"], "Q")
        self.assertIsNone(result["automation"])
        self.assertEqual(observe(1650, False, True)["automation"]["action"], "切人")

    def test_delayed_q_without_timer_cannot_restart_the_timeout(self):
        self.plan("甲 Q", "乙 E")
        hud = HudSnapshot("test", "combat", active_slot=2, burst_ready=True,
                          extra={"checks": {"q_cd": False}})
        self.coach.update(hud, self.party, 0)
        self.coach.acknowledge_action(2, "Q", 0)
        self.coach.update(hud, self.party, 1100)
        hud.burst_ready = False
        self.assertIsNone(self.coach.update(hud, self.party, 1210)["automation"])
        cue = self.coach.update(hud, self.party, 1380)
        self.assertEqual(cue["automation"]["action"], "切人")
        self.assertNotIn("confirmed", cue)

    def test_manual_burst_after_defer_confirmed_once_without_reissuing(self):
        self.names = ["班尼特", "乙", "丙", "丁"]
        self.party[2] = "班尼特"
        self.plan("班尼特 Q", "乙 E")
        hud = HudSnapshot("test", "combat", active_slot=2, burst_ready=True,
                          extra={"checks": {"q_cd": False}})
        def observe(t):
            return self.coach.update(hud, self.party, t)
        observe(0)
        self.coach.acknowledge_action(2, "Q", 0)
        hud.burst_ready = False
        observe(1100)
        self.assertEqual(observe(1400)["automation"]["action"], "切人")
        self.coach.note_manual_burst(3200)
        self.assertFalse(self.coach.cooldowns(3200))
        hud.extra["checks"]["q_cd"] = True
        self.assertNotIn("confirmed", observe(4600))
        result = observe(4710)
        self.assertEqual(result["confirmed"]["actor"], "班尼特")
        self.assertIn("手动补按", result["confirmed"]["reason"])
        self.assertEqual(self.coach.cooldowns(4800)["班尼特"]["Q"], 13400)
        self.assertIsNone(result["automation"])
        result = observe(4950)
        self.assertNotIn("confirmed", result)
        self.assertEqual(result["automation"]["action"], "切人")

    def test_last_attack_fills_final_seconds_without_restarting_rotation_or_timer(self):
        self.plan("乙 E", "甲 普攻@1.0")
        self.cue(0, active=4, e=True)
        self.coach.acknowledge_action(4, "E", 0)
        self.cue(100, active=4)
        self.cue(200, active=4)
        self.cue(300)
        self.coach.acknowledge_action(2, "普攻", 300)
        for t, left in ((1300, 1.), (1600, .7), (2100, .2)):
            result = self.cue(t, remaining_s=1)
            self.assertIsNone(result["automation"])
            self.assertAlmostEqual(result["in_progress"]["remaining"], left)
            self.assertIn("收尾", result["summary"])
        self.assertEqual(self.cue(2310, remaining_s=1)["automation"]["cycle"], 2)

    def test_seconds_hard_limits(self):
        for code in ("普攻@0", "重击@10.01", "普攻@nan", "重击@-1", "长按E@.1", "Q@3", "EQ@2"):
            self.assertFalse(self.coach.set_online_rotation(self.names, ["乙 " + code]))
        self.plan("甲 重击@.2", "乙 普攻@10", "丁 长按E@0.7")


if __name__ == "__main__":
    unittest.main()
