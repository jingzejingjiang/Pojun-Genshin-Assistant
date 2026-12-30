"""Adversarial persistence & GOOD import/export audit tests.

Covers:
1. Atomic temp-write + rename & crash safety (`TheaterBrainState`, `atomic_write_text`,
   `inventory_snapshot._prepare`).
2. Partial/corrupt JSON & SQLite recovery (`TheaterBrainState`, `LiveTheaterProgress`,
   `load_local_config`, `GameAccountStore`).
3. Windows UTF-8 BOM & Chinese path/content handling.
4. Schema version migration / forward- & backward-compatible loading.
5. GOOD v2/v3 validation edge cases (`NaN`/`Infinity`, negative `totalRolls`,
   duplicate entries, missing/extra fields, Chinese/English `NameResolver`,
   stale `unactivatedSubstats` on artifact upgrade merge).
6. Full GOOD round-trip fidelity (export -> re-import -> re-export -> diff == 0).
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pojun.brain_state import (
    BRAIN_STATE_SCHEMA_VERSION,
    ArtifactSummary,
    CharacterProfile,
    TheaterBrainState,
    import_good_json,
)
from pojun.core.storage import GameAccountStore, load_local_config
from pojun.games.genshin_theater.account_store import AccountStore, LiveTheaterProgress
from pojun.importers.good_importer import (
    NameResolver,
    parse_good_payload,
    write_import_to_sqlite,
)
from pojun.importers.inventory_snapshot import _prepare
from pojun.importers.local_good import merge_inventory


class TestAdversarialPersistence(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_brain_state_atomic_save_preserves_previous_on_replace_failure(self) -> None:
        state_path = self.root / "中文目录" / "剧诗进度.json"
        original = TheaterBrainState(uid_label="100000001", current_act=3, flowers=180, notes=["第一幕完成"])
        original.save(state_path)
        before_bytes = state_path.read_bytes()

        updated = TheaterBrainState(uid_label="100000001", current_act=7, flowers=40, notes=["准备第七幕"])
        with patch("pojun.core.storage.os.replace", side_effect=OSError("simulated power loss")):
            with self.assertRaises(OSError):
                updated.save(state_path)

        # Previous file is untouched and no orphan temp files remain.
        self.assertEqual(state_path.read_bytes(), before_bytes)
        leftovers = list(state_path.parent.glob("*.tmp"))
        self.assertEqual(leftovers, [])

    def test_brain_state_load_utf8_bom_and_schema_evolution(self) -> None:
        state_path = self.root / "bom_state.json"
        legacy_payload = {
            "uid_label": "100000002",
            "season_id": "2026-12",
            "current_act": 99,  # out-of-range -> clamped to max_act
            "max_act": 10,
            "flowers": -50,  # negative -> clamped to 0
            "active_blessings": None,
            "completed_acts": [1, 2, 3],
            "notes": ["旧版本存档", "含BOM"],
            "future_root_field": {"nested": True},  # extra unknown field
            "roster": {
                "Neuvillette": {
                    "key": "Neuvillette",
                    "name": "那维莱特",
                    "level": 90,
                    "constellation": 1,
                    "future_char_field": "ignore-me",
                    "artifacts": [
                        {
                            "set_key": "MarechausseeHunter",
                            "slot_key": "flower",
                            "main_stat": "hp",
                            "substats": "corrupt-not-dict",
                            "future_art_field": 123,
                        }
                    ],
                },
                "BadEntry": "not-a-dict",
            },
        }
        state_path.write_bytes(json.dumps(legacy_payload, ensure_ascii=False).encode("utf-8-sig"))

        loaded = TheaterBrainState.load(state_path)
        self.assertEqual(loaded.schema_version, BRAIN_STATE_SCHEMA_VERSION)
        self.assertEqual(loaded.current_act, 10)
        self.assertEqual(loaded.flowers, 0)
        self.assertEqual(loaded.active_blessings, [])
        self.assertEqual(loaded.completed_acts, [1, 2, 3])
        self.assertIn("Neuvillette", loaded.roster)
        self.assertNotIn("BadEntry", loaded.roster)
        self.assertEqual(loaded.roster["Neuvillette"].artifacts[0].substats, {})

    def test_brain_state_load_rejects_corrupt_and_non_object_json(self) -> None:
        bad_json = self.root / "bad.json"
        bad_json.write_text("{truncated", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            TheaterBrainState.load(bad_json)

        list_json = self.root / "list.json"
        list_json.write_text("[1, 2, 3]", encoding="utf-8")
        with self.assertRaises(ValueError):
            TheaterBrainState.load(list_json)

    def test_brain_state_import_good_utf8_bom(self) -> None:
        gp = self.root / "bom_good.json"
        payload = {
            "format": "GOOD",
            "version": 3,
            "characters": [{"key": "Furina", "level": 90, "constellation": 2}],
            "weapons": [],
            "artifacts": [],
        }
        gp.write_bytes(json.dumps(payload).encode("utf-8-sig"))
        st = import_good_json(gp)
        self.assertIn("Furina", st.roster)
        self.assertEqual(st.roster["Furina"].constellation, 2)

    def test_live_progress_mid_run_resume_and_corrupt_field_sanitization(self) -> None:
        db = self.root / "accounts.db"
        store = AccountStore(db)
        uid, season = "100000001", "2026-12"

        # Save mid-run state and reopen a fresh AccountStore instance (simulates exit & restart).
        store.save_live_progress(
            LiveTheaterProgress(
                uid=uid,
                season_id=season,
                current_act=6,
                max_act=10,
                fantasia_flowers=215,
                vigor_map={"Furina": 1, "Neuvillette": 0},
                active_blessings=["蒸腾祝福"],
                mystery_caches=["角色邀约"],
            )
        )
        restarted = AccountStore(db)
        resumed = restarted.get_live_progress(uid=uid, season_id=season)
        self.assertIsNotNone(resumed)
        assert resumed is not None
        self.assertEqual(resumed.current_act, 6)
        self.assertEqual(resumed.fantasia_flowers, 215)
        self.assertEqual(resumed.vigor_map, {"Furina": 1, "Neuvillette": 0})
        self.assertEqual(resumed.active_blessings, ["蒸腾祝福"])

        # Corrupt field types inside a valid JSON object must not crash get_live_progress.
        corrupt_row = json.dumps(
            {
                "uid": uid,
                "season_id": season,
                "current_act": "not-an-int",
                "max_act": 0,
                "fantasia_flowers": -99,
                "vigor_map": ["invalid"],
                "active_blessings": None,
                "mystery_caches": "also-invalid",
            }
        )
        restarted.save_live_state_json(uid=uid, season_id=season, state_json=corrupt_row)
        recovered = restarted.get_live_progress(uid=uid, season_id=season)
        self.assertIsNotNone(recovered)
        assert recovered is not None
        self.assertEqual(recovered.current_act, 1)
        self.assertEqual(recovered.max_act, 1)
        self.assertEqual(recovered.fantasia_flowers, 0)
        self.assertEqual(recovered.vigor_map, {})
        self.assertEqual(recovered.active_blessings, [])
        self.assertEqual(recovered.mystery_caches, [])

        # Truncated JSON row returns None instead of crashing.
        restarted.save_live_state_json(uid=uid, season_id=season, state_json='{"current_act": 4')
        self.assertIsNone(restarted.get_live_progress(uid=uid, season_id=season))

    def test_corrupt_sqlite_db_is_quarantined_and_reinitialized(self) -> None:
        db = self.root / "accounts.db"
        db.write_bytes(b"NOT A SQLITE DATABASE" * 16)
        store = GameAccountStore(db, game_id="genshin_theater")
        self.assertIn("live_run_state", store.list_tables())
        quarantined = list(self.root.glob("accounts.db.corrupt.*"))
        self.assertEqual(len(quarantined), 1)
        self.assertTrue(quarantined[0].read_bytes().startswith(b"NOT A SQLITE DATABASE"))

    def test_load_local_config_bom_and_corrupt_quarantine(self) -> None:
        cfg = self.root / "config.json"
        cfg.write_bytes(json.dumps({"DEEPSEEK_MODEL": "deepseek-chat"}).encode("utf-8-sig"))
        loaded = load_local_config(cfg)
        self.assertEqual(loaded["DEEPSEEK_MODEL"], "deepseek-chat")

        cfg.write_text("{broken", encoding="utf-8")
        self.assertEqual(load_local_config(cfg), {})
        self.assertEqual(len(list(self.root.glob("config.json.corrupt.*"))), 1)

    def test_inventory_snapshot_prepare_cleans_temp_on_replace_failure(self) -> None:
        inventory = {
            "characters": [
                {"key": "AlphaUnit", "level": 90, "constellation": 1, "ascension": 6,
                 "talent": {"auto": 9, "skill": 9, "burst": 9}}
            ],
            "weapons": [
                {"key": "TestSword", "level": 90, "ascension": 6, "refinement": 1, "location": "AlphaUnit"}
            ],
            "artifacts": [
                {"setKey": "TestSet", "slotKey": "flower", "level": 20, "rarity": 5,
                 "mainStatKey": "hp", "location": "AlphaUnit",
                 "substats": [{"key": "critRate_", "value": 10.5}]}
            ],
        }
        src = self.root / "source.json"
        src.write_text("{}", encoding="utf-8")
        with patch("pojun.importers.inventory_snapshot.os.replace", side_effect=OSError("disk locked")):
            with self.assertRaises(OSError):
                _prepare(self.root, "100000001", "convertible", src, inventory, write=True)
        dest_dir = self.root / "imports" / "100000001"
        self.assertEqual(list(dest_dir.glob("*.tmp")), [])
        self.assertEqual(list(dest_dir.glob("GOOD_snapshot_*.json")), [])


class TestAdversarialGoodImportExport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.resolver = NameResolver(
            characters={
                "Furina": {"zh": "芙宁娜", "en": "Furina"},
                "Neuvillette": {"zh": "那维莱特", "en": "Neuvillette"},
            },
            weapons={
                "SplendorOfTranquilWaters": {"zh": "静水流涌之辉", "en": "Splendor of Tranquil Waters"},
            },
            artifacts={
                "GoldenTroupe": {"zh": "黄金剧团", "en": "Golden Troupe"},
            },
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_rejects_nan_infinity_and_negative_total_rolls(self) -> None:
        for bad_val in (float("nan"), float("inf"), float("-inf")):
            payload = {
                "format": "GOOD",
                "version": 3,
                "source": "adv-test",
                "characters": [],
                "weapons": [],
                "artifacts": [
                    {
                        "setKey": "GoldenTroupe",
                        "slotKey": "flower",
                        "level": 20,
                        "rarity": 5,
                        "mainStatKey": "hp",
                        "substats": [{"key": "critRate_", "value": bad_val}],
                    }
                ],
            }
            res = parse_good_payload(payload, self.resolver)
            self.assertFalse(res.is_valid, f"Expected NaN/Inf {bad_val!r} to be rejected")

        # Negative totalRolls rejected
        neg_rolls_payload = {
            "format": "GOOD",
            "version": 3,
            "source": "adv-test",
            "characters": [],
            "weapons": [],
            "artifacts": [
                {
                    "setKey": "GoldenTroupe",
                    "slotKey": "flower",
                    "level": 20,
                    "rarity": 5,
                    "mainStatKey": "hp",
                    "totalRolls": -3,
                    "substats": [{"key": "critRate_", "value": 7.0}],
                }
            ],
        }
        res = parse_good_payload(neg_rolls_payload, self.resolver)
        self.assertFalse(res.is_valid)
        self.assertTrue(any("totalRolls" in i.path for i in res.issues))

    def test_chinese_key_reverse_mapping_and_unmatched_key_preserved(self) -> None:
        payload = {
            "format": "GOOD",
            "version": 3,
            "source": "zh-test",
            "characters": [
                {
                    "key": "芙宁娜",
                    "level": 90,
                    "constellation": 2,
                    "ascension": 6,
                    "talent": {"auto": 6, "skill": 10, "burst": 10},
                },
                {
                    "key": "UnknownNewUnit",
                    "level": 80,
                    "constellation": 0,
                    "ascension": 5,
                    "talent": {"auto": 1, "skill": 8, "burst": 8},
                },
            ],
            "weapons": [
                {
                    "key": "静水流涌之辉",
                    "level": 90,
                    "ascension": 6,
                    "refinement": 1,
                    "location": "芙宁娜",
                    "lock": True,
                }
            ],
            "artifacts": [],
        }
        res = parse_good_payload(payload, self.resolver)
        self.assertTrue(res.is_valid, res.issues)
        self.assertEqual(res.characters[0].key, "Furina")
        self.assertEqual(res.characters[0].name_zh, "芙宁娜")
        self.assertEqual(res.characters[1].key, "UnknownNewUnit")
        self.assertEqual(res.weapons[0].key, "SplendorOfTranquilWaters")
        self.assertEqual(res.weapons[0].location_key, "Furina")

    def test_merge_inventory_clears_stale_unactivated_substats_on_upgrade(self) -> None:
        base = {
            "format": "GOOD",
            "version": 3,
            "characters": [],
            "weapons": [],
            "artifacts": [
                {
                    "id": "art-1",
                    "setKey": "GoldenTroupe",
                    "slotKey": "flower",
                    "level": 0,
                    "rarity": 5,
                    "mainStatKey": "hp",
                    "location": "Furina",
                    "lock": True,
                    "substats": [
                        {"key": "critRate_", "value": 3.5},
                        {"key": "critDMG_", "value": 7.0},
                        {"key": "hp_", "value": 4.7},
                    ],
                    "unactivatedSubstats": [{"key": "enerRech_", "value": 5.2}],
                }
            ],
        }
        incoming = {
            "format": "GOOD",
            "version": 3,
            "characters": [],
            "weapons": [],
            "artifacts": [
                {
                    "id": "art-1",
                    "setKey": "GoldenTroupe",
                    "slotKey": "flower",
                    "level": 20,
                    "rarity": 5,
                    "mainStatKey": "hp",
                    "location": "Furina",
                    "lock": True,
                    "substats": [
                        {"key": "critRate_", "value": 10.5},
                        {"key": "critDMG_", "value": 21.0},
                        {"key": "hp_", "value": 9.9},
                        {"key": "enerRech_", "value": 5.2},
                    ],
                }
            ],
        }
        merged = merge_inventory(base, incoming)
        self.assertNotIn("unactivatedSubstats", merged["artifacts"][0])
        res = parse_good_payload(merged, self.resolver)
        self.assertTrue(res.is_valid, res.issues)

    def test_full_good_v3_roundtrip_diff_zero(self) -> None:
        db = self.root / "accounts.db"
        uid = "100000001"
        original = {
            "format": "GOOD",
            "version": 3,
            "source": "Pojun-Genshin-Assistant",
            "characters": [
                {
                    "key": "Furina",
                    "level": 90,
                    "constellation": 2,
                    "ascension": 6,
                    "talent": {"auto": 6, "skill": 10, "burst": 10},
                    "element": "Hydro",
                },
                {
                    "key": "Neuvillette",
                    "level": 100,
                    "constellation": 1,
                    "ascension": 6,
                    "talent": {"auto": 10, "skill": 9, "burst": 9},
                    "element": "Hydro",
                },
            ],
            "weapons": [
                {
                    "key": "SplendorOfTranquilWaters",
                    "level": 90,
                    "ascension": 6,
                    "refinement": 1,
                    "location": "Furina",
                    "lock": True,
                    "id": "w-1",
                }
            ],
            "artifacts": [
                {
                    "setKey": "GoldenTroupe",
                    "slotKey": "flower",
                    "level": 20,
                    "rarity": 5,
                    "mainStatKey": "hp",
                    "location": "Furina",
                    "lock": True,
                    "substats": [
                        {"key": "critRate_", "value": 10.5, "initialValue": 3.5},
                        {"key": "critDMG_", "value": 21.0, "initialValue": 7.0},
                        {"key": "hp_", "value": 9.9, "initialValue": 4.7},
                    ],
                    "unactivatedSubstats": [
                        {"key": "enerRech_", "value": 5.2, "initialValue": 5.2}
                    ],
                    "totalRolls": 8,
                    "astralMark": True,
                    "elixirCrafted": True,
                    "id": "a-1",
                }
            ],
        }

        parsed1 = parse_good_payload(original, self.resolver)
        self.assertTrue(parsed1.is_valid, parsed1.issues)
        write_import_to_sqlite(parsed1, db, uid)

        store = AccountStore(db)
        store.refresh_account_on_login(uid=uid, characters=[])
        export1 = store.export_account_good(uid, version=3)

        # Exact schema compliance
        self.assertEqual(export1["format"], "GOOD")
        self.assertEqual(export1["version"], 3)
        self.assertEqual(export1["source"], "Pojun-Genshin-Assistant")
        self.assertEqual(export1, original)

        # Re-import -> re-export -> diff == 0
        parsed2 = parse_good_payload(export1, self.resolver)
        self.assertTrue(parsed2.is_valid, parsed2.issues)
        write_import_to_sqlite(parsed2, db, uid)
        export2 = store.export_account_good(uid, version=3)
        self.assertEqual(export2, export1)


if __name__ == "__main__":
    unittest.main()
