"""Unit tests for Phase 3B (GOOD JSON macro decisions, event settle gate, CI workflow)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from pojun.games.genshin_theater.event_gate import NonCombatEventGate
from pojun.games.genshin_theater.theater_decision import (
    TheaterRunState,
    advise_theater_choice,
)
from pojun.overlay_v2 import OverlayV2State


class TestV021DecisionAndCI(unittest.TestCase):
    def test_good_json_import_and_boss_carry_reservation(self) -> None:
        good_sample = {
            "format": "GOOD",
            "version": 3,
            "characters": [
                {"key": "Neuvillette", "level": 90, "constellation": 1, "talent": {"auto": 10, "skill": 8, "burst": 9}},
                {"key": "Arlecchino", "level": 90, "constellation": 0, "talent": {"auto": 10, "skill": 8, "burst": 8}},
                {"key": "Mavuika", "level": 90, "constellation": 0, "talent": {"auto": 8, "skill": 9, "burst": 10}},
                {"key": "Amber", "level": 40, "constellation": 0, "talent": {"auto": 1, "skill": 1, "burst": 1}},
            ],
            "weapons": [
                {"key": "TomeOfTheEternalFlow", "level": 90, "location": "Neuvillette"},
                {"key": "CrimsonMoonsSemblance", "level": 90, "location": "Arlecchino"},
            ],
            "artifacts": [
                {"level": 20, "location": "Neuvillette"},
                {"level": 20, "location": "Neuvillette"},
                {"level": 20, "location": "Neuvillette"},
                {"level": 20, "location": "Neuvillette"},
            ],
        }
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "good.json"
            p.write_text(json.dumps(good_sample), encoding="utf-8")
            state = TheaterRunState.from_good_json(p, current_act=6, max_act=10, fantasia_flowers=185)

        self.assertEqual(len(state.roster), 3)
        self.assertEqual(state.roster[0].key, "Neuvillette")
        decision = advise_theater_choice(state, available_choices=["辉彩祝福·蒸发", "神秘收获"])
        self.assertIn("辉彩祝福", decision.short_verdict)
        ov = OverlayV2State(in_combat=False, summary_line=decision.short_verdict, llm_detail=decision.detailed_reasoning)
        self.assertTrue(ov.summary_with_triangle().startswith("▸ "))

    def test_non_combat_event_gate_fires_once_after_settle(self) -> None:
        gate = NonCombatEventGate(settle_ms=200.0, change_threshold=5)
        img_a = Image.new("RGB", (320, 180), (20, 20, 40))
        ImageDraw.Draw(img_a).rectangle((10, 10, 140, 160), fill=(220, 180, 90))
        img_b = Image.new("RGB", (320, 180), (20, 20, 40))
        ImageDraw.Draw(img_b).rectangle((170, 20, 300, 160), fill=(60, 200, 230))

        self.assertFalse(gate.should_trigger(img_a, 0.0, in_combat=True))
        self.assertFalse(gate.should_trigger(img_a, 100.0, in_combat=False))
        self.assertTrue(gate.should_trigger(img_a, 320.0, in_combat=False))
        self.assertFalse(gate.should_trigger(img_a, 900.0, in_combat=False))
        self.assertFalse(gate.should_trigger(img_b, 1000.0, in_combat=False))
        self.assertTrue(gate.should_trigger(img_b, 1250.0, in_combat=False))

    def test_ci_workflow_exists_and_runs_unittest(self) -> None:
        ci_path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"
        self.assertTrue(ci_path.exists())
        text = ci_path.read_text(encoding="utf-8")
        self.assertIn("compileall", text)
        self.assertIn("unittest discover", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
