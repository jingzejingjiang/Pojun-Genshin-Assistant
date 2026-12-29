import json
from pathlib import Path
import unittest

from pojun.__main__ import InputError, load_season


ROOT = Path(__file__).resolve().parents[1]
DEC = ROOT / "docs" / "season-global-2026-12.verified-facts.json"
JAN = ROOT / "docs" / "season-global-2027-01.verified-facts.json"


class PublicSeasonFactsTest(unittest.TestCase):
    def test_announced_january_does_not_replace_december(self):
        december = json.loads(DEC.read_text(encoding="utf-8"))
        january = json.loads(JAN.read_text(encoding="utf-8"))
        self.assertEqual(december["season_id"], "global-2026-12")
        self.assertEqual(january["season_id"], "global-2027-01")
        self.assertEqual((december["starts_on"], january["starts_on"]),
                         ("2026-12-01", "2027-01-01"))
        self.assertEqual((december["game_version"], january["game_version"]), ("7.2", "7.3"))
        self.assertEqual(december["verified_facts"]["required_elements"], ["pyro", "hydro", "geo"])
        self.assertEqual(january["verified_facts"]["required_elements"], ["electro", "cryo", "anemo"])
        self.assertEqual(january["verified_facts"]["opening_characters"],
                         ["Yae Miko", "Beidou", "Sandrone", "Charlotte", "Yumemizuki Mizuki", "Jahoda"])
        self.assertEqual(january["verified_facts"]["special_guest_stars"],
                         ["Nicole", "Durin", "Xilonen", "Aino"])
        self.assertEqual(january["sources"], ["https://genshin.hoyoverse.com/en/news/detail/168359"])
        self.assertNotEqual(december["revision"], january["revision"])

    def test_public_facts_are_not_runtime_input(self):
        for path in (DEC, JAN):
            with self.subTest(path=path.name):
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(data["record_status"], "partial_reference_not_runtime_rules")
                self.assertNotIn("rules", data)
                self.assertIn("stage_nodes", data["unverified_for_runtime"])
                with self.assertRaisesRegex(InputError, "needs demo and rules"):
                    load_season(path)
