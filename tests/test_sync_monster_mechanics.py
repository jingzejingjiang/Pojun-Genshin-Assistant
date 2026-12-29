"""Unit tests for scripts/sync_monster_mechanics.py resistance & shield-state parsing."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sync_monster_mechanics as smm  # noqa: E402


def _make_page(title: str, wikitext: str, revid: int = 123456) -> dict:
    return {
        "title": title,
        "pageid": 1,
        "revid": revid,
        "timestamp": "2026-10-01T00:00:00Z",
        "content": wikitext,
    }


class SyncMonsterMechanicsParserTests(unittest.TestCase):
    def test_legatus_golem_separates_shield_res_from_permanent_high_res(self):
        wikitext = """{{怪物信息栏
|怪物名称=魔像督军
|元素属性=岩
|怪物类别=BOSS
|怪物分类=异种魔兽
|怪物类型=魔像
|TAG=护盾、创造
|实装版本=4.6
|抗性状态=入战
|物抗=210%
|火抗=210%
|水抗=210%
|冰抗=210%
|雷抗=210%
|风抗=210%
|岩抗=210%
|草抗=210%
|抗性状态2=护甲
|物抗2=70%
|火抗2=70%
|水抗2=70%
|冰抗2=70%
|雷抗2=70%
|风抗2=70%
|岩抗2=70%
|草抗2=70%
|抗性状态3=护甲（深境螺旋）
|物抗3=90%
|火抗3=90%
|水抗3=90%
|冰抗3=90%
|雷抗3=90%
|风抗3=90%
|岩抗3=90%
|草抗3=90%
|抗性状态4=破甲
|物抗4=-70%
|火抗4=-70%
|水抗4=-70%
|冰抗4=-70%
|雷抗4=-70%
|风抗4=-70%
|岩抗4=-70%
|草抗4=-70%
|盾值=32单位{{颜色|岩|岩}}、6次（谐振器）
|护盾类型=附着甲、次数盾
}}"""
        entry = smm.parse_monster_page("魔像督军", _make_page("魔像督军", wikitext, revid=631827), "2026-12-29T01:00:00Z")
        self.assertIsNotNone(entry)
        assert entry is not None

        # Provenance preserved
        self.assertEqual(entry["revid"], 631827)
        self.assertEqual(entry["page_timestamp"], "2026-10-01T00:00:00Z")
        self.assertEqual(entry["fetched_at"], "2026-12-29T01:00:00Z")
        self.assertTrue(entry["source_url"].startswith("https://wiki.biligame.com/ys/"))

        # Shielded RES separated; 210% must NOT appear as permanent high_res or immune
        self.assertNotIn("immune", entry)
        self.assertNotIn("high_res", entry)
        self.assertEqual(entry["shield_res"]["Pyro"], 210)
        self.assertEqual(entry["shield_res_state"], "入战")
        self.assertEqual(entry["resistances"]["Pyro"], 70)
        self.assertEqual(len(entry["res_states"]), 4)
        self.assertEqual(entry["res_states"][3]["state"], "破甲")
        self.assertEqual(entry["res_states"][3]["resistances"]["Pyro"], -70)
        self.assertEqual(entry["shield_type"], "附着甲、次数盾")
        self.assertEqual(entry["shield_value"], "32单位岩、6次（谐振器）")
        self.assertIn("入战:全抗210%", entry["state_notes"])
        self.assertIn("破甲:全抗-70%", entry["state_notes"])

    def test_emperor_of_fire_and_iron_uses_base_state_for_resistances(self):
        wikitext = """{{怪物信息栏
|怪物名称=铁甲熔火帝皇
|元素属性=无、火
|怪物类别=BOSS
|抗性状态=常态
|物抗=10%
|火抗=60%
|水抗=10%
|冰抗=10%
|雷抗=10%
|风抗=10%
|岩抗=10%
|草抗=10%
|抗性状态2=护甲
|物抗2=70%
|火抗2=120%
|水抗2=70%
|冰抗2=70%
|雷抗2=70%
|风抗2=70%
|岩抗2=70%
|草抗2=70%
|盾值=16单位{{颜色|火|火}}（熔火双角）
|护盾类型=附着甲
|抗性备注=当'''【熔火双角】'''存在时，全抗性提高60%
|TAG=护甲
}}"""
        entry = smm.parse_monster_page("铁甲熔火帝皇", _make_page("铁甲熔火帝皇", wikitext), "2026-12-29T01:00:00Z")
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry["base_res"]["Pyro"], 60)
        self.assertEqual(entry["resistances"]["Pyro"], 60)
        self.assertEqual(entry["resistances"]["Hydro"], 10)
        self.assertEqual(entry["shield_res"]["Pyro"], 120)
        self.assertEqual(entry["shield_res"]["Hydro"], 70)
        self.assertNotIn("high_res", entry)
        self.assertIn("熔火双角", entry["res_notes"])

    def test_multi_value_br_cells_like_millennial_pearl_seahorse(self):
        wikitext = """{{怪物信息栏
|怪物名称=千年珍珠骏麟
|怪物类别=BOSS
|物抗={{颜色|红|210%}}<br>10%<br>{{颜色|红|70%}}
|火抗={{颜色|红|210%}}<br>10%<br>{{颜色|红|70%}}
|水抗={{颜色|红|210%}}<br>10%<br>{{颜色|红|70%}}
|冰抗={{颜色|红|210%}}<br>10%<br>{{颜色|红|70%}}
|雷抗={{颜色|红|260%}}<br>{{颜色|红|60%}}<br>{{颜色|红|120%}}
|风抗={{颜色|红|210%}}<br>10%<br>{{颜色|红|70%}}
|岩抗={{颜色|红|210%}}<br>10%<br>{{颜色|红|70%}}
|草抗={{颜色|红|210%}}<br>10%<br>{{颜色|红|70%}}
|备注=登场期间，全抗性提高200%。<br>'''异海珍珠'''存在期间，全抗性提高60%。
}}"""
        entry = smm.parse_monster_page("千年珍珠骏麟", _make_page("千年珍珠骏麟", wikitext), "2026-12-29T01:00:00Z")
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry["resistances"]["Physical"], 10)
        self.assertEqual(entry["resistances"]["Electro"], 60)
        self.assertEqual(entry["shield_res"]["Physical"], 210)
        self.assertEqual(entry["shield_res"]["Electro"], 260)
        self.assertNotIn("high_res", entry)
        self.assertIn("多状态抗性", entry["state_notes"])
        self.assertIn("异海珍珠", entry["res_notes"])

    def test_standard_immune_monster_unchanged(self):
        wikitext = """{{怪物信息栏
|怪物名称=火史莱姆
|自身附着属性=火
|怪物类别=普通敌人
|物抗=10%
|火抗={{颜色|红1|免}}
|水抗=10%
|冰抗=10%
|雷抗=10%
|风抗=10%
|岩抗=10%
|草抗=10%
}}"""
        entry = smm.parse_monster_page("火史莱姆", _make_page("火史莱姆", wikitext), "2026-12-29T01:00:00Z")
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry["immune"], ["Pyro"])
        self.assertEqual(entry["resistances"]["Pyro"], "immune")
        self.assertNotIn("shield_res", entry)
        self.assertNotIn("res_states", entry)

    def test_single_shielded_state_does_not_set_permanent_high_res(self):
        wikitext = """{{怪物信息栏
|怪物名称=测试护盾体
|抗性状态=护甲
|物抗=210%
|火抗=210%
}}"""
        entry = smm.parse_monster_page("测试护盾体", _make_page("测试护盾体", wikitext), "2026-12-29T01:00:00Z")
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry["shield_res"]["Physical"], 210)
        self.assertNotIn("high_res", entry)
        self.assertIn("非永久常态", entry["state_notes"])

    def test_synced_json_has_full_provenance(self):
        path = ROOT / "assets" / "wiki" / "monster_mechanics.json"
        if not path.is_file():
            self.skipTest("monster_mechanics.json missing")
        data = json.loads(path.read_text(encoding="utf-8"))
        monsters = data.get("monsters", {})
        self.assertGreaterEqual(len(monsters), 16)
        for name, rec in monsters.items():
            with self.subTest(monster=name):
                self.assertTrue(rec.get("source_url", "").startswith("https://wiki.biligame.com/ys/"))
                self.assertTrue(rec.get("revid"))
                self.assertTrue(rec.get("page_timestamp"))
                self.assertTrue(rec.get("fetched_at"))


if __name__ == "__main__":
    unittest.main()
