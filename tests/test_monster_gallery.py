"""Offline bestiary tests with optional replay of locally retained field data."""
import json
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from pojun.games.genshin_theater import monster_gallery as mg


class MonsterGalleryTests(unittest.TestCase):
    def test_timeline_finds_round_markers_independent_of_spacing(self):
        im = Image.new("RGB", (1920, 1080), "#f6f4ef")
        draw = ImageDraw.Draw(im)
        draw.line((540,946,1370,946), fill="#d7d3ce", width=3)
        for x in (634, 812, 1065):
            draw.ellipse((x-20, 926, x+20, 966), fill="#333333")
        draw.polygon([(930,925),(951,946),(930,967),(909,946)],fill="#8158be")
        with patch.object(mg, "identify_monster", side_effect=["甲", "", "乙"]):
            self.assertEqual(mg.read_monsters(im, "boss_preview"), ["甲", "", "乙"])

    @unittest.skipUnless((mg._ROOT / "index.json").is_file(), "Local bestiary missing")
    def test_mechanics_have_source_and_unique_icon_mapping(self):
        index = json.loads((mg._ROOT / "index.json").read_text("utf8"))
        records = json.loads((mg._ROOT / "mechanics.json").read_text("utf8"))
        for key, record in records.items():
            with self.subTest(key=key):
                self.assertEqual(len(index[key]), 1)
                self.assertTrue(record["source"].startswith("https://"))
                self.assertTrue(record["fact"].strip())

    @unittest.skipUnless(any(mg._ROOT.glob("UI_MonsterIcon_*.png")), "Optional icon pack missing")
    def test_installed_icon_integrity(self):
        for key in json.loads((mg._ROOT / "mechanics.json").read_text("utf8")):
            with self.subTest(key=key), Image.open(mg._ROOT / (key+".png")) as icon:
                icon.verify()

    def test_real_event_cards_and_boss_timeline(self):
        path = mg._ROOT.parents[1] / "data/field_tests/20261229/events-mixed.png"
        if not path.exists():
            self.skipTest("Local field capture missing")
        expected = ["实验性场力发生装置", "机关·算力增幅器", "蕴光月守宫", "贪食匿叶龙山王"]
        with Image.open(path) as im:
            for width in (2560, 1920, 1280):
                with self.subTest(width=width):
                    frame = im.resize((width, width*9//16))
                    self.assertEqual(mg.read_monsters(frame, "boss_preview"), expected)
                    self.assertEqual(mg.read_monsters(frame, "events"),
                                     ["冰结镜映体", "建造特化型机关", "", ""])

    def test_opponent_row_reads_all_occupied_slots_then_stops(self):
        for scene, cx, cy, pitch in (("team", 1416, 840, 93), ("detail", 1384, 921, 99.2)):
            canvas = Image.new("RGB", (2560,1440), "#47454e")
            draw = ImageDraw.Draw(canvas)
            for i in range(3):
                x = round(cx + pitch*i)
                draw.ellipse((x-32, cy-32, x+32, cy+32), fill="#a0b8cc")
                draw.rectangle((x-7, cy-24, x+7, cy+24), fill="#1f2e73")
            for width in (2560,1920,1280):
                with self.subTest(scene=scene, width=width):
                    frame = canvas.resize((width, width*9//16))
                    with patch.object(mg, "identify_monster", side_effect=["甲", "", "丙"]):
                        self.assertEqual(mg.read_monsters(frame, scene), ["甲", "", "丙"])

    def test_matches_unique_art_rejects_shared_or_uncertain_labels(self):
        art = Image.new("RGB", (84, 84), "#903120")
        ImageDraw.Draw(art).ellipse((28, 21, 55, 63), fill="#f0ad14")
        disk = np.full((mg._SIZE, mg._SIZE), True)
        flat = np.asarray(art.resize((mg._SIZE, mg._SIZE), Image.Resampling.BILINEAR),
                             dtype=np.int16)[disk]
        template = np.stack([flat, 255-flat]*len(mg._TRANSFORMS))
        weights = np.ones_like(template, dtype=bool)
        lengths = weights.sum(axis=(1, 2))
        self.addCleanup(mg._match.cache_clear)
        with patch.object(mg, "_gallery", return_value=(
                ["测试怪物", ""], template, weights, lengths, disk)):
            self.assertEqual(mg.identify_monster(art), "测试怪物")
            self.assertEqual(mg.identify_monster(Image.new("RGB", (84,84), "white")), "")
            self.assertEqual(mg._match((255-flat).astype("uint8").tobytes()), "")

    def test_non_monster_slots_are_preserved(self):
        frame = Image.new("RGB", (1920,1080), "white")
        with patch.object(mg, "identify_monster", side_effect=["", "乙", "", "丁"]):
            self.assertEqual(mg.read_monsters(frame, "events", [440,780,1130,1470]),
                             ["", "乙", "", "丁"])
        self.assertEqual(mg.read_monsters(frame, "unknown"), [])
        with patch.object(mg, "identify_monster", return_value="甲"):
            self.assertEqual(mg.read_monsters(frame, "detail"), ["甲"])
            self.assertEqual(mg.read_monsters(frame, "team"), ["甲"])
