"""Settlement tests use a synthetic canvas and no account database."""
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageDraw

from pojun.games.genshin_theater import settlement
from pojun.games.genshin_theater.card_ocr import LightweightCardOcr


def _frame():
    frame = Image.new("RGB", (2560, 1440), "#232323")
    draw = ImageDraw.Draw(frame)
    for x in (1100, 1198, 1296, 1394):
        draw.rectangle((x, 240, x + 45, 312), fill="white")
    for x in (1130, 1289):
        draw.rectangle((x, 990, x + 140, 1019), fill="#ecebeb")
    for x, vigor in [(1232, 2), (1328, 1)]:
        for dx in (-14, 14)[:vigor]:
            draw.rectangle((x + dx - 5, 688, x + dx + 5, 708), fill="#fff2aa")
    return frame


def _ocr(title):
    labels = iter([title, "消耗时间 01：27", "请选择一名待命角色转变为可出战角色", "Lv.83", "Lv.89"])
    return LightweightCardOcr(ocr_fn=lambda _: next(labels))


class TestSettlement(TestCase):
    def test_success_requires_first_screen_heading_and_both_buttons(self):
        frame = _frame()
        ImageDraw.Draw(frame).rectangle((0, 987, 2559, 1020), fill="#232323")
        for rule, section, retry, advance, expected in (
            ("", "演出阵容", "重新演出", "下一步", True),
            ("", "可出战角色", "返回准备间", "前往下一幕", False),
            ("", "演出阵容", "", "下一步", False),
            ("", "演出阵容", "重新演出", "", False),
            ("", "可出战角色", "重新演出", "下一步", False),
            ("请选择一名待命角色", "演出阵容", "重新演出", "下一步", False),
        ):
            with self.subTest(rule=rule, section=section, retry=retry, advance=advance):
                labels = iter(["演出成功", "消耗时间 01:14", rule, section, retry, advance])
                with patch.object(settlement, "_available", return_value=[]):
                    result = settlement.read_settlement(frame, LightweightCardOcr(ocr_fn=lambda _: next(labels)))
                self.assertEqual(result.get("next_only", False), expected)
                self.assertEqual(result["time"], "01:14")
                self.assertEqual(result["cards"], [])
                self.assertFalse(result["complete"])

    def test_success_choices_and_vigor(self):
        with patch.object(settlement, "_identify", side_effect=["甲", "乙"]), patch(
            "pojun.games.genshin_theater.partner_portraits._identify",
            return_value=["丙", "丁"],
        ):
            result = settlement.read_settlement(_frame(), _ocr("演出成功"))
        self.assertEqual(result["time"], "01:27")
        self.assertEqual(result["cards"], [{"name": "甲", "level": 83}, {"name": "乙", "level": 89}])
        self.assertEqual(result["available_cards"], [{"name": "丙", "vigor": 2}, {"name": "丁", "vigor": 1}])
        self.assertEqual(result["choose"], 1)
        self.assertTrue(result["complete"])
        self.assertNotIn("next_only", result)

    def test_wrong_title_or_empty_frame_is_ignored(self):
        self.assertIsNone(settlement.read_settlement(_frame(), _ocr("演出失败")))
        self.assertIsNone(settlement.read_settlement(Image.new("RGB", (1280, 720)), _ocr("演出成功")))

    def test_bolts_do_not_shift_even_or_odd_rows_by_half_a_slot(self):
        for size in (7, 8, 11):
            with self.subTest(size=size):
                frame = Image.new("RGB", (2560, 1440), "#232323")
                draw = ImageDraw.Draw(frame)
                expected = []
                for index in range(size):
                    x = 1280 + 96 * index - 48 * (size - 1)
                    vigor = 2 if index < size // 2 else 1
                    expected.append(vigor)
                    for dx in (-14, 14)[:vigor]:
                        draw.rectangle((x + dx - 8, 688, x + dx + 8, 708), fill="#fff2aa")
                with patch("pojun.games.genshin_theater.partner_portraits._identify",
                           side_effect=lambda row, xs, mode: [""] * len(xs)):
                    cards = settlement._available(frame, lambda *coords: coords)
                self.assertEqual([card["vigor"] for card in cards], expected)
