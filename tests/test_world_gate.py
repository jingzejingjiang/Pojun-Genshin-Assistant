"""Overworld input eligibility depends on fresh and coherent visual evidence."""
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageDraw

from pojun.games.genshin_theater.world_gate import WorldGate


def _frame(*, label=True, x=900):
    frame = Image.new("RGB", (2560, 1440), "#7dabbe")
    draw = ImageDraw.Draw(frame)
    draw.polygon([(x, 366), (x+6, 360), (x+222, 360), (x+228, 366),
                  (x+222, 372), (x+6, 372)], fill="#ff5a5a")
    if label:
        draw.text((x+114, 344), "Lv.85", fill="#d0d0d0", anchor="mm", font_size=27)
    return frame


class TestWorldGate(TestCase):
    def setUp(self):
        self.gate = WorldGate()
        self.frame = _frame()
        self.bar = dict(x=900, y=360, width=228, height=13, percent=100)

    def test_real_reader_requires_two_frames_and_stops_on_miss(self):
        gate = self.gate
        self.assertFalse(gate.observe(self.frame, 1.0))
        self.assertEqual(gate.count, 1)
        self.assertTrue(gate.observe(_frame(x=930), 1.1))
        self.assertTrue(gate.allowed(1.2))
        self.assertFalse(gate.observe(_frame(label=False), 1.3))
        self.assertFalse(gate.allowed(1.3))
        self.assertEqual(gate.count, 0)
        self.assertFalse(gate.observe(self.frame, 1.4))

    def test_reject_hud_unlabeled_effects_and_clickable_red_rectangles(self):
        ui = Image.new("RGB", self.frame.size, "#111111")
        ImageDraw.Draw(ui).rectangle((900, 360, 1128, 372), fill="#ff5a5a")
        for frame in (_frame(x=270), _frame(label=False), ui):
            self.gate.reset()
            self.assertFalse(self.gate.observe(frame, 1))
            self.assertFalse(self.gate.observe(frame, 1.1))

    def test_stale_clock_reset_resize_and_reader_error_invalidate_evidence(self):
        gate = self.gate
        for bad_stamp in (1.1, .9, float("nan"), float("inf"), 2):
            gate.reset()
            self.assertFalse(gate.observe(self.frame, 1))
            self.assertTrue(gate.observe(self.frame, 1.1))
            self.assertFalse(gate.observe(self.frame, bad_stamp))
            self.assertFalse(gate.allowed(bad_stamp))
        gate.reset()
        self.assertFalse(gate.observe(self.frame, 2))
        self.assertTrue(gate.observe(self.frame, 2.1))
        self.assertFalse(gate.allowed(2.5))
        self.assertFalse(gate.observe(self.frame, 2.6))
        self.assertFalse(gate.observe(self.frame.resize((1280, 720)), 2.7))
        self.assertFalse(gate.observe(self.frame, 2.8))
        self.assertTrue(gate.observe(self.frame, 2.9))
        with patch("pojun.games.genshin_theater.world_gate.read_enemy_bars", side_effect=ValueError):
            with self.assertRaises(ValueError):
                gate.observe(self.frame, 3)
        self.assertFalse(gate.allowed(3))
        self.assertFalse(gate.observe(self.frame, 3.1))

    def test_no_target_jumps_or_zero_hp_and_explicit_reset(self):
        gate, bar = self.gate, self.bar
        self.assertFalse(gate.observe(self.frame, 1, bars=[bar]))
        self.assertFalse(gate.observe(self.frame, 1.1, bars=[dict(bar, x=1600)]))
        self.assertFalse(gate.observe(self.frame, 1.2, bars=[bar]))
        self.assertTrue(gate.observe(self.frame, 1.3, bars=[dict(bar, percent=90)]))
        self.assertFalse(gate.observe(self.frame, 1.4, bars=[dict(bar, percent=0)]))
        self.assertFalse(gate.observe(self.frame, 1.5, bars=[bar]))
        gate.reset()
        self.assertFalse(gate.observe(self.frame, 1.6, bars=[bar]))
        self.assertTrue(gate.observe(self.frame, 1.7, bars=[bar]))
        self.assertFalse(gate.observe(None, 1.8))
