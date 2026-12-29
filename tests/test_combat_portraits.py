"""Offline tests for conservative combat avatar matching."""
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

import numpy as np
from PIL import Image

from pojun.games.genshin_theater import combat_portraits as portraits


class TestCombatPortraits(TestCase):
    def test_no_gallery_or_tiny_inputs(self):
        with patch.object(portraits, "_gallery", side_effect=OSError):
            self.assertEqual(portraits.read_combat_portraits(Image.new("RGB", (1280, 720))), {})
        self.assertEqual(portraits.read_combat_portraits(Image.new("RGB", (320, 180))), {})

    def test_duplicate_unknown_and_ambiguous_matches_do_not_fill_slots(self):
        errors = np.array([[3, 38, 42], [4, 36, 40], [40, 5, 7], [40, 20, 4]])
        with patch.object(portraits, "_gallery", return_value=(["甲", "乙", "丙"],)), \
                patch.object(portraits, "_scores", return_value=errors), \
                patch.object(portraits, "_ROOT"):
            result = portraits.read_combat_portraits(Image.new("RGB", (1280, 720)))
        self.assertEqual(result, {4: "丙"})


_DATA = Path(__file__).resolve().parents[1] / "data" / "field_tests" / "20261229"


@skipUnless((_DATA.is_dir() and (portraits._ROOT/"side_icons").is_dir()), "replay assets absent")
class TestCombatReplay(TestCase):
    def read(self, filename, width=2560):
        if not (_DATA/filename).exists():
            self.skipTest("optional replay frame absent")
        with Image.open(_DATA/filename) as image:
            return portraits.read_combat_portraits(image.resize((width, width*9//16)))

    def test_two_teams_and_both_active_positions(self):
        second = {1: "娜维娅", 2: "希诺宁", 3: "兹白", 4: "叶洛亚"}
        self.assertEqual(self.read("game-1798480412309759800.jpg"),
                         {1: "玛薇卡", 2: "阿蕾奇诺", 3: "芙宁娜", 4: "班尼特"})
        for width in (2560, 1920, 1280):
            with self.subTest(width=width):
                self.assertEqual(self.read("game-1798482514267066600.jpg", width), second)
                self.assertEqual(self.read("game-1798483144363965200.jpg", width), second)

    def test_switch_overlay_fade_and_menu(self):
        self.assertEqual(self.read("game-1798482521403328900.jpg"), {3: "兹白"})
        self.assertEqual(self.read("game-1798483157895515000.jpg"), {})
        self.assertEqual(self.read("current1.png"), {})

    def test_windowed_2560x1368_width_anchored(self):
        cases = [
            ("game-1798480412309759800.jpg", {1: "玛薇卡", 2: "阿蕾奇诺", 3: "芙宁娜", 4: "班尼特"}),
            ("game-1798482514267066600.jpg", {1: "娜维娅", 2: "希诺宁", 3: "兹白", 4: "叶洛亚"}),
            ("current1.png", {}),
        ]
        for filename, expected in cases:
            if not (_DATA / filename).exists():
                continue
            with Image.open(_DATA / filename) as image:
                cropped = image.crop((0, 0, image.width, min(image.height, 1368)))
                for size in ((2560, 1368), (1920, 1026)):
                    with self.subTest(filename=filename, size=size):
                        self.assertEqual(portraits.read_combat_portraits(cropped.resize(size)), expected)
        self.assertEqual(portraits.read_combat_portraits(Image.new("RGB", (2560, 1368))), {})

    def test_windowed_fallback_skipped_for_standard_16x9_and_21x9(self):
        empty = np.full((4, 1), 40.0)
        for size in ((1280, 720), (1920, 1080), (2560, 1080), (3440, 1440)):
            with self.subTest(size=size), \
                    patch.object(portraits, "_gallery", return_value=(["甲"],)), \
                    patch.object(portraits, "_scores", return_value=empty) as mock_scores, \
                    patch.object(portraits, "_ROOT"):
                self.assertEqual(portraits.read_combat_portraits(Image.new("RGB", size)), {})
                self.assertEqual(mock_scores.call_count, 1)
