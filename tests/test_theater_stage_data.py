"""Schema and integrity tests for assets/wiki/theater_stage_data.json."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
THEATER_PATH = ROOT / "assets" / "wiki" / "theater_stage_data.json"
SEASON_2026_12_PATH = ROOT / "assets" / "seasons" / "2026-12.json"

_MARKUP_TOKENS = ("{{", "}}", "[[", "]]", "<br", "<!--", "||", "|")
_CLEAN_ZH_NAME_RE = re.compile(r"^[\u4e00-\u9fff·•]+$")


def _iter_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_strings(item)
    elif isinstance(obj, dict):
        for val in obj.values():
            yield from _iter_strings(val)


class TheaterStageDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not THEATER_PATH.is_file():
            raise unittest.SkipTest("assets/wiki/theater_stage_data.json missing")
        cls.data = json.loads(THEATER_PATH.read_text(encoding="utf-8"))

    def test_top_level_provenance_schema(self):
        self.assertEqual(self.data.get("schema_version"), 1)
        self.assertEqual(self.data.get("source"), "BWIKI")
        self.assertEqual(self.data.get("year"), 2026)
        self.assertTrue(str(self.data.get("api_endpoint", "")).startswith("https://"))
        self.assertTrue(str(self.data.get("source_url", "")).startswith("https://"))
        self.assertIsInstance(self.data.get("revid"), int)
        self.assertGreater(self.data["revid"], 0)
        for key in ("page_timestamp", "fetched_at"):
            self.assertTrue(isinstance(self.data.get(key), str) and self.data[key].endswith("Z"))

    def test_twelve_2026_seasons_and_no_markup_pollution(self):
        seasons = self.data.get("seasons")
        self.assertIsInstance(seasons, list)
        self.assertEqual(len(seasons), 12)
        periods = [s.get("period") for s in seasons]
        self.assertEqual(periods, [f"2026年{m}月" for m in range(1, 13)])
        labels = [s.get("season_label") for s in seasons]
        self.assertEqual(len(labels), len(set(labels)))

        for s in seasons:
            with self.subTest(season=s.get("season_label")):
                for text in _iter_strings(s):
                    for tok in _MARKUP_TOKENS:
                        self.assertNotIn(tok, text, f"Found polluted markup {tok!r} in {text!r}")

    def test_opening_and_special_guest_rosters(self):
        for s in self.data["seasons"]:
            with self.subTest(season=s["season_label"]):
                opening = s.get("opening_characters_zh")
                self.assertIsInstance(opening, list)
                self.assertEqual(len(opening), 6)
                self.assertEqual(len(opening), len(set(opening)))
                for name in opening:
                    self.assertRegex(name, _CLEAN_ZH_NAME_RE, f"Malformed opening name: {name!r}")

                guests = s.get("special_guests_zh")
                self.assertIsInstance(guests, list)
                self.assertEqual(len(guests), 4)
                self.assertEqual(len(guests), len(set(guests)))
                for name in guests:
                    self.assertRegex(name, _CLEAN_ZH_NAME_RE, f"Malformed special guest name: {name!r}")

    def test_boss_acts_arcana_and_referenced_pages(self):
        for s in self.data["seasons"]:
            with self.subTest(season=s["season_label"]):
                boss_acts = s.get("boss_acts")
                self.assertIsInstance(boss_acts, list)
                self.assertEqual([b.get("act") for b in boss_acts], [3, 6, 8, 10])
                seen_pages: set[str] = set()
                for b in boss_acts:
                    self.assertIsInstance(b.get("level"), int)
                    self.assertGreater(b["level"], 0)
                    self.assertTrue(isinstance(b.get("challenge"), str) and b["challenge"].strip())
                    self.assertTrue(isinstance(b.get("time_limit"), str) and b["time_limit"].strip())
                    self.assertTrue(isinstance(b.get("enemy"), str) and b["enemy"].strip())
                    pages = b.get("wiki_pages")
                    self.assertIsInstance(pages, list)
                    for page in pages:
                        self.assertTrue(isinstance(page, str) and page.strip())
                    seen_pages.update(pages)

                arcana = s.get("arcana_challenges")
                self.assertIsInstance(arcana, list)
                self.assertEqual([a.get("id") for a in arcana], ["圣牌挑战1", "圣牌挑战2"])
                for a in arcana:
                    self.assertIsInstance(a.get("vigor_spent"), int)
                    self.assertGreater(a["vigor_spent"], 0)
                    self.assertIsInstance(a.get("level"), int)
                    self.assertGreater(a["level"], 0)
                    self.assertTrue(isinstance(a.get("challenge"), str) and a["challenge"].strip())
                    self.assertTrue(isinstance(a.get("star_requirement"), str) and a["star_requirement"].strip())
                    self.assertTrue(isinstance(a.get("enemy"), str) and a["enemy"].strip())
                    pages = a.get("wiki_pages")
                    self.assertIsInstance(pages, list)
                    for page in pages:
                        self.assertTrue(isinstance(page, str) and page.strip())
                    seen_pages.update(pages)

                ref_pages = s.get("referenced_boss_pages")
                self.assertIsInstance(ref_pages, list)
                self.assertTrue(ref_pages)
                self.assertEqual(set(ref_pages), seen_pages)

    def test_dec_2026_matches_local_season_file(self):
        if not SEASON_2026_12_PATH.is_file():
            self.skipTest("assets/seasons/2026-12.json missing")
        dec_wiki = next(s for s in self.data["seasons"] if s["period"] == "2026年12月")
        dec_local = json.loads(SEASON_2026_12_PATH.read_text(encoding="utf-8"))
        self.assertEqual(dec_wiki["opening_characters_zh"], dec_local["opening_characters"])
        self.assertEqual(set(dec_wiki["special_guests_zh"]), set(dec_local["special_guests"]))
        self.assertEqual(
            [b["enemy"] for b in dec_wiki["boss_acts"]],
            [b["name"] for b in dec_local["boss_schedule"]],
        )


if __name__ == "__main__":
    unittest.main()
