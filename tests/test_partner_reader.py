"""Partner detail OCR must never backfill unreadable values."""
import unittest

from PIL import Image, ImageDraw

from pojun.games.genshin_theater.card_ocr import LightweightCardOcr
from pojun.games.genshin_theater.partner_reader import read_partner_detail


def _page():
    image = Image.new("RGB", (2560, 1440), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((2212, 47, 2242, 76), fill=(120, 65, 200))
    draw.rectangle((1710, 1261, 1795, 1310), fill="black")
    for x, color in ((1907, (210, 113, 70)), (2016, (70, 140, 220)), (2124, (195, 160, 50))):
        draw.ellipse((x-16, 1116, x+16, 1150), fill=color)
    return image


def _read(*values):
    it = iter(values)
    return LightweightCardOcr(ocr_fn=lambda _: next(it, ""))


class PartnerReaderTest(unittest.TestCase):
    def test_variable_values_and_element_icons(self):
        got = read_partner_detail(_page(), _read("伙伴·水元素", "从随机的4名", "选择2名",
                                  "剩余9名", "315", "−100", "可选待命角色", "×1", "x3", "x5"))
        self.assertEqual(got, dict(title="伙伴·水元素", draw=4, choose=2, available=9,
                                   flowers=315, cost=100, elements={"火": 1, "水": 3, "岩": 5}))

    def test_no_numbers_inferred(self):
        got = read_partner_detail(_page(), _read("伙伴·火元素", "", "", "", "", "", "可选待命角色"))
        for key in ("draw", "choose", "available", "flowers", "cost"):
            self.assertIsNone(got[key])

    def test_rejects_non_partner(self):
        self.assertIsNone(read_partner_detail(_page(), _read("战斗·普通")))
        self.assertIsNone(read_partner_detail(Image.new("RGB", (1920, 1080))))
