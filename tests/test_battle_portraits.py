"""Offline coverage for the left-aligned detail portrait row."""

from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageDraw

from pojun.games.genshin_theater import partner_portraits as portraits


def _detail(vigors):
    frame = Image.new("RGB", (2560, 1440), "#f4f3ee")
    pen = ImageDraw.Draw(frame)
    for index, count in enumerate(vigors):
        x = round(1384 + 99.2 * index)
        pen.ellipse((x - 39, 1115, x + 39, 1193), fill="#656891")
        pen.ellipse((x - 25, 1120, x + 8, 1176), fill="#ffdfaa")
        for offset in (-14, 14)[:count]:
            pen.rectangle((x + offset - 5, 1189, x + offset + 5, 1206), fill="#fff5aa")
    return frame


class TestBattlePortraits(TestCase):
    def test_scrolling_uses_visible_bolts_and_ignores_gold_artwork(self):
        frame = _detail([2, 1, 1])
        area = (1312, 1064, 2464, 1218)
        row = frame.crop(area)
        frame.paste("#f4f3ee", area)
        frame.paste(row, (1312+69, 1064))
        # A bright decorative stroke near the last avatar is not a bolt.
        x = round(1384 + 2*99.2 + 69)
        ImageDraw.Draw(frame).rectangle((x+23, 1189, x+30, 1206), fill="#fff5aa")
        with patch.object(portraits, "_identify", return_value=["甲", "乙", "丙"]) as match:
            result = portraits.scan_battle_portraits(frame)
        self.assertEqual([entry["vigor"] for entry in result], [2, 1, 1])
        self.assertAlmostEqual(match.call_args.args[1][0], 141, delta=2)

    def test_read_order_preserves_ambiguous_middle_slot(self):
        for width in (2560, 1920, 1280):
            frame = _detail([1, 2, 2]).resize((width, width * 9 // 16))
            with patch.object(portraits, "_identify", return_value=["一", "", "三"]):
                self.assertEqual(portraits.scan_battle_portraits(frame), [
                    {"name": "一", "vigor": 1}, {"name": "", "vigor": 2},
                    {"name": "三", "vigor": 2},
                ])

    def test_no_vigor_no_gallery_probe(self):
        with patch.object(portraits, "_identify") as probe:
            self.assertEqual(portraits.scan_battle_portraits(_detail([0, 0])), [])
            probe.assert_not_called()

    def test_decorative_particles_after_last_slot(self):
        with patch.object(portraits, "_identify", return_value=["甲", "乙", ""]):
            self.assertEqual(portraits.scan_battle_portraits(_detail([2, 2, 1])), [
                {"name": "甲", "vigor": 2}, {"name": "乙", "vigor": 2},
            ])
