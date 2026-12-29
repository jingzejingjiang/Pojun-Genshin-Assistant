"""Event-card layouts must retain original option numbers."""
import unittest

from PIL import Image, ImageDraw

from pojun.games.genshin_theater.card_ocr import LightweightCardOcr
from pojun.games.genshin_theater.event_reader import read_event_screen, needs_event_recheck


def _frame(count):
    image = Image.new("RGB", (1920, 1080), (20, 19, 34))
    draw = ImageDraw.Draw(image)
    pitch, width = (490, 360) if count < 4 else (410, 320)
    start = (1920 - ((count - 1) * pitch + width)) // 2
    for i in range(count):
        x = start + i * pitch
        draw.rectangle((x, 260, x + width, 780), fill=(165, 150, 125))
    return image


def _reader(header, choices):
    values = iter([header, "", "", *choices])
    return LightweightCardOcr(ocr_fn=lambda _: next(values, ""))


class EventReaderTests(unittest.TestCase):
    def test_side_entrance_shifts_four_cards_with_duplicate_labels(self):
        frame = Image.new("RGB", (1920, 1080), "white")
        draw = ImageDraw.Draw(frame)
        draw.rectangle((30, 280, 390, 770), fill=(45, 16, 120))
        for x in (650, 995, 1340, 1685):
            draw.rectangle((x-110, 280, x+110, 610), fill=(25, 30, 120))
            draw.rectangle((x-36, 638, x-11, 662), fill=(150, 80, 230))
        choices = ["战斗·守护桥段"]*2 + ["伙伴·随机", "水晶·原态"]
        values = iter([*choices, "+90", "+90", "-80", "-60", "第4幕", "370"])
        got = read_event_screen(frame, LightweightCardOcr(ocr_fn=lambda _: next(values)))
        self.assertEqual(got["options"], choices)
        self.assertEqual(got["costs"], [90,90,-80,-60])

    def test_recheck_isolated_change_but_accept_new_page(self):
        old = dict(act=4, flowers=310, options=["战斗","伙伴"], costs=[90,-80])
        for changed in (dict(flowers=2310),dict(flowers=None),dict(costs=[90,80]),
                        dict(options=["战斗"]),dict(options=["战斗","祝福"])):
            self.assertTrue(needs_event_recheck(old,dict(old,**changed)))
        self.assertFalse(needs_event_recheck(old,old))
        self.assertFalse(needs_event_recheck(old,dict(old,act=5)))
        self.assertFalse(needs_event_recheck(old,dict(old,options=["战斗","祝福"],costs=[90,-60])))

    def test_price_crop_excludes_rose_and_reads_each_sign_independently(self):
        frame = Image.new("RGB", (1920, 1080), "white")
        draw = ImageDraw.Draw(frame)
        rose = (150, 80, 230)
        marks = [(40, 80, 16), (142, 35, 13), (220, 126, 22), (60, 47, 33)]
        for x, mark in zip((442, 787, 1132, 1477), marks):
            draw.rectangle((x-35, 640, x-10, 665), fill=rose)
            draw.rectangle((x-4, 645, x+30, 660), fill=mark)
        def read(crop):
            pixels = {rgb for _, rgb in crop.convert("RGB").getcolors()}
            self.assertNotIn(rose, pixels)
            for color, value in zip(marks, ("-50", "+90", "", "-100")):
                if color in pixels:
                    return value
            return "战斗·普通"
        got = read_event_screen(frame, LightweightCardOcr(ocr_fn=read))
        self.assertEqual(got["costs"], [-50, 90, None, -100])

    def test_inner_two_price_icons_do_not_renumber_four_faces(self):
        frame = Image.new("RGB", (1920, 1080), "white")
        draw = ImageDraw.Draw(frame)
        for x in (787, 1132):
            draw.rectangle((x-35, 640, x-10, 665), fill=(150, 80, 230))
        two = ["战斗·普通", "伙伴·火元素"]
        values = iter([*two, "+90", "-80", "第1幕", "280"])
        reader = LightweightCardOcr(ocr_fn=lambda _: next(values))
        self.assertEqual(read_event_screen(frame, reader)["options"], two)
        for x in (442, 1477):
            draw.rectangle((x-110, 280, x+110, 610), fill=(25, 30, 120))
        four = ["战斗·普通", *two, "水晶·原态"]
        values = iter([*four, "+90", "+90", "-80", "-60", "第1幕", "280"])
        got = read_event_screen(frame, reader)
        self.assertEqual(got["options"], four)
        self.assertEqual(got["costs"], [90, 90, -80, -60])
        values = iter(["", *two, "", "", "+90", "-80", "", "第1幕", "280"])
        self.assertIsNone(read_event_screen(frame, reader))

    def test_field_row_hover_duplicates_and_signed_flowers(self):
        frame = Image.new("RGB", (1920, 1080), "white")
        draw = ImageDraw.Draw(frame)
        for x in (442, 787, 1132):  # fourth rose is washed out by the hover glow
            draw.rectangle((x-35, 640, x-10, 665), fill=(150, 80, 230))
        choices = ["战斗·普通", "战斗·普通", "伙伴·火元素", "水晶·原态"]
        values = iter([*choices, "+90", "＋90", "-80", "−60", "第1幕", "280"])
        got = read_event_screen(frame, LightweightCardOcr(ocr_fn=lambda _: next(values)))
        self.assertEqual(got["options"], choices)
        self.assertEqual(got["act"], 1)
        self.assertEqual(got["flowers"], 280)
        self.assertEqual(got["costs"], [90, 90, -80, -60])

    def test_horizontal_order_and_act(self):
        choices = ["战斗事件", "伙伴事件", "奇妙助益", "辉彩祝福"]
        for count in (2, 3, 4):
            for size in ((1280, 720), (1920, 1080), (2560, 1440)):
                with self.subTest(count=count, size=size):
                    got = read_event_screen(_frame(count).resize(size), _reader("第 十 幕", choices[:count]))
                    self.assertEqual(got["options"], choices[:count])
                    self.assertEqual(got["act"], 10)

    def test_empty_middle_option_is_not_renumbered(self):
        reader = _reader("选择事件", ["遗迹重机集群", "", "浊水幻灵群落"])
        self.assertIsNone(read_event_screen(_frame(3), reader))

    def test_named_layout_does_not_imply_an_act(self):
        reader = _reader("选择事件", ["遗迹重机集群", "浊水幻灵群落"])
        self.assertIsNone(read_event_screen(_frame(2), reader)["act"])

    def test_rejects_unrelated_page_and_flat_frames(self):
        for header in ("队伍配置", "角色选择"):
            self.assertIsNone(read_event_screen(_frame(3), _reader(header, ["武器", "装备", "角色"])))
        self.assertIsNone(read_event_screen(Image.new("RGB", (1920, 1080)), _reader("选择事件", [])))

    def test_real_act4_windowed_2560x1368_event_layout(self):
        import os
        from pathlib import Path
        live_root = Path(os.environ.get("THEATER_LIVE_SAMPLES_DIR") or (Path(__file__).resolve().parents[1] / "data" / "field_tests" / "live"))
        sample = live_root / "act4-fields.png"
        if not sample.exists():
            self.skipTest("local act4-fields.png sample not available")
        with Image.open(sample) as im:
            got = read_event_screen(im.convert("RGB"), LightweightCardOcr())
        self.assertIsNotNone(got)
        self.assertEqual(got["act"], 4)
        self.assertEqual(got["flowers"], 310)
        self.assertEqual(got["costs"], [90, 90, -60, -40])
        self.assertEqual(len(got["options"]), 4)

    def test_real_events_mixed_and_events_720p_and_negatives(self):
        from pathlib import Path
        ocr = LightweightCardOcr()
        data_dir = Path(__file__).resolve().parents[1] / "data" / "field_tests" / "20261229"
        mixed = data_dir / "events-mixed.png"
        if mixed.exists():
            with Image.open(mixed) as im:
                got = read_event_screen(im.convert("RGB"), ocr)
            self.assertIsNotNone(got)
            self.assertEqual(got["act"], 1)
            self.assertEqual(got["flowers"], 145)
            self.assertEqual(got["costs"], [90, 90, -60, -60])
        ev720 = data_dir / "events.png"
        if ev720.exists():
            with Image.open(ev720) as im:
                got = read_event_screen(im.convert("RGB"), ocr)
            self.assertIsNotNone(got)
            self.assertEqual(got["act"], 1)
            self.assertEqual(got["flowers"], 280)
            self.assertEqual(got["costs"], [90, 90, -80, -60])
        import os
        live_root = Path(os.environ.get("THEATER_LIVE_SAMPLES_DIR") or (Path(__file__).resolve().parents[1] / "data" / "field_tests" / "live"))
        for neg in (data_dir / "home.png", live_root / "defense-hud.png"):
            if neg.exists():
                with Image.open(neg) as im:
                    self.assertIsNone(read_event_screen(im.convert("RGB"), ocr))
