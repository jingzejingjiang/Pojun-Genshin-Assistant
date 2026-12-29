"""v0.3.0 tests: Nightreign-style Season & Card Fingerprint DB + Manual Update/Select + Auto-Latest."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.sync_theater_season import main as sync_cli_main
from scripts.sync_theater_season import sync_from_json_file
from pojun.games.genshin_theater.season_db import (
    SeasonData,
    SeasonDatabase,
    StageEntry,
)
from pojun.games.genshin_theater.theater_decision import (
    RosterCharacter,
    TheaterRunState,
    advise_with_stage_lookup,
)


class TestSeasonDbAndCardLookup(unittest.TestCase):
    def test_auto_latest_default_and_manual_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = SeasonDatabase(seasons_dir=tmp)
            self.assertTrue(db.is_auto_latest)
            self.assertEqual(db.get_active_season().season_id, "2026-12")

            s33 = SeasonData(
                season_id="2026-12-hotfix",
                season_number=33,
                version="7.2",
                display_name="第33期 · 2026年12月修订 (v7.2)",
                elements=["Cryo", "Electro", "Geo"],
                stages=[
                    StageEntry(
                        stage_id="s33_act6_boss",
                        title_zh="第6幕 首领 · 黄金王兽",
                        act_range=[6],
                        is_boss=True,
                        waves=[["黄金王兽"]],
                        shield_elements=["Geo"],
                        counter_elements=["Geo"],
                        quick_tip="带岩系快速破狗头",
                    )
                ],
            )
            db.save_season(s33)
            self.assertTrue(db.is_auto_latest)
            self.assertEqual(db.get_active_season().season_id, "2026-12-hotfix")

            db.select_season("2026-12")
            self.assertFalse(db.is_auto_latest)
            db2 = SeasonDatabase(seasons_dir=tmp)
            self.assertFalse(db2.is_auto_latest)
            self.assertEqual(db2.get_active_season().season_id, "2026-12")

            db2.select_season(None)
            self.assertTrue(db2.is_auto_latest)
            self.assertEqual(db2.get_active_season().season_id, "2026-12-hotfix")

    def test_fixed_boss_act_autolock_without_ocr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = SeasonDatabase(seasons_dir=tmp)
            m3 = db.match_stage("", act=3)
            self.assertIsNotNone(m3)
            assert m3 is not None
            self.assertEqual(m3.matched_by, "boss_act_fixed")
            self.assertIn("实验性场力发生装置", m3.stage.title_zh)

            m6 = db.match_stage("", act=6)
            self.assertIsNotNone(m6)
            assert m6 is not None
            self.assertEqual(m6.matched_by, "boss_act_fixed")
            self.assertEqual(m6.confidence, 1.0)
            self.assertIn("算力", m6.stage.title_zh)

            m8 = db.match_stage("", act=8)
            self.assertIsNotNone(m8)
            assert m8 is not None
            self.assertIn("蕴光月守宫", m8.stage.title_zh)

            m10 = db.match_stage("", act=10)
            self.assertIsNotNone(m10)
            assert m10 is not None
            self.assertIn("贪食匿叶龙山王", m10.stage.title_zh)

    def test_nightreign_fuzzy_ocr_and_monster_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = SeasonDatabase(seasons_dir=tmp)
            m = db.match_stage("战斗事件 浊水幻灵群落", act=5)
            self.assertIsNotNone(m)
            assert m is not None
            self.assertEqual(m.stage.stage_id, "s32_norm_hydro_mimics")

            m2 = db.match_stage("", act=7, visible_monsters=["深渊咏者·渊火"])
            self.assertIsNotNone(m2)
            assert m2 is not None
            self.assertEqual(m2.stage.stage_id, "s32_norm_pyro_lectors")

            m3 = db.match_stage("Radiant Moongecko", act=8)
            self.assertIsNotNone(m3)
            assert m3 is not None
            self.assertEqual(m3.stage.stage_id, "s32_act8_boss")

    def test_noise_ocr_never_false_matches_stage_or_blessing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = SeasonDatabase(seasons_dir=tmp)
            for noisy in ("R", "★ ★ ★", "A", "12", "· • ★"):
                self.assertIsNone(db.match_stage(noisy, act=6), f"Unexpected match for {noisy!r}")
                self.assertIsNone(db.match_stage(noisy, act=5), f"Unexpected match for {noisy!r}")
            blessed = db.rank_blessing_cards(["R", "★ ★ ★"])
            self.assertTrue(all(item[1] is None for item in blessed))

    def test_card_ranking_avoids_immune_and_unbreakable_shield_traps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = SeasonDatabase(seasons_dir=tmp)
            cards = [
                "战斗事件 · 浊水幻灵群落",
                "战斗事件 · 渊火咏者双人组",
                "战斗事件 · 遗迹重机集群",
            ]
            rec = db.rank_event_cards(cards, act=5, available_elements=["Hydro"])
            self.assertEqual(rec.best_index, 2)
            self.assertIn("遗迹重机", rec.short_verdict)
            self.assertIn("极度危险", rec.detailed_reasoning)

    def test_blessing_card_ranking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = SeasonDatabase(seasons_dir=tmp)
            ranked = db.rank_blessing_cards(["未知普通卡", "奇妙助益 · 恢复耐力"])
            self.assertEqual(ranked[0][0], 1)

    def test_manual_sync_cli_and_macro_integration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_json = Path(tmp) / "custom_s34.json"
            src_json.write_text(
                json.dumps(
                    {
                        "season_id": "2026-12-s34",
                        "season_number": 34,
                        "version": "7.4",
                        "display_name": "第34期测试赛季",
                        "elements": ["Pyro", "Electro", "Dendro"],
                        "stages": [
                            {
                                "stage_id": "s34_act6_boss",
                                "title_zh": "第6幕 首领 · 秘源机兵",
                                "act_range": [6],
                                "is_boss": True,
                                "waves": [["秘源机兵"]],
                                "counter_elements": ["Pyro", "Dendro"],
                                "quick_tip": "破机制柱后爆发",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            seasons_dir = Path(tmp) / "seasons"
            s = sync_from_json_file(src_json, seasons_dir=seasons_dir)
            self.assertEqual(s.season_id, "2026-12-s34")

            rc = sync_cli_main(["--seasons-dir", str(seasons_dir), "--list"])
            self.assertEqual(rc, 0)

            db = SeasonDatabase(seasons_dir=seasons_dir)
            state = TheaterRunState(
                current_act=6,
                max_act=10,
                fantasia_flowers=120,
                roster=[
                    RosterCharacter(key="Arlecchino", vigor=2, is_carry=True, power_score=160.0),
                    RosterCharacter(key="Mavuika", vigor=2, is_carry=True, power_score=165.0),
                ],
            )
            dec = advise_with_stage_lookup(state, ocr_text="", db=db)
            self.assertIn("秘源机兵", dec.short_verdict)
            self.assertIn("Arlecchino", dec.short_verdict)
            self.assertIn("关卡查表命中", dec.detailed_reasoning)


if __name__ == "__main__":
    unittest.main()
