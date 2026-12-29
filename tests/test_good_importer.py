"""
test_good_importer.py — good_importer.py 离线单元测试（无网络、无真实用户数据）。
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from pojun.importers.good_importer import (
    NameResolver,
    build_schema_sql,
    parse_good_payload,
    read_account_summary,
    write_import_to_sqlite,
)


def _sample_resolver(tmp_dir: Path) -> NameResolver:
    """使用合成测试映射表验证外部注入机制，不包含任何硬编码生产角色库。"""
    mapping = {
        "characters": {
            "AlphaUnit": {"zh": "测试角色甲", "en": "Alpha Unit"},
            "BetaUnit": {"zh": "测试角色乙", "en": "Beta Unit"},
        },
        "weapons": {
            "TestSword": {"zh": "测试长剑", "en": "Test Sword"},
        },
        "artifacts": {
            "TestSet": {"zh": "测试圣遗物套装", "en": "Test Artifact Set"},
        },
    }
    p = tmp_dir / "name_map.json"
    p.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    return NameResolver.from_json_file(p)


class TestGoodImporter(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.resolver = _sample_resolver(self.tmp_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_parse_good_v2_and_bilingual_mapping(self) -> None:
        payload = {
            "format": "GOOD",
            "version": 2,
            "source": "offline-test-v2",
            "characters": [
                {
                    "key": "AlphaUnit",
                    "level": 90,
                    "constellation": 2,
                    "ascension": 6,
                    "talent": {"auto": 9, "skill": 10, "burst": 10},
                }
            ],
            "weapons": [
                {
                    "key": "TestSword",
                    "level": 90,
                    "ascension": 6,
                    "refinement": 1,
                    "location": "AlphaUnit",
                    "lock": True,
                }
            ],
            "artifacts": [
                {
                    "setKey": "TestSet",
                    "slotKey": "flower",
                    "level": 20,
                    "rarity": 5,
                    "mainStatKey": "hp",
                    "location": "AlphaUnit",
                    "lock": True,
                    "substats": [
                        {"key": "critRate_", "value": 10.5},
                        {"key": "critDMG_", "value": 21.0},
                        {"key": "atk_", "value": 9.9},
                        {"key": "enerRech_", "value": 11.0},
                    ],
                }
            ],
        }
        res = parse_good_payload(payload, self.resolver)
        self.assertTrue(res.is_valid, res.issues)
        self.assertEqual(res.good_version, 2)
        self.assertEqual(res.characters[0].name_zh, "测试角色甲")
        self.assertEqual(res.characters[0].name_en, "Alpha Unit")
        self.assertEqual(res.weapons[0].location_name_zh, "测试角色甲")
        self.assertEqual(len(res.artifacts[0].substats), 4)

    def test_parse_good_v3_unactivated_and_level_100(self) -> None:
        payload = {
            "format": "GOOD",
            "version": 3,
            "source": "irminsul-test",
            "characters": [
                {
                    "key": "BetaUnit",
                    "level": 100,
                    "constellation": 6,
                    "ascension": 6,
                    "talent": {"auto": 10, "skill": 13, "burst": 13},
                    "element": "Hydro",
                }
            ],
            "artifacts": [
                {
                    "setKey": "TestSet",
                    "slotKey": "goblet",
                    "level": 0,
                    "rarity": 5,
                    "mainStatKey": "hydro_dmg_",
                    "location": "BetaUnit",
                    "lock": False,
                    "totalRolls": 4,
                    "astralMark": True,
                    "elixirCrafted": True,
                    "substats": [
                        {"key": "critRate_", "value": 3.9, "initialValue": 3.9},
                        {"key": "critDMG_", "value": 7.8, "initialValue": 7.8},
                        {"key": "hp_", "value": 5.8, "initialValue": 5.8},
                    ],
                    "unactivatedSubstats": [
                        {"key": "enerRech_", "value": 6.5, "initialValue": 6.5},
                    ],
                }
            ],
        }
        res = parse_good_payload(payload, self.resolver)
        self.assertTrue(res.is_valid, res.issues)
        self.assertEqual(res.characters[0].level, 100)
        self.assertEqual(res.characters[0].element, "Hydro")
        art = res.artifacts[0]
        self.assertTrue(art.astral_mark)
        self.assertTrue(art.elixir_crafted)
        self.assertEqual(art.total_rolls, 4)
        self.assertEqual(sum(1 for s in art.substats if s.unactivated), 1)

    def test_validation_catches_anomalies(self) -> None:
        bad_payload = {
            "format": "GOOD",
            "version": 3,
            "source": "bad-test",
            "characters": [
                {
                    "key": "AlphaUnit",
                    "level": 120,  # 非法等级
                    "constellation": 8,  # 非法命座
                    "ascension": 6,
                    "talent": {"auto": 1, "skill": 1, "burst": 1},
                }
            ],
            "artifacts": [
                {
                    "setKey": "TestSet",
                    "slotKey": "flower",
                    "level": 20,
                    "rarity": 5,
                    "mainStatKey": "atk_",  # 花位不可能为攻击%
                    "substats": [{"key": "critRate_", "value": 3.9}],
                },
                {
                    "setKey": "TestSet",
                    "slotKey": "sands",
                    "level": 20,
                    "rarity": 5,
                    "mainStatKey": "atk_",
                    "substats": [
                        {"key": "atk_", "value": 5.0},  # 与主词条重复
                        {"key": "critRate_", "value": -2.0},  # 负值
                    ],
                },
                {
                    "setKey": "TestSet",
                    "slotKey": "plume",
                    "level": 25,  # 超过 5★ 上限 20
                    "rarity": 5,
                    "mainStatKey": "atk",
                    "substats": [],
                },
            ],
        }
        res = parse_good_payload(bad_payload, self.resolver)
        self.assertFalse(res.is_valid)
        self.assertGreaterEqual(res.error_count, 4)

    def test_zero_hardcoding_fallback_unknown_key(self) -> None:
        payload = {
            "format": "GOOD",
            "version": 2,
            "source": "unknown-key-test",
            "characters": [
                {
                    "key": "FutureBrandNewChar",
                    "level": 80,
                    "constellation": 0,
                    "ascension": 5,
                    "talent": {"auto": 6, "skill": 8, "burst": 8},
                }
            ],
        }
        res = parse_good_payload(payload, self.resolver)
        self.assertTrue(res.is_valid)
        self.assertEqual(res.warning_count, 1)
        self.assertEqual(res.characters[0].key, "FutureBrandNewChar")
        self.assertEqual(res.characters[0].name_zh, "FutureBrandNewChar")
        self.assertEqual(res.characters[0].name_en, "Future Brand New Char")

    def test_sqlite_write_idempotency_and_summary(self) -> None:
        db_path = self.tmp_dir / "accounts.db"
        self.assertFalse(read_account_summary(db_path, "100000001")["exists"])
        self.assertIn("CREATE TABLE IF NOT EXISTS characters", build_schema_sql())

        payload = {
            "format": "GOOD",
            "version": 3,
            "source": "sqlite-test",
            "characters": [
                {
                    "key": "AlphaUnit",
                    "level": 90,
                    "constellation": 1,
                    "ascension": 6,
                    "talent": {"auto": 8, "skill": 9, "burst": 9},
                }
            ],
            "weapons": [
                {
                    "key": "TestSword",
                    "level": 90,
                    "ascension": 6,
                    "refinement": 3,
                    "location": "AlphaUnit",
                    "lock": True,
                }
            ],
            "artifacts": [
                {
                    "setKey": "TestSet",
                    "slotKey": "circlet",
                    "level": 20,
                    "rarity": 5,
                    "mainStatKey": "critRate_",
                    "location": "AlphaUnit",
                    "lock": True,
                    "substats": [{"key": "critDMG_", "value": 19.4}],
                }
            ],
        }
        res = parse_good_payload(payload, self.resolver)
        counts_first = write_import_to_sqlite(res, db_path, uid="100000001")
        self.assertEqual(counts_first, {"characters": 1, "weapons": 1, "artifacts": 1})

        # 重复写入应幂等替换，不产生重复行
        counts_second = write_import_to_sqlite(res, db_path, uid="100000001")
        self.assertEqual(counts_second, {"characters": 1, "weapons": 1, "artifacts": 1})

        summary = read_account_summary(db_path, "100000001")
        self.assertTrue(summary["exists"])
        self.assertEqual(summary["characters_count"], 1)
        self.assertEqual(summary["good_version"], 3)

        # 错误数据拒绝污染 accounts.db
        bad_res = parse_good_payload({"format": "WRONG", "version": 1}, self.resolver)
        with self.assertRaises(ValueError):
            write_import_to_sqlite(bad_res, db_path, uid="100000001")

        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute("SELECT COUNT(*) FROM characters WHERE uid='100000001'").fetchone()
            self.assertEqual(row[0], 1)
        finally:
            conn.close()

    def test_reverse_chinese_name_lookup(self) -> None:
        ckey, name_zh, name_en, matched = self.resolver.resolve("characters", "测试角色甲")
        self.assertTrue(matched)
        self.assertEqual(ckey, "AlphaUnit")
        self.assertEqual(name_zh, "测试角色甲")
        self.assertEqual(name_en, "Alpha Unit")


if __name__ == "__main__":
    unittest.main()
