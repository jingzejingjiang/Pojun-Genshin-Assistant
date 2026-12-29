import unittest
from unittest.mock import patch

from pojun.games.genshin_theater import mechanic_review as review


@unittest.skipUnless(review.CATALOG.exists() and review.RULES.exists(), "skill data required")
class ReviewTests(unittest.TestCase):
    party = ["希诺宁", "行秋", "班尼特", "娜维娅"]

    def test_mode_can_be_unused_even_in_an_all_skill_rotation(self):
        team = ["兹白", "希诺宁", "叶洛亚", "娜维娅"]
        for entry in (["兹白 E", "兹白 Q"], ["兹白 EQ"], ["Zibai E+Q"]):
            with self.subTest(entry=entry):
                keys = ["希诺宁 EQ", "叶洛亚 EQ", *entry, "娜维娅 EQ"]
                result = review.review_rotation(team, keys)
                self.assertEqual(len(result["risks"]), 1)
                self.assertIn("月转时隙", result["risks"][0])
                self.assertIn("再次E", result["risks"][0])

    def test_follow_up_attack_or_recast_spends_the_mode(self):
        team = ["兹白", "芙宁娜", "叶洛亚", "娜维娅"]
        for action in ("E", "普攻@0.4~2", "重击@1", "长按E@0.5"):
            keys = ["兹白 E", "兹白 Q", "兹白 " + action, "娜维娅 E"]
            self.assertNotIn("risks", review.review_rotation(team, keys))
        self.assertNotIn("risks", review.review_rotation(team, ["兹白 Q", "娜维娅 EQ"]))

    def test_only_attacks_by_the_same_actor_during_the_active_visit_count(self):
        team = ["宵宫", "芙宁娜", "班尼特", "娜维娅"]
        keys = ["宵宫 普攻@1", "宵宫 EQ", "娜维娅 普攻@1", "宵宫 普攻@1"]
        self.assertIn("庭火焰硝", review.review_rotation(team, keys)["risks"][0])
        self.assertNotIn("risks", review.review_rotation(team, ["宵宫 E", "宵宫 普攻@1"]))

    def test_burst_modes_and_transformed_skills_have_distinct_valid_actions(self):
        team = ["赛诺", "克洛琳德", "雷电将军", "菲米尼"]
        bad = review.review_rotation(team, ["赛诺 EQ", "克洛琳德 EQ", "雷电将军 EQ", "菲米尼 EQ"])
        self.assertEqual(len(bad["risks"]), 3)
        self.assertIn("首刀", bad["hints"][0])
        ok = ["赛诺 QE", "克洛琳德 E", "克洛琳德 E", "雷电将军 Q", "雷电将军 重击@1", "菲米尼 QE"]
        self.assertEqual(review.review_rotation(team, ok), {})

    def test_legitimate_quickswap_skills_are_not_globally_disallowed(self):
        team = ["娜维娅", "班尼特", "芙宁娜", "叶洛亚"]
        self.assertNotIn("risks", review.review_rotation(team, [f"{name} EQ" for name in team]))

    def test_unconverted_team_does_not_require_normal_hits(self):
        result = review.review_rotation(["希诺宁", "娜维娅", "叶洛亚", "班尼特"], ["希诺宁 EQ"])
        self.assertNotIn("risks", result)
        self.assertIn("少于2", result["hints"][0])

    def test_same_element_teammates_each_convert_one_sampler(self):
        team = ["Xilonen", "行秋", "夜兰", "娜维娅"]
        result = review.review_rotation(team, ["希诺宁 E", "娜维娅 普攻@2"])
        self.assertEqual(len(result["risks"]), 1)
        self.assertIn("2次", result["risks"][0])

    def test_normal_before_skill_or_another_character_cannot_count(self):
        result = review.review_rotation(self.party, ["希诺宁 普攻@2", "希诺宁 E", "娜维娅 普攻@2"])
        self.assertIn("risks", result)
        self.assertEqual(review.review_rotation(self.party, ["希诺宁 E", "希诺宁 普攻@1"]), {})

    def test_interruptible_fill_checks_earliest_time_as_advisory_only(self):
        keys = ["希诺宁 E", "希诺宁 普攻@0.4~2", "班尼特 Q"]
        result = review.review_rotation(self.party, keys)
        self.assertNotIn("risks", result)
        self.assertIn("中断", result["hints"][0])
        self.assertEqual(review.review_rotation(self.party, ["希诺宁 E", "希诺宁 普攻@0.7~2"]), {})

    def test_teamwide_normal_requirement(self):
        self.assertIn("risks", review.review_rotation(self.party, ["行秋 Q", "娜维娅 E"]))
        self.assertEqual(review.review_rotation(self.party, ["行秋 Q", "娜维娅 普攻@1"]), {})

    def test_back_to_back_skill_uses_are_advisory(self):
        team = ["兹白", "娜维娅", "叶洛亚", "芙宁娜"]
        result = review.review_rotation(team, ["兹白 E", "兹白 E", "娜维娅 E", "娜维娅 长按E@0.6"])
        self.assertNotIn("risks", result)
        self.assertEqual(len(result["hints"]), 2)
        self.assertIn("浮光", result["hints"][0])
        self.assertIn("弹片", result["hints"][1])

    def test_unknown_allies_do_not_create_negative_conditions(self):
        self.assertEqual(review.review_rotation(["希诺宁", "甲", "乙", "丙"], ["希诺宁 E"]), {})
        self.assertEqual(review.review_rotation(self.party, ["外部角色 E"]), {})
        self.assertEqual(review.review_rotation(self.party, ["希诺宁 E", "行秋 不支持"]), {})


class SafeFallbackTests(unittest.TestCase):
    def test_missing_rules_do_not_trigger_online_retry(self):
        with patch.object(review, "RULES", review.RULES.with_name("not-installed.json")):
            self.assertEqual(review.review_rotation(["行秋"], ["行秋 Q"]), {})
