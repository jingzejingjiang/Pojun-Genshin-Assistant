import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from pojun.games.genshin_theater.battle_detail import _recognize, read_battle_detail
from pojun.games.genshin_theater.card_ocr import LightweightCardOcr


def _screen(pages=3, current=2):
    frame = Image.new("RGB", (2560, 1440), "white")
    draw = ImageDraw.Draw(frame)
    draw.rectangle((1320, 300, 1880, 360), fill="black")
    for i in range(1, pages+1):
        x = 1280 + 48*i - 24*(pages+1)
        draw.polygon(((x-13, 64), (x, 51), (x+13, 64), (x, 77)),
                     fill="black" if i == current else "#bfb9aa")
    return frame


def _ocr(*texts):
    values = iter(texts)
    return LightweightCardOcr(ocr_fn=lambda _: next(values, ""))


class BattleDetailTests(unittest.TestCase):
    def test_wide_heading_keeps_both_outer_glyphs_and_skips_ornaments(self):
        frame = _screen()
        draw = ImageDraw.Draw(frame)
        for x in (1668, 2082):
            draw.rectangle((x, 230, x+26, 254), fill="black")
        for x in range(1737, 2030, 44):
            draw.rectangle((x, 220, x+38, 260), fill="black")
        sizes = []
        values = iter(["战斗·强敌对决", "演出详情", "击败强敌", "明星挑战」75秒内击败所有敌人",
                       "芒性攻击优势", "125", "245"])

        def recognize(image):
            sizes.append(image.width)
            return next(values)

        engine = Mock(_custom_fn=recognize)
        engine.read_crop.side_effect = recognize
        got = read_battle_detail(frame, engine)
        self.assertTrue(306 <= sizes[0] < 380)
        self.assertEqual(got["title"], "战斗·强敌对决")
        self.assertEqual(got["star_seconds"], 75)

    def test_parallel_strips_preserve_order_and_deduplicate(self):
        short = (30, 20, b"a")
        long = (600, 20, b"b")
        engine = Mock()
        with patch("pojun.games.genshin_theater.battle_detail._recognize_batch") as read:
            read.side_effect = lambda _, lines: {line: line[2].decode() for line in lines}
            results = _recognize(engine, [short, long, short])
            self.assertEqual([results[k] for k in (short, long, short)], ["a", "b", "a"])
            self.assertEqual(read.call_count, 2)
            self.assertEqual(_recognize(engine, [long, short]), results)
            self.assertEqual(read.call_count, 2)
            engine._ensure_rapid.assert_called_once()

    def test_reads_variables_and_current_page(self):
        got = read_battle_detail(_screen().resize((1280, 720)), _ocr(
            "战斗·精锐", "演出详情", "击败所有敌人", "「明星挑战】120 秒内击败所有敌人",
            "冰元素角色优势", "125", "310",
        ))
        self.assertEqual(got, dict(title="战斗·精锐", detail="演出详情", objective="击败所有敌人",
                                   star_challenge="120秒内击败所有敌人", star_seconds=120,
                                   advantage="冰元素角色优势", reward=125, flowers=310, page=2, pages=3))

    def test_unknown_values_are_not_inferred(self):
        got = read_battle_detail(_screen(0), _ocr("战斗·普通", "演出详情", "", "剩余60秒", "", "1?", ""))
        for key in ("star_challenge", "star_seconds", "objective", "advantage", "flowers",
                    "reward", "page", "pages"):
            self.assertIsNone(got[key])
        got = read_battle_detail(_screen(4, 4), _ocr("战斗·普通", "演出详情"))
        self.assertEqual((got["page"], got["pages"]), (4, 4))

    def test_wrong_screen_or_tab(self):
        self.assertIsNone(read_battle_detail(_screen(), _ocr("伙伴·火元素", "演出详情")))
        self.assertIsNone(read_battle_detail(_screen(), _ocr("战斗·普通", "舞台效果")))
        self.assertIsNone(read_battle_detail(Image.new("RGB", (1920, 1080))))
