"""Combat HUD parsing and optional regression checks against local game captures."""
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from pojun.games.genshin_theater import combat_progress as hud


class CombatProgressTests(unittest.TestCase):
    def read(self, clock, count, star):
        with patch.object(hud, "_read_line", side_effect=[clock, count, star]):
            return hud.read_combat_progress(Image.new("RGB", (1280, 720)))

    def test_fields_are_independent(self):
        got = self.read("01:04", "12/23", "26/90s")
        self.assertEqual(got, dict(elapsed=64, defeated=12, total=23, remaining=26, limit=90))
        got = self.read("00:39", "1/4", "")
        self.assertIsNone(got["remaining"])
        self.assertIsNone(got["limit"])
        got = self.read("", "", "0/75s")
        self.assertIsNone(got["elapsed"])
        self.assertIsNone(got["total"])
        self.assertEqual(got["remaining"], 0)

    def test_rejects_invalid_fields_and_blank_frames(self):
        for got in (self.read("00:60", "3/2", "96/90s"),
                    self.read("023", "1", "4/8"),
                    hud.read_combat_progress(Image.new("RGB", (1920, 1080)))):
            self.assertEqual(len(got), 5)
            self.assertTrue(all(v is None for v in got.values()))

    def test_recorded_hud_across_resolutions(self):
        root = Path(__file__).resolve().parents[1] / "data" / "field_tests" / "20261229"
        samples = [
            ("1798480368352234500", (0, 2, 82, 85, 3)),   # faded HUD, avoid 0/29
            ("1798480424825835000", (1, 2, 54, 85, 31)),
            ("1798480897658264000", (0, 4, None, None, 0)),
            ("1798480923951921600", (0, 4, 49, 75, 26)),
            ("1798480937499380100", (1, 4, 36, 75, 39)),
            ("1798480976449289000", (1, 4, 0, 75, 78)),
            ("1798480890937083700", (None, None, None, None, None)),  # team page
        ]
        if not all((root / f"game-{stamp}.jpg").is_file() for stamp, _ in samples):
            self.skipTest("Local field-test frames not present")
        fields = ("defeated", "total", "remaining", "limit", "elapsed")
        for stamp, expected in samples:
            with Image.open(root / f"game-{stamp}.jpg") as frame:
                for size in [frame.size, (1920, 1080), (1280, 720)]:
                    with self.subTest(stamp=stamp, size=size):
                        got = hud.read_combat_progress(frame.resize(size))
                        self.assertEqual(got, dict(zip(fields, expected)))

    def test_windowed_2560x1368_width_anchored(self):
        root = Path(__file__).resolve().parents[1] / "data" / "field_tests" / "20261229"
        samples = [
            ("1798480424825835000", (1, 2, 54, 85, 31)),
            ("1798480923951921600", (0, 4, 49, 75, 26)),
            ("1798480976449289000", (1, 4, 0, 75, 78)),
            ("1798480890937083700", (None, None, None, None, None)),  # team page
        ]
        if not all((root / f"game-{stamp}.jpg").is_file() for stamp, _ in samples):
            self.skipTest("Local field-test frames not present")
        fields = ("defeated", "total", "remaining", "limit", "elapsed")
        for stamp, expected in samples:
            with Image.open(root / f"game-{stamp}.jpg") as frame:
                cropped = frame.crop((0, 0, frame.width, 1368))
                for size in ((2560, 1368), (1920, 1026)):
                    with self.subTest(stamp=stamp, size=size):
                        got = hud.read_combat_progress(cropped.resize(size))
                        self.assertEqual(got, dict(zip(fields, expected)))

    def test_windowed_fallback_skipped_for_standard_16x9_and_21x9(self):
        for size in ((1280, 720), (1920, 1080), (2560, 1080), (3440, 1440)):
            with self.subTest(size=size), patch.object(hud, "_read_line", return_value="") as mock_read:
                hud.read_combat_progress(Image.new("RGB", size))
                self.assertEqual(mock_read.call_count, 3)
