"""Regression tests for P0 elemental immunity gate, partial-enemy _same_battle, and Act 4 defense replay."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pojun.games.genshin_theater import online_choice as oc
from pojun.games.genshin_theater.rotation_memory import RotationMemory

ROOT = Path(__file__).resolve().parents[1]


class _FakeAnalyst:
    def __init__(self):
        self.base_url = "https://example.invalid/v1"
        self.model = "auto/deepseek-v4.1-flash"
        self.provider = "deepseek"
        self.api_key = "test-key"

    def _parse_json_content(self, text: str) -> dict:
        return json.loads(text)


class ImmunityAndReplayTests(unittest.TestCase):
    def test_mechanics_covers_all_slimes_specters_hypostases(self):
        index = json.loads((ROOT / "models/monsters/index.json").read_text(encoding="utf-8-sig"))
        mechanics = json.loads((ROOT / "models/monsters/mechanics.json").read_text(encoding="utf-8"))
        for prefix in ("UI_MonsterIcon_Slime_", "UI_MonsterIcon_Sylph_", "UI_MonsterIcon_Effigy_"):
            expected = sorted(k for k in index if k.startswith(prefix))
            self.assertTrue(expected)
            for key in expected:
                with self.subTest(key=key):
                    self.assertIn(key, mechanics)
                    self.assertTrue(mechanics[key].get("immune"))
        self.assertEqual(mechanics["UI_MonsterIcon_Lava_Liquid"]["high_res"]["Pyro"], 70)

    def test_ask_team_blocks_pyro_carry_against_pyro_slime_and_retries(self):
        available = {
            "阿蕾奇诺": {"level": 90, "vigor": 2, "element": "Pyro"},
            "行秋": {"level": 90, "vigor": 2, "element": "Hydro"},
            "希格雯": {"level": 90, "vigor": 2, "element": "Hydro"},
            "娜维娅": {"level": 90, "vigor": 2, "element": "Geo"},
            "哥伦比娅": {"level": 90, "vigor": 2, "element": "Hydro"},
            "叶洛亚": {"level": 90, "vigor": 2, "element": "Geo"},
            "兹白": {"level": 90, "vigor": 2, "element": "Geo"},
        }
        facts = {
            "act": 4,
            "enemies": ["熔岩游像·流燃体", "火史莱姆"],
            "available": available,
        }
        replies = [
            {"team": ["阿蕾奇诺", "行秋", "希格雯", "娜维娅"], "reason": "火水蒸发配岩结晶抗火敌"},
            {"team": ["哥伦比娅", "行秋", "叶洛亚", "兹白"], "reason": "水岩避开火免疫"},
        ]
        seen = []
        metrics = {}

        def fake_ask(analyst, prompt, data, m=None, *, timeout=None):
            seen.append(data)
            return replies.pop(0)

        with patch.object(oc, "_ask_json", side_effect=fake_ask):
            team, _, _ = oc.ask_team(_FakeAnalyst(), facts, metrics)
        self.assertEqual(team, ["哥伦比娅", "行秋", "叶洛亚", "兹白"])
        self.assertIn("火史莱姆", seen[1]["correction"])
        self.assertIn("immunity_rejected", metrics)

    def test_team_roles_come_from_the_plan_not_slot_or_element_count(self):
        names = list("甲乙丙丁戊")
        cards = {n:dict(element=el,vigor=1) for n,el in zip(names,["Pyro","Pyro","Hydro","Geo","Geo"])}
        facts = dict(available=cards,enemies=["火史莱姆"])
        with patch.object(oc,"_ask_json",return_value=dict(team=names[:4],primary="丙")) as request:
            self.assertEqual(oc.ask_team(_FakeAnalyst(),facts)[0],names[:4])
            request.assert_called_once()
        replies = [dict(team=names[:4],primary="乙"),dict(team=names[:4],primary="丙")]
        with patch.object(oc,"_ask_json",side_effect=replies) as request:
            self.assertEqual(oc.ask_team(_FakeAnalyst(),facts)[0],names[:4])
            self.assertEqual(request.call_count,2)

    def test_ask_team_raises_if_retry_still_violates_immunity(self):
        available = {
            "阿蕾奇诺": {"level": 90, "vigor": 2, "element": "Pyro"},
            "行秋": {"level": 90, "vigor": 2, "element": "Hydro"},
            "希格雯": {"level": 90, "vigor": 2, "element": "Hydro"},
            "娜维娅": {"level": 90, "vigor": 2, "element": "Geo"},
            "哥伦比娅": {"level": 90, "vigor": 2, "element": "Hydro"},
        }
        facts = {"act": 4, "enemies": ["大型火史莱姆"], "available": available}
        bad = {"team": ["阿蕾奇诺", "行秋", "希格雯", "娜维娅"], "reason": "强行火C"}
        with patch.object(oc, "_ask_json", return_value=bad):
            with self.assertRaisesRegex(ValueError, "免疫"):
                oc.ask_team(_FakeAnalyst(), facts, {})

    def test_ask_team_blocks_pyro_lead_against_high_pyro_res_lava_liquid(self):
        available = {
            "阿蕾奇诺": {"level": 90, "vigor": 2, "element": "Pyro"},
            "行秋": {"level": 90, "vigor": 2, "element": "Hydro"},
            "希格雯": {"level": 90, "vigor": 2, "element": "Hydro"},
            "娜维娅": {"level": 90, "vigor": 2, "element": "Geo"},
            "哥伦比娅": {"level": 90, "vigor": 2, "element": "Hydro"},
            "叶洛亚": {"level": 90, "vigor": 2, "element": "Geo"},
            "兹白": {"level": 90, "vigor": 2, "element": "Geo"},
        }
        facts = {"act": 4, "enemies": ["熔岩游像·流燃体", ""], "available": available}
        replies = [
            {"team": ["阿蕾奇诺", "行秋", "希格雯", "娜维娅"], "reason": "火水蒸发"},
            {"team": ["娜维娅", "行秋", "希格雯", "哥伦比娅"], "reason": "岩水主攻避开高火抗"},
        ]
        with patch.object(oc, "_ask_json", side_effect=replies):
            team, _, _ = oc.ask_team(_FakeAnalyst(), facts, {})
        self.assertEqual(team[0], "娜维娅")

    def test_same_battle_preserves_partial_enemies_and_rejects_conflict(self):
        base = {
            "act": 4,
            "enemies": ["熔岩游像·流燃体", ""],
            "star_seconds": 180,
            "objective": "守护镇石",
            "available": {"行秋": {"vigor": 2}},
        }
        self.assertTrue(oc._same_battle(base, dict(base)))
        self.assertFalse(oc._same_battle(base, dict(base, enemies=["熔岩游像·流燃体", "火史莱姆"])))
        self.assertFalse(oc._same_battle(base, dict(base, enemies=["", ""])))
        self.assertFalse(oc._same_battle(base, dict(base, enemies=["冰史莱姆", ""])))

    def test_ask_team_blocks_non_lead_high_res_carry_slot4(self):
        available = {
            "哥伦比娅": {"level": 95, "vigor": 2, "element": "Hydro"},
            "希格雯": {"level": 80, "vigor": 2, "element": "Hydro"},
            "娜维娅": {"level": 90, "vigor": 1, "element": "Geo"},
            "阿蕾奇诺": {"level": 90, "vigor": 1, "element": "Pyro"},
            "行秋": {"level": 80, "vigor": 2, "element": "Hydro"},
            "叶洛亚": {"level": 90, "vigor": 1, "element": "Geo"},
        }
        facts = {"act": 4, "title": "战斗·守护桥段", "enemies": ["熔岩游像·流燃体", ""], "available": available}
        replies = [
            {"team": ["哥伦比娅", "希格雯", "娜维娅", "阿蕾奇诺"], "reason": "水岩火混搭"},
            {"team": ["哥伦比娅", "行秋", "希格雯", "娜维娅"], "reason": "水岩避开高火抗"},
        ]
        metrics = {}
        with patch.object(oc, "_ask_json", side_effect=replies):
            team, _, _ = oc.ask_team(_FakeAnalyst(), facts, metrics)
        self.assertEqual(team, ["哥伦比娅", "行秋", "希格雯", "娜维娅"])
        self.assertIn("阿蕾奇诺", metrics.get("immunity_rejected", ""))

    def test_valid_rotation_rejects_duplicate_consecutive_timed_attack(self):
        team = ["希诺宁", "班尼特", "芙宁娜", "玛薇卡"]
        bad = ["希诺宁 E", "希诺宁 普攻@1", "希诺宁 普攻@1", "班尼特 E", "班尼特 Q", "芙宁娜 E", "玛薇卡 Q"]
        self.assertFalse(oc._valid_rotation(team, bad))

    def test_defense_replay_detects_four_pressures_no_false_positive(self):
        import os
        live_root = Path(os.environ.get("THEATER_LIVE_SAMPLES_DIR") or (ROOT / "data" / "field_tests" / "live"))
        replay = live_root / "replay-074156" / "results.json"
        if not replay.is_file():
            self.skipTest("Local Act 4 replay missing")
        rows = json.loads(replay.read_text(encoding="utf-8"))
        report = SimpleNamespace(summary=lambda now: {"interrupted": 0})
        with tempfile.TemporaryDirectory() as tmp:
            mem = RotationMemory(Path(tmp) / "rot.json", parent=12345)
            now = 1000.0
            triggered = 0
            for row in rows:
                mem.reset_attempt()
                ctx = {"act": 4, "enemies": row["enemies"], "title": "战斗·守护桥段", "star_seconds": 180}
                if "trigger" not in row:
                    obj = {"monolith_percent": 58, "monolith_target": 35, "defense_remaining_s": 175, "monolith_age_ms": 100}
                    self.assertIsNone(mem.observe_defense(ctx, row["team"], obj, now, report))
                else:
                    obj1 = {"monolith_percent": row["hp"], "monolith_target": row["target"],
                            "defense_remaining_s": row["left"], "monolith_age_ms": 100}
                    obj2 = {"monolith_percent": row["hp"], "monolith_target": row["target"],
                            "defense_remaining_s": max(1, row["left"] - 1), "monolith_age_ms": 100}
                    self.assertIsNone(mem.observe_defense(ctx, row["team"], obj1, now, report))
                    self.assertIsNotNone(mem.observe_defense(ctx, row["team"], obj2, now + 500, report))
                    triggered += 1
                now += 5000
            self.assertEqual(triggered, 4)


if __name__ == "__main__":
    unittest.main()
