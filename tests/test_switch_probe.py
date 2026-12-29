"""Offline replay tests for shared switch-lock indicators."""
from pathlib import Path
from unittest import TestCase, skipUnless

from PIL import Image, ImageDraw

from pojun.games.genshin_theater.switch_probe import read_switch_locked


class TestSwitchProbe(TestCase):
    def test_missing_or_invalid_active_slot(self):
        for slot in (None, 0, 5):
            self.assertFalse(read_switch_locked(Image.new("RGB", (1280, 720)), slot))

    def test_ordinary_ring_or_bright_icon_is_not_a_countdown(self):
        frame = Image.new("RGB", (2560, 1440), "#443355")
        pen = ImageDraw.Draw(frame)
        for y in (368, 489, 610, 732):
            pen.ellipse((2358, y-42, 2442, y+42), outline="white", width=5)
            pen.ellipse((2385, y-15, 2415, y+15), fill="white")
        self.assertFalse(read_switch_locked(frame, 2))


_DATA = Path(__file__).resolve().parents[1] / "data" / "field_tests" / "20261229"


@skipUnless(_DATA.is_dir(), "local replay images unavailable")
class TestSwitchReplay(TestCase):
    def image(self, timestamp):
        path = _DATA / f"game-{timestamp}.jpg"
        if not path.exists():
            self.skipTest("optional local replay frame absent")
        with Image.open(path) as im:
            return im.convert("RGB")

    def test_all_four_active_positions_and_scaled_countdowns(self):
        for timestamp, active in ((1798482525388584100, 1), (1798482515203605600, 2),
                                  (1798480378106947100, 3), (1798482518368078500, 4)):
            frame = self.image(timestamp)
            for width in (2560, 1920, 1280):
                with self.subTest(slot=active, width=width):
                    scaled = frame.resize((width, width*9//16))
                    self.assertTrue(read_switch_locked(scaled, active))
                    self.assertFalse(read_switch_locked(scaled, active % 4 + 1))

    def test_expired_normal_and_fading_frames(self):
        for timestamp, active in ((1798482518809379900, 4), (1798482521829388500, 3),
                                  (1798482536769471200, 4),
                                  (1798483144363965200, 3), (1798483157895515000, 3)):
            frame = self.image(timestamp)
            self.assertFalse(read_switch_locked(frame, active))
            self.assertFalse(read_switch_locked(frame.resize((960, 540)), active))

    def test_occluding_one_timer_invalidates_shared_evidence(self):
        frame = self.image(1798482521403328900)
        self.assertTrue(read_switch_locked(frame, 3))
        ImageDraw.Draw(frame).rectangle((2350, 318, 2450, 418), fill="#556677")
        self.assertFalse(read_switch_locked(frame, 3))
