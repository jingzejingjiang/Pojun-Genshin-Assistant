"""Offline checks for an enemy track distinct from shields, HUD and effects."""
from unittest import TestCase

from PIL import Image, ImageDraw
from pojun.games.genshin_theater.enemy_health import compare_bars, read_enemy_bars, read_enemy_health


def _bar(frame, x, y, percent, *, label=True, damage=0):
    draw = ImageDraw.Draw(frame)
    track = [(x, y+6), (x+6, y), (x+222, y), (x+228, y+6), (x+222, y+12), (x+6, y+12)]
    draw.polygon(track, fill="#5c4248")
    for amount, color in ((percent+damage, "#ffd181"), (percent, "#ff5a5a")):
        edge = x + round(2.28*amount)
        shape = track if amount >= 100 else track[:2]+[(edge, y), (edge, y+12)]+[track[-1]]
        draw.polygon(shape, fill=color)
    if label:
        draw.text((x+114, y-16), "Lv.85", fill="#d0d0d0", anchor="mm", font_size=27)


class TestEnemyHealth(TestCase):
    def setUp(self):
        self.frame = Image.new("RGB", (2560, 1440), "#7dabbe")

    def test_hp_does_not_include_gold_damage_or_shield(self):
        _bar(self.frame, 500, 360, 75, damage=5)
        _bar(self.frame, 1300, 400, 37, damage=14)
        ImageDraw.Draw(self.frame).rectangle((1305, 417, 1515, 425), fill="#ffd181")
        for width in (2560, 1920, 1280):
            with self.subTest(width=width):
                values = read_enemy_health(self.frame.resize((width, width*9//16)))
                self.assertEqual(len(values), 2)
                self.assertAlmostEqual(values[0], 75, delta=1)
                self.assertAlmostEqual(values[1], 37, delta=1)

    def test_full_and_low_hp_read_left_to_right(self):
        _bar(self.frame, 700, 360, 12)
        _bar(self.frame, 1300, 140, 100)
        self.assertEqual(read_enemy_health(self.frame), [12, 100])

    def test_full_track_geometry_even_when_low(self):
        _bar(self.frame, 700, 360, 12)
        bar, = read_enemy_bars(self.frame)
        for key, expected in dict(x=700, y=360, width=228, height=13, percent=12).items():
            self.assertAlmostEqual(bar[key], expected, delta=3)

    def test_decline_requires_unique_spatial_match(self):
        first = dict(x=600, y=320, width=220, height=12, percent=90)
        other = dict(first, x=1250)
        now = dict(first, x=628, percent=60)
        self.assertEqual(compare_bars([first], [now])[0]["drop_pp"], 30)
        self.assertEqual(compare_bars([first], [dict(now,percent=89)])[0]["drop_pp"], 0)
        for before, after in [
            ([first], [other]), ([first, other], [now]),
            ([first, dict(first,x=650)], [now, dict(now,x=665)]),
            ([first], [dict(now,width=130)]), ([now], [first])
        ]:
            self.assertTrue(all(b["drop_pp"] is None for b in compare_bars(before, after)))

    def test_occluded_track_or_red_fragment_ignored(self):
        _bar(self.frame, 500, 360, 75)
        _bar(self.frame, 1300, 400, 37)
        draw = ImageDraw.Draw(self.frame)
        draw.rectangle((557, 343, 588, 390), fill="white")
        draw.rectangle((1415, 343, 1445, 430), fill="white")
        self.assertEqual(read_enemy_health(self.frame), [])

    def test_friendly_hud_and_unlabeled_effects_ignored(self):
        _bar(self.frame, 1100, 1340, 100)
        _bar(self.frame, 2260, 420, 37)
        _bar(self.frame, 700, 240, 75, label=False)
        ImageDraw.Draw(self.frame).rectangle((200, 300, 422, 312), fill="#ff5a5a")
        self.assertEqual(read_enemy_health(self.frame), [])
        self.assertEqual(read_enemy_health(Image.new("RGB", (320, 180))), [])
