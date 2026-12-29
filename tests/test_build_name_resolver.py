"""
test_build_name_resolver.py — build_name_resolver.py 离线单元测试。

全部使用内存/临时目录合成数据，无任何网络请求或硬编码演示角色名单。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pojun.importers.build_name_resolver import build_name_map, main, to_good_key
from pojun.importers.good_importer import NameResolver


class TestBuildNameResolver(unittest.TestCase):
    def test_to_good_key_normalization(self) -> None:
        self.assertEqual(to_good_key("Sample Blade-Of Testing"), "SampleBladeOfTesting")
        self.assertEqual(to_good_key("alpha_unit"), "AlphaUnit")

    def test_build_from_enka_format_and_traveler_variants(self) -> None:
        enka_chars = {
            "10000005-504": {"Element": "Wind", "NameTextMapHash": 1001},
            "10000007-706": {"Element": "Water", "NameTextMapHash": 1001},
            "10000901": {"Element": "Fire", "NameTextMapHash": 1002},
        }
        loc_json = {
            "zh-CN": {"1001": "旅行者", "1002": "合成角色甲", "2001": "合成长剑", "3001": "合成圣遗物套"},
            "en": {"1001": "Traveler", "1002": "Synth Alpha", "2001": "Synth Sword", "3001": "Synth Artifact Set"},
        }
        weapons = [
            {"id": "11401", "NameTextMapHash": 2001},
        ]
        artifacts = {
            "SynthSet": {"NameTextMapHash": 3001},
        }
        aliases = {
            "characters": {"SynthAlpha": ["甲角色", "SA"]},
            "weapons": {"SynthSword": ["测试剑"]},
        }

        name_map, report = build_name_map(
            enka_characters=enka_chars,
            loc_json=loc_json,
            weapons_data=weapons,
            artifacts_data=artifacts,
            aliases_data=aliases,
            schema_version="2026.12.1",
            source_mode="offline",
        )

        self.assertTrue(report.is_clean)
        self.assertEqual(report.schema_version, "2026.12.1")
        self.assertEqual(report.characters_count, 3)
        self.assertEqual(report.weapons_count, 1)
        self.assertEqual(report.artifacts_count, 1)
        self.assertEqual(report.aliases_count, 3)

        self.assertIn("TravelerAnemo", name_map["characters"])
        self.assertEqual(name_map["characters"]["TravelerAnemo"]["zh"], "旅行者（风）")
        self.assertIn("TravelerHydro", name_map["characters"])
        self.assertEqual(name_map["characters"]["TravelerHydro"]["zh"], "旅行者（水）")
        self.assertEqual(name_map["characters"]["SynthAlpha"]["aliases"], ["甲角色", "SA"])

    def test_report_detects_duplicates_and_missing_zh(self) -> None:
        enka_chars = {
            "10000901": {"Element": "Fire", "NameTextMapHash": 1001},
            "10000902": {"Element": "Fire", "NameTextMapHash": 1001},  # 重复映射到相同 key
            "10000903": {"Element": "Ice", "NameTextMapHash": 1002},  # 缺少中文
        }
        loc_json = {
            "zh-CN": {"1001": "重名测试"},
            "en": {"1001": "Dup Unit", "1002": "Missing Zh Unit"},
        }
        _, report = build_name_map(enka_characters=enka_chars, loc_json=loc_json)

        self.assertFalse(report.is_clean)
        self.assertEqual(len(report.duplicate_keys), 1)
        self.assertEqual(report.duplicate_keys[0]["key"], "DupUnit")
        self.assertEqual(len(report.missing_zh), 1)
        self.assertEqual(report.missing_zh[0]["key"], "MissingZhUnit")

    def test_cli_offline_roundtrip_with_good_importer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            chars_p = td / "characters.json"
            loc_p = td / "loc.json"
            out_p = td / "name_map_zh_en.json"
            rep_p = td / "report.json"

            chars_p.write_text(
                json.dumps({"10000910": {"Element": "Electro", "NameTextMapHash": 5001}}),
                encoding="utf-8",
            )
            loc_p.write_text(
                json.dumps(
                    {"zh-CN": {"5001": "离线测试角色"}, "en": {"5001": "Offline Test Unit"}},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            rc = main(
                [
                    "--characters-json",
                    str(chars_p),
                    "--loc-json",
                    str(loc_p),
                    "--version",
                    "2026.12.test",
                    "--output",
                    str(out_p),
                    "--report-json",
                    str(rep_p),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_p.exists())
            self.assertTrue(rep_p.exists())

            resolver = NameResolver.from_json_file(out_p)
            ckey, zh, en, matched = resolver.resolve("characters", "离线测试角色")
            self.assertTrue(matched)
            self.assertEqual(ckey, "OfflineTestUnit")
            self.assertEqual(zh, "离线测试角色")
            self.assertEqual(en, "Offline Test Unit")


if __name__ == "__main__":
    unittest.main()
