"""Offline live planning using synthetic accounts and a pinned season."""
from pathlib import Path
from types import SimpleNamespace
import unittest

from pojun.games.genshin_theater.account_store import LiveTheaterProgress
from pojun.games.genshin_theater.deepseek_analyst import DeepSeekTheaterAnalyst
from pojun.games.genshin_theater.season_db import SeasonDatabase
from pojun.games.genshin_theater.theater_decision import RosterCharacter


class TestMainPlanning(unittest.TestCase):
    def setUp(self):
        self.db = SeasonDatabase()
        self.db._manual_season_id = "2026-12"
        self.trials = self.db.get_active_season().opening_characters
        self.progress = LiveTheaterProgress("100123456", "2026-12")
        self.analyst = DeepSeekTheaterAnalyst(provider="offline", config_path=Path(__file__).with_suffix(".missing"))
        self.profile = SimpleNamespace(
            characters=[RosterCharacter(n, level=80, tags=("trial_opening",)) for n in self.trials],
            friend_support_key="", investment_tier="low",
        )

    def plan(self, screen="team_setup", cards=None, **ctx):
        store = SimpleNamespace(save_live_progress=lambda _: None, get_account=lambda _: self.profile)
        return self.analyst.analyze_live_decision(
            store=store, uid=self.progress.uid, progress=self.progress, db=self.db,
            screen_type=screen, card_options=cards, extra_context=ctx,
        )

    def test_trial_preview_is_not_act_recommendation(self):
        result = self.plan()
        self.assertEqual(len(result.start_4), 4)
        self.assertEqual(result.start_4, result.recommended_squad)
        self.assertEqual(set(result.start_4 + result.keep_2), set(self.trials))
        self.assertIn("试用预案", result.short_verdict)
        self.assertNotIn("第1幕", result.short_verdict)
        self.assertIn("尚未导入", result.detailed_reasoning)

    def test_disabled_exhausted_and_standby_are_never_padded(self):
        self.progress.vigor_map["Xingqiu"] = 0
        result = self.plan(active_pool=self.trials, disabled_special_guests=[{"name": "班尼特"}],
                           standby_pool=["芙宁娜"])
        self.assertEqual(result.start_4, [])
        self.assertIn("3 人", result.short_verdict)

    def test_active_and_owned_and_guest_pools(self):
        self.profile.characters.extend([RosterCharacter("Yelan", level=50),
                                        RosterCharacter("Zhongli", level=90, power_score=110)])
        result = self.plan(active_pool=["Arlecchino", "班尼特", "行秋", "Zhongli", "Yelan", "Kazuha"],
                           standby_pool=["恰斯卡"])
        self.assertEqual(set(result.recommended_squad), {"阿蕾奇诺", "班尼特", "行秋", "钟离"})
        self.assertIn("恰斯卡", result.detailed_reasoning)
        self.assertEqual(result.keep_2, [])

    def test_unreadable_confirm_screen_does_not_assume_trials(self):
        result = self.plan(scene_gate_state="run_confirm_modal")
        self.assertFalse(result.recommended_squad)

    def test_scrolled_standby_excludes_selected_and_low_level(self):
        result = self.plan(scene_gate_state="team_setup",
                           visible_screen_ocr_characters=["钟离", "夜兰", "恰斯卡", "香菱", "枫原万叶"],
                           selected_standby=["夜兰"],
                           visible_levels={"钟离": 90, "夜兰": 95, "恰斯卡": 80, "香菱": 60, "枫原万叶": 90})
        self.assertEqual(result.short_verdict, "待命优先 · 恰斯卡 Lv.80、钟离 Lv.90")
        self.assertNotIn("恰斯卡", result.recommended_squad)
        self.assertIn("试用", result.detailed_reasoning)

    def test_no_fake_card_indices(self):
        result = self.plan("card_select", ["XYZ123ABC", "666777888"])
        self.assertIsNone(result.recommended_card_index)
        self.assertFalse(result.recommended_squad)
        self.assertIn("信息不足", result.short_verdict)

    def test_known_cards_keep_original_indices(self):
        cards = ["战斗事件 · 浊水幻灵群落", "战斗事件 · 遗迹重机集群"]
        result = self.plan("card_select", cards, active_pool=self.trials)
        self.assertIn(result.recommended_card_index, [0, 1])
        self.assertFalse(result.recommended_squad)
        self.assertIn("选卡", result.short_verdict)
