import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from pojun.games.genshin_theater.battle_team import _read_lines, _same_line, read_battle_team
from pojun.games.genshin_theater.card_ocr import LightweightCardOcr


def _screen(stage=False):
    frame = Image.new("RGB", (2560, 1440))
    draw = ImageDraw.Draw(frame)
    draw.rectangle((1860, 162, 2350, 221) if stage else (1350, 162, 1850, 221), fill="white")
    draw.rectangle((2285, 735, 2311, 768), fill="white")
    return frame


def _ocr(*texts):
    values = iter(texts)
    return LightweightCardOcr(ocr_fn=lambda _: next(values, ""))


class BattleTeamTests(unittest.TestCase):
    def test_only_long_blessings_are_compacted_and_blank_output_retries_full_width(self):
        frame = Image.new("RGB", (1000, 80), "#303030")
        boxes = [(0, 0, 1000, 40), (0, 40, 1000, 80)]
        ocr = LightweightCardOcr()
        with patch("pojun.games.genshin_theater.battle_team._recognize") as recognize:
            recognize.side_effect = lambda _, strips: {s: "文字" if s[0] == 1000 else "" for s in strips}
            result = _read_lines(frame, boxes, ocr, blessing_boxes=[boxes[0]])
            self.assertEqual(result, ["文字", "文字"])
            self.assertEqual([[s[0] for s in c.args[1]] for c in recognize.call_args_list],
                             [[680, 1000], [1000]])
            self.assertEqual(_read_lines(frame, boxes, ocr, blessing_boxes=[boxes[0]]), result)
            self.assertEqual(recognize.call_count, 2)

    def test_title_crop_includes_last_character_of_boss_encounter(self):
        screen = _screen()
        screen.putpixel((370, 85), (255, 255, 255))
        reads = iter(["第3幕", "战斗·强敌对决", "辉彩祝福", "可出战角色", "参演角色"])
        def read(tile):
            value = next(reads, "")
            if value.startswith("战斗"):
                self.assertTrue(tile.getbbox())
            return value
        self.assertEqual(read_battle_team(screen, LightweightCardOcr(ocr_fn=read))["title"], "战斗·强敌对决")

    def test_moving_background_and_changed_strokes(self):
        old = Image.new("L", (100, 30), 30)
        ImageDraw.Draw(old).rectangle((3, 7, 8, 20), fill=210)
        new = Image.new("L", old.size, 72)
        ImageDraw.Draw(new).rectangle((3, 7, 8, 20), fill=210)
        self.assertTrue(_same_line(old, new))
        new.putpixel((10, 7), 170)
        self.assertFalse(_same_line(old, new))
        old.putpixel((10, 7), 110)
        new.putpixel((10, 7), 150)
        self.assertFalse(_same_line(old, new))

    def test_one_changed_digit_invalidates_its_line_and_noise_does_not_accumulate(self):
        frame = Image.new("RGB", (20, 10), (100, 100, 100))
        boxes = [(0, 0, 10, 10), (10, 0, 20, 10)]
        ocr = LightweightCardOcr()
        with patch("pojun.games.genshin_theater.battle_team._recognize") as recognize:
            recognize.side_effect = lambda _, strips: {s: str(s[-1][0]) for s in strips}
            self.assertEqual(_read_lines(frame, boxes, ocr), ["100", "100"])
            frame.putpixel((0, 0), (110, 110, 110))
            self.assertEqual(_read_lines(frame, boxes, ocr), ["100", "100"])
            self.assertEqual(recognize.call_count, 1)
            frame.putpixel((0, 0), (120, 120, 120))
            self.assertEqual(_read_lines(frame, boxes, ocr), ["120", "100"])
            self.assertEqual(len(recognize.call_args.args[1]), 1)

    def test_variable_act_reward_and_blessings(self):
        got = read_battle_team(_screen().resize((1920, 1080)), _ocr(
            "第 10 幕", "战斗·精锐", "辉彩祝福", "可出战角色", "参演角色", "水元素角色优势",
            "祝福等级5：攻击", "力提升。", "特邀角色效果提升。", "Lv.0", "Lv.2", "Lv.1",
            "击败敌人", "「明星挑战」100秒内击败敌人", "150"))
        self.assertEqual(got, dict(title="战斗·精锐", act=10, objective="击败敌人",
                                   star_challenge="100秒内击败敌人", star_seconds=100,
                                   advantage="水元素角色优势", reward=150, blessing_level=5,
                                   blessing_levels=[0, 2, 1], blessing_effect="祝福等级5：攻击力提升。特邀角色效果提升。"))

    def test_stage_tab_does_not_guess_objective(self):
        got = read_battle_team(_screen(stage=True), _ocr(
            "第?幕", "战斗·普通", "辉彩祝福", "可出战角色", "参演角色"))
        self.assertEqual(got["blessing_levels"], [None, None, None])
        for key in ("objective", "star_challenge", "star_seconds", "act", "advantage",
                    "reward", "blessing_effect", "blessing_level"):
            self.assertIsNone(got[key])

    def test_unrelated_screens(self):
        self.assertIsNone(read_battle_team(_screen(), _ocr("第1幕", "战斗·普通", "演出详情")))
        self.assertIsNone(read_battle_team(Image.new("RGB", (1920, 1080))))
