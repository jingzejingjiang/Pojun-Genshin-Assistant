"""The handoff to rotation prefetch must use exactly four selected slots."""
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageDraw

from pojun.games.genshin_theater import selected_party


def _screen(empty=None):
    frame = Image.new("RGB", (2560, 1440), "#36383c")
    draw = ImageDraw.Draw(frame)
    for i, x in enumerate((1466, 1671, 1876, 2081)):
        draw.rectangle((x, 1063, x+163, 1226), fill=(i*50, 70, 90))
        draw.rectangle((x, 1227, x+163, 1265), fill="#efece5")
        if i == empty:
            draw.rectangle((x+72, 1245, x+92, 1248), fill="#444444")
        else:
            draw.rectangle((x+48, 1236, x+116, 1249), fill="#444444")
    return frame


class TestSelectedParty(TestCase):
    def test_slot_order_at_multiple_resolutions(self):
        frame = _screen()
        center = (57 * 115 + 57) * 3
        with patch.object(selected_party, "_identify", side_effect=lambda data: str(data[center])):
            for width in (2560, 1920, 1280):
                with self.subTest(width=width):
                    self.assertEqual(selected_party.read_selected_party(
                        frame.resize((width, width*9//16))
                    ), ["0", "50", "100", "150"])

    def test_unfilled_or_absent_row_rejects_before_model(self):
        with patch.object(selected_party, "_identify") as identify:
            for slot in range(4):
                self.assertEqual(selected_party.read_selected_party(_screen(slot)), [])
            self.assertEqual(selected_party.read_selected_party(Image.new("RGB", (1920, 1080))), [])
            identify.assert_not_called()

    def test_failed_duplicate_or_missing_match_discards_the_entire_row(self):
        for result in (["甲", "乙", "", "丁"], ["甲", "乙", "丙", "甲"], ImportError()):
            with patch.object(selected_party, "_identify", side_effect=result):
                self.assertEqual(selected_party.read_selected_party(_screen()), [])
