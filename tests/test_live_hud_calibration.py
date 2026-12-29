"""Regression cases based on client coordinates, without account screenshots."""

from unittest import TestCase

from PIL import Image, ImageDraw

from pojun.games.genshin_theater.adapter import GenshinTheaterAdapter
from pojun.games.genshin_theater.hud_geometry import scan_boss_hp_ratio


class TestLiveHudCalibration(TestCase):
    def setUp(self):
        self.adapter = GenshinTheaterAdapter()
        self.img = Image.new("RGB", (2560, 1440), "#41303b")
        self.pen = ImageDraw.Draw(self.img)

    def draw_party(self, active):
        for slot, cy in enumerate((368, 489, 611, 733), start=1):
            self.pen.rounded_rectangle(
                (2476, cy - 17, 2516, cy + 17), 4,
                fill="#c4c4c4" if slot == active else "white",
            )
            self.pen.rectangle((2492, cy - 9, 2499, cy + 9), fill="#313131")

    def test_four_character_keycaps(self):
        for active in range(1, 5):
            self.draw_party(active)
            self.assertEqual(self.adapter.analyze_hud(self.img).active_slot, active)

    def test_art_or_one_light_patch_is_not_a_combat_hud(self):
        self.pen.rectangle((2476, 351, 2516, 385), fill="white")
        self.pen.rectangle((1050, 58, 1240, 109), fill="#c23333")
        self.assertIsNone(scan_boss_hp_ratio(self.img))
        self.assertEqual(self.adapter.analyze_hud(self.img).scene, "unknown")
        self.pen.rectangle((773, 83, 1220, 98), fill="#c23333")
        self.assertIsNotNone(scan_boss_hp_ratio(self.img))
        self.assertEqual(self.adapter.analyze_hud(self.img).scene, "unknown")

    def test_coloured_background_is_not_a_second_ready_slot(self):
        self.draw_party(2)
        self.pen.ellipse((2119, 332, 2191, 404), fill="#c84a33")
        self.pen.rectangle((2149, 343, 2161, 393), fill="#ffebdd")
        self.pen.rectangle((2050, 644, 2240, 845), fill="#d07740")
        self.assertEqual(self.adapter.analyze_hud(self.img).burst_ready_slots, [1])

    def test_empty_burst_with_visible_icon_is_not_ready(self):
        self.draw_party(2)
        for color, ready in (("#222222", False), ("#36c991", True)):
            self.pen.ellipse((2355, 1225, 2498, 1368), fill=color)
            self.pen.rectangle((2416, 1252, 2436, 1338), fill="#dbffff")
            self.assertEqual(self.adapter.analyze_hud(self.img).burst_ready, ready)
