import json
import unittest
from unittest.mock import patch

from scripts import sync_theater_skills as sync
from pojun.games.genshin_theater import skill_catalog as skills


class SkillCatalogTests(unittest.TestCase):
    def test_duration_ranges_cost_and_cooldown_variants(self):
        sample = {"name": "技能", "attributes": {"labels": [
            "点按冷却时间|{param1:F1}秒", "长按冷却时间|{param2:F1}秒",
            "持续时间|{param3:F1}秒", "元素能量|{param4:I}",
            "伤害|{param5:F1P}", "间隔|{param6:F1}秒"]}}
        got = sync._skill(sample, {"param1": [6], "param2": [9], "param3": [8, 9, 10],
                                   "param4": [60], "param5": [1.2]})
        self.assertEqual(got["seconds"], {"点按冷却时间": "6秒", "长按冷却时间": "9秒", "持续时间": "8–10秒"})
        self.assertEqual(got["energy"], 60)

    def test_invalid_archive_rejected(self):
        with self.assertRaises(ValueError):
            sync.read_package(b"not an npm archive")

    def test_absent_catalog_does_not_trigger_gateway_or_guess(self):
        with patch.object(skills, "CATALOG", skills.CATALOG.with_name("missing-index.invalid")):
            self.assertEqual(skills.compact_skills(["兹白"]), {})


@unittest.skipUnless(skills.CATALOG.is_file(), "Run scripts/sync_theater_skills.py to build local data")
class GeneratedCatalogTests(unittest.TestCase):
    def test_coverage_and_budget(self):
        data = json.loads(skills.CATALOG.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], sync.VERSION)
        records = data["skills"]
        self.assertEqual(len(records), 131)
        output = skills.compact_skills([v["name"] for v in records.values()])
        self.assertEqual(len(output), len(records))
        self.assertTrue(all(len(text) <= 120 and "{param" not in text for text in output.values()))
        for entry in records.values():
            for slot in ("E", "Q"):
                self.assertTrue(any("冷却" in k for k in entry[slot]["seconds"]))
            if entry.get("reviewed"):
                self.assertIn(entry["reviewed"], output[entry["name"]])
        self.assertEqual({k for k,v in records.items() if "energy" not in v["Q"]}, {"mavuika", "skirk"})

    def test_priority_characters(self):
        got = skills.compact_skills(["兹白", "希诺宁", "叶洛亚", "娜维娅"])
        for key in got:
            self.assertIn("QCD15秒/60能量", got[key])
        self.assertIn("月转时隙持续15秒", got["兹白"])
        self.assertIn("延长1.7秒", got["兹白"])
        self.assertIn("转化≥2", got["希诺宁"])
        self.assertIn("少于2", got["希诺宁"])
        self.assertIn("采样激活15秒", got["希诺宁"])
        self.assertIn("21层", got["叶洛亚"])
        self.assertIn("Q持续20秒", got["叶洛亚"])
        self.assertIn("弹片持续300秒", got["娜维娅"])
        self.assertIn("支援炮击持续12秒", got["娜维娅"])

    def test_aliases_keep_input_keys_and_unknowns_stay_unknown(self):
        got = skills.compact_skills(["Zibai", "兹白", "旅行者·岩", "岩主", "TravelerGeo", "旅行者", "不存在"])
        self.assertEqual(got["Zibai"], got["兹白"])
        self.assertEqual(got["旅行者·岩"], got["岩主"])
        self.assertEqual(got["TravelerGeo"], got["岩主"])
        self.assertNotIn("旅行者", got)
        self.assertNotIn("不存在", got)
