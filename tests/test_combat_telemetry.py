"""Conservative HP extraction tests with optional offline field replay."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from PIL import Image, ImageDraw

from pojun.games.genshin_theater import combat_telemetry as telemetry


def _sample():
    frame = Image.new("RGB", (2560, 1440), "#2f3134")
    pen = ImageDraw.Draw(frame)
    pen.rectangle((1076, 1340, 1279, 1353), fill="#97d720")
    pen.rectangle((2254, 384, 2347, 389), fill="#97d720")
    pen.rectangle((2254, 627, 2300, 632), fill="#97d720")
    pen.rectangle((2254, 749, 2347, 754), fill="#92b190")
    return frame


class TestHealthSample(TestCase):
    def setUp(self):
        self.snapshot = SimpleNamespace(active_slot=2, scene="combat", boss_hp_ratio=None)

    def test_default_fast_path_reuses_meter_and_avoids_ocr(self):
        with patch.object(telemetry, "_numbers") as digits, \
                patch("pojun.games.genshin_theater.enemy_health.read_enemy_bars") as detect:
            result = telemetry.collect(_sample(), self.snapshot, enemy_feedback={"lowest_hp": 0})
        self.assertEqual(result["party_hp_percent"], [100, 50, 50, None])
        self.assertEqual(result["enemy_feedback"], {"lowest_hp": 0})
        self.assertEqual(result["active_hp_source"], "bar")
        self.assertIsNone(result["active_hp"])
        self.assertIsNone(result["active_hp_max"])
        self.assertIsNone(result["stage_clock_s"])
        digits.assert_not_called()
        detect.assert_not_called()

    def test_missing_or_conflicting_evidence(self):
        with patch.object(telemetry, "_numbers", return_value=(234, 1000)):
            sample = telemetry.collect(_sample(), self.snapshot, enemy_feedback={}, read_numbers=True)
        self.assertIsNone(sample["active_hp"])
        self.assertEqual(sample["active_hp_percent"], 50)
        blank = Image.new("RGB", (1920, 1080), "#303a3d")
        self.assertEqual(telemetry.collect(blank, self.snapshot, enemy_bars=[])["party_hp_percent"],
                         [None, None, None, None])
        self.snapshot.scene = "unknown"
        self.assertEqual(telemetry.collect(_sample(), self.snapshot), {})

    def test_verified_numbers_and_enemy_bars(self):
        self.snapshot.boss_hp_ratio = .245
        with patch.object(telemetry, "_numbers", return_value=(501, 1000)):
            sample = telemetry.collect(_sample(), self.snapshot, read_numbers=True,
                                       enemy_bars=[{"percent": 47, "x": 43}, {"percent": 165}])
        self.assertEqual((sample["active_hp"], sample["active_hp_max"]), (501, 1000))
        self.assertEqual(sample["active_hp_percent"], 50.1)
        self.assertEqual(sample["boss_hp_percent"], 24.5)
        self.assertEqual([r["percent"] for r in sample["enemy_bars"]], [47])

    def test_countdown_requires_a_complete_clock_and_preserves_zero(self):
        frame = _sample()
        with patch("pojun.games.genshin_theater.combat_progress._read_line") as line:
            for text in ("", "0/75", "1:30", "00:60", "01:2?", "01:101"):
                line.return_value = text
                self.assertIsNone(telemetry._stage_clock(frame))
            line.return_value = "00:00"
            self.assertEqual(telemetry._stage_clock(frame), 0)

    def test_only_valid_numeric_pairs(self):
        frame = Image.new("RGB", (196, 26))
        def recognize(_, strips):
            return {strips[0]: text}
        with patch("pojun.games.genshin_theater.roster_scan._recognize", recognize):
            for text in ("45/15", "0/0", "12/34x", "193? / 19923"):
                self.assertIsNone(telemetry._numbers(frame))
            text = " 2345 ／ 6345 "
            self.assertEqual(telemetry._numbers(frame), (2345, 6345))


_DATA = Path(__file__).resolve().parents[1] / "data" / "field_tests" / "20261229"


@skipUnless(_DATA.is_dir(), "local replay unavailable")
class TestReplay(TestCase):
    def test_boss_and_teammates(self):
        path = _DATA / "game-1798488312106691500.jpg"
        if not path.exists():
            self.skipTest("optional local replay frame absent")
        with Image.open(path) as frame:
            for width in (2560, 1920, 1280):
                with self.subTest(width=width):
                    scaled = frame.resize((width, width*9//16))
                    sample = telemetry.collect(scaled,
                                               SimpleNamespace(active_slot=1), enemy_feedback={})
                    self.assertEqual(sample["boss_hp_percent"], 56)
                    self.assertEqual(telemetry._stage_clock(frame.resize((width, width*9//16))), 69)
                    from pojun.games.genshin_theater.battle_meter import _health
                    self.assertEqual(_health(scaled)[0]["percent"], 56)
                    for measured, expected in zip(sample["party_hp_percent"], (56, 67, 52, 52)):
                        self.assertAlmostEqual(measured, expected, delta=2)

    def test_stage_countdown_when_star_timer_has_expired(self):
        path = _DATA / "game-1798488345957378500.jpg"
        if not path.exists():
            self.skipTest("optional local replay frame absent")
        from pojun.games.genshin_theater.combat_progress import read_combat_progress
        with Image.open(path) as frame, patch.object(telemetry, "_numbers", return_value=None):
            star = read_combat_progress(frame)
            self.assertEqual((star["remaining"], star["limit"]), (0, 75))
            sample = telemetry.collect(frame, SimpleNamespace(active_slot=2),
                                       enemy_feedback={}, read_numbers=True)
            self.assertEqual(sample["stage_clock_s"], 35)

    def test_dimmed_party_and_overhead_enemy(self):
        path = _DATA / "game-1798483329439726600.jpg"
        if not path.exists():
            self.skipTest("optional local replay frame absent")
        with Image.open(path) as frame:
            sample = telemetry.collect(frame, SimpleNamespace(active_slot=3))
            self.assertIsNone(telemetry._stage_clock(frame))  # upper 01:48 is elapsed time
        self.assertEqual(sample["party_hp_percent"], [None, None, 54, None])
        self.assertEqual([bar["percent"] for bar in sample["enemy_bars"]], [64])
        self.assertIsNone(sample["boss_hp_percent"])
