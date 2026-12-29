"""Comprehensive verification tests for models/monsters/mechanics.json and codex coverage."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from PIL import Image

from pojun.games.genshin_theater import monster_gallery as mg

ROOT = Path(__file__).resolve().parents[1] / "models" / "monsters"
VALID_ELEMENTS = {"Pyro", "Hydro", "Electro", "Cryo", "Anemo", "Geo", "Dendro", "Physical"}


class MonsterMechanicsFullTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (ROOT / "index.json").is_file() or not (ROOT / "mechanics.json").is_file():
            raise unittest.SkipTest("Local bestiary missing")
        cls.index = json.loads((ROOT / "index.json").read_text(encoding="utf-8-sig"))
        cls.mechanics = json.loads((ROOT / "mechanics.json").read_text(encoding="utf-8"))

    def test_index_and_png_integrity(self):
        pngs = {p.stem for p in ROOT.glob("UI_MonsterIcon_*.png")}
        self.assertEqual(len(self.index), 341)
        if not pngs:
            self.skipTest("Optional icon pack missing")
        self.assertEqual(pngs, set(self.index.keys()))

    def test_mechanics_schema_and_unique_mapping(self):
        self.assertGreaterEqual(len(self.mechanics), 160)
        for key, rec in self.mechanics.items():
            with self.subTest(key=key):
                self.assertIn(key, self.index)
                self.assertEqual(len(self.index[key]), 1, f"{key} must map to a unique icon")
                self.assertTrue(isinstance(rec.get("fact"), str) and rec["fact"].strip())
                self.assertTrue(isinstance(rec.get("source"), str) and rec["source"].startswith("https://"))
                if "immune" in rec:
                    self.assertIsInstance(rec["immune"], list)
                    self.assertTrue(rec["immune"])
                    for elem in rec["immune"]:
                        self.assertIn(elem, VALID_ELEMENTS)
                if "high_res" in rec:
                    self.assertIsInstance(rec["high_res"], dict)
                    for elem, val in rec["high_res"].items():
                        self.assertIn(elem, VALID_ELEMENTS)
                        self.assertIsInstance(val, (int, float))
                        self.assertGreaterEqual(val, 50)
                if "shield" in rec:
                    self.assertIn(rec["shield"], VALID_ELEMENTS)
                if "tags" in rec:
                    self.assertIsInstance(rec["tags"], list)
                    for tag in rec["tags"]:
                        self.assertIsInstance(tag, str)
                        self.assertTrue(tag and tag == tag.lower())

    def test_all_core_families_covered(self):
        required_prefixes = {
            "UI_MonsterIcon_Slime_": "immune",
            "UI_MonsterIcon_Sylph_": "immune",
            "UI_MonsterIcon_Effigy_": "immune",
            "UI_MonsterIcon_Abyss_": "shield",
            "UI_MonsterIcon_Invoker_Deacon_": "shield",
            "UI_MonsterIcon_Invoker_Herald_": "shield",
            "UI_MonsterIcon_Skirmisher_": "shield",
            "UI_MonsterIcon_Wayob_": "shield",
            "UI_MonsterIcon_Ovacua_": "shield",
            "UI_MonsterIcon_Shaman_": "high_res",
            "UI_MonsterIcon_Brute_Ice_": "high_res",
            "UI_MonsterIcon_Brute_Rock_": "high_res",
            "UI_MonsterIcon_Brute_Electric_": "high_res",
        }
        for prefix, field in required_prefixes.items():
            matched = [k for k in self.index if k.startswith(prefix) and len(self.index[k]) == 1]
            self.assertTrue(matched, f"No unique icons matched prefix {prefix}")
            for key in matched:
                with self.subTest(prefix=prefix, key=key):
                    self.assertIn(key, self.mechanics)
                    self.assertTrue(self.mechanics[key].get(field), f"{key} missing {field}")

    def test_additional_immune_and_theater_live_monsters(self):
        expected_immune = {
            "UI_MonsterIcon_Narcissusborn_Normal_01": ["Hydro"],
            "UI_MonsterIcon_Raijin": ["Electro"],
            "UI_MonsterIcon_LupiBoreas": ["Cryo", "Anemo"],
            "UI_MonsterIcon_Oceanid": ["Hydro"],
            "UI_MonsterIcon_Elemental_Wind_01": ["Anemo"],
            "UI_MonsterIcon_Necalevia_Normal": ["Hydro"],
            "UI_MonsterIcon_Necalevia_Big": ["Hydro"],
        }
        for key, elems in expected_immune.items():
            with self.subTest(key=key):
                self.assertEqual(self.mechanics[key]["immune"], elems)

        # Enemies observed directly in 2026-12-29 live diagnostics
        for key in (
            "UI_MonsterIcon_Lava_Liquid",
            "UI_MonsterIcon_Brute_Electric_01",
            "UI_MonsterIcon_MachinaIustitia_Gravitas",
            "UI_MonsterIcon_MachinaIustitia_Pylon",
            "UI_MonsterIcon_Magbeast_Gecko",
            "UI_MonsterIcon_Natsaurus_Hookwalker_Primo",
            "UI_MonsterIcon_Necalevia_Big",
            "UI_MonsterIcon_Golem_Legion",
        ):
            self.assertIn(key, self.mechanics)

    def test_shared_icons_never_misattributed_and_zero_wrong_self_check(self):
        wrong = []
        for path in sorted(ROOT.glob("UI_MonsterIcon_*.png")):
            labels = self.index.get(path.stem, [])
            with Image.open(path) as im:
                bg = Image.new("RGB", (48, 48), (128, 128, 128))
                rgba = im.convert("RGBA").resize((48, 48), Image.Resampling.BILINEAR)
                bg.paste(rgba, (0, 0), rgba)
            res = mg.identify_monster(bg)
            if len(labels) != 1:
                if res != "":
                    wrong.append((path.stem, labels, res))
            elif res not in ("", labels[0]):
                wrong.append((path.stem, labels[0], res))
        self.assertEqual(wrong, [])


if __name__ == "__main__":
    unittest.main()
