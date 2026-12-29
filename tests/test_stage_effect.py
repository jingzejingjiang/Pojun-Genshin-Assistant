import unittest

from PIL import Image, ImageDraw

from pojun.games.genshin_theater.battle_detail import read_battle_detail
from pojun.games.genshin_theater.battle_team import read_battle_team
from pojun.games.genshin_theater.card_ocr import LightweightCardOcr


def _ocr(*texts):
    values = iter(texts)
    return LightweightCardOcr(ocr_fn=lambda _: next(values, ""))


def _detail():
    image = Image.new("RGB", (2560, 1440), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((1320, 300, 1880, 360), fill=(177, 177, 177))
    draw.rectangle((1890, 300, 2450, 360), fill=(100, 100, 100))
    draw.rectangle((1090, 60, 1116, 68), fill="black")
    for x in (1208, 1256, 1304, 1352):
        draw.rectangle((x-12, 60, x+12, 68), fill="black" if x == 1256 else "#bfb9aa")
    return image


def _team():
    image = Image.new("RGB", (2560, 1440))
    draw = ImageDraw.Draw(image)
    draw.rectangle((1860, 162, 2350, 221), fill="white")
    draw.rectangle((2285, 735, 2311, 768), fill="white")
    return image


class StageEffectTests(unittest.TestCase):
    def test_blank_detail_does_not_reuse_objective_or_lose_pages_to_animation(self):
        got = read_battle_detail(_detail(), _ocr("战斗·普通", "舞台效果", "水元素角色优势", "210"))
        self.assertEqual((got["detail"], got["stage_effect"]), ("舞台效果", ""))
        self.assertEqual((got["page"], got["pages"]), (2, 4))
        self.assertIsNone(got["reward"])
        self.assertIsNone(got["objective"])

    def test_detail_reads_multiple_lines_or_reports_unknown(self):
        image = _detail()
        for y in (400, 446):
            ImageDraw.Draw(image).rectangle((1340, y, 1500, y+30), fill="black")
        fields = ["战斗·普通", "舞台效果", "水元素角色优势", "210"]
        got = read_battle_detail(image, _ocr(*fields, "首行", "次行"))
        self.assertEqual(got["stage_effect"], "首行\n次行")
        self.assertIsNone(read_battle_detail(image, _ocr(*fields, "首行", ""))["stage_effect"])

    def test_team_effect_is_separate_from_blessing(self):
        image = _team()
        fields = ["第2幕", "战斗·普通", "辉彩祝福", "可出战角色", "参演角色", "",
                  "祝福等级3", "", "", "Lv.1", "Lv.0", "Lv.1"]
        self.assertEqual(read_battle_team(image, _ocr(*fields))["stage_effect"], "")
        ImageDraw.Draw(image).rectangle((1380, 254, 1680, 285), fill="white")
        got = read_battle_team(image, _ocr(*fields, "舞台说明"))
        self.assertEqual(got["stage_effect"], "舞台说明")
        self.assertEqual(got["blessing_effect"], "祝福等级3")
        self.assertIsNone(got["objective"])
        self.assertIsNone(got["star_seconds"])
