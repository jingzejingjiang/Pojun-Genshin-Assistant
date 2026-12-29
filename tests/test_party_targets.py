"""Offline tests for visible party slots, including optional field-capture replay."""
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from PIL import Image, ImageDraw

from pojun.games.genshin_theater import party_targets as targets


class TestTargets(TestCase):
    def test_unrelated_scene_yields_no_targets(self):
        with patch.object(targets, "_identify") as match:
            for width in (320, 1280, 2560):
                frame = Image.new("RGB", (width, width*9//16), "white")
                self.assertEqual(targets.party_targets(frame), ([None]*4, {}))
            match.assert_not_called()

    def test_unknown_portraits_are_not_empty_slots(self):
        frame = Image.new("RGB", (2560, 1440), "#404040")
        pen = ImageDraw.Draw(frame)
        pen.rectangle((1382, 176, 1501, 209), fill="#eeeeee")
        pen.ellipse((2284, 724, 2335, 775), fill="#eeeeee")
        for x in (1466, 1671, 1876, 2081):
            pen.rectangle((x, 1228, x+163, 1264), fill="#efeee5")
            pen.rectangle((x+60, 1237, x+105, 1252), fill="#444444")
        with patch.object(targets, "_identify", side_effect=["甲", "乙", "", "甲"]):
            self.assertEqual(targets.party_targets(frame), ([None, "乙", None, None], {}))


_DATA = Path(__file__).resolve().parents[1] / "data" / "field_tests" / "20261229"
_MODELS = _DATA.parents[2] / "models" / "avatar"


@skipUnless(any(_MODELS.rglob("*.onnx")) and _DATA.is_dir(), "local replay assets unavailable")
class TestFieldTargets(TestCase):
    def read(self, timestamp, width=2560):
        path = _DATA / f"game-{timestamp}.jpg"
        if not path.exists():
            self.skipTest("optional field capture unavailable")
        with Image.open(path) as frame:
            return targets.party_targets(frame.resize((width, width*9//16)))

    def test_complete_empty_partial_and_shifted(self):
        slots, centers = self.read(1798481411745889000)
        self.assertEqual(slots, ["娜维娅", "希诺宁", "兹白", "班尼特"])
        self.assertEqual(len(centers), 10)
        self.assertEqual(centers["班尼特"], (630, 846))
        self.assertEqual(self.read(1798480822439319900)[0], [""]*4)
        partial, moved = self.read(1798481169936012300)
        self.assertEqual(partial, slots[:3]+[""])
        self.assertEqual(moved["班尼特"], (630, 966))
        self.assertEqual(self.read(1798481599537054100), ([None]*4, {}))

    def test_scaled_coordinates_and_both_acts(self):
        for width in (1280, 1920, 2560):
            with self.subTest(width=width):
                slots, centers = self.read(1798481585040232400, width)
                self.assertEqual(slots, ["娜维娅", "希诺宁", "兹白", ""])
                self.assertEqual(len(centers), 10)
                x, y = centers["班尼特"]
                self.assertAlmostEqual(x, 630*width/2560, delta=1)
                self.assertAlmostEqual(y, 846*width/2560, delta=2)
                self.assertEqual(len(self.read(1798480101552605200, width)[1]), 8)
