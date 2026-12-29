"""Offline tests for the five-column standby portrait grid."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageDraw

from pojun.games.genshin_theater import roster_scan
from pojun.games.genshin_theater.roster_scan import _identify, scan_roster


def _grid(y=94):
    frame = Image.new("RGB", (640, 360), "#efe8e0")
    pen = ImageDraw.Draw(frame)
    for i, x in enumerate((72, 119, 165, 212, 258)):
        pen.rectangle((x, y, x + 40, y + 41), fill=(170, 90 + i * 10, 40))
    return frame


def _result(name, *, enabled=True, matched=True, score=0.94):
    return SimpleNamespace(character_key=name, is_disabled=not enabled, matched=matched, score=score)


class TestRosterScan(TestCase):
    def test_six_column_screen_uses_visible_label_rows_and_vigor(self):
        frame = Image.new("RGB", (2560, 1440), "#393a3f")
        pen = ImageDraw.Draw(frame)
        for center, bottom, vigor in [(268, 751, 1), (1172, 750, 2), (268, 968, 0)]:
            pen.rectangle((center - 70, bottom - 32, center + 70, bottom - 1), fill="#efeee5")
            for offset in (-14, 14)[:vigor]:
                pen.rectangle((center + offset - 5, bottom - 59, center + offset + 5,
                               bottom - 38), fill="#fff2aa")
        with patch.object(roster_scan, "_identify", side_effect=["甲", "乙"]), \
                patch.object(roster_scan, "_recognize", return_value={}):
            self.assertEqual(roster_scan.scan_battle_roster(frame), [
                {"name": "甲", "level": None, "vigor": 1},
                {"name": "乙", "level": None, "vigor": 2},
            ])

    def setUp(self):
        _identify.cache_clear()
        self.addCleanup(_identify.cache_clear)

    def test_no_model_calls_on_blank_or_unrelated_panel(self):
        with patch("pojun.core.avatar_matcher.match_avatar") as match:
            for color in ("white", "black", "red"):
                self.assertEqual(scan_roster(Image.new("RGB", (1920, 1080), color)), [])
            match.assert_not_called()

    def test_scrolled_portraits_and_cached_labels(self):
        with patch("pojun.core.avatar_matcher.match_avatar") as match:
            match.side_effect = [
                _result("甲"), _result("乙", enabled=False), _result("甲"),
                _result("丙", score=0.71), _result("丁"),
            ]
            frame = _grid(171).resize((2560, 1440), Image.Resampling.NEAREST)
            self.assertEqual(scan_roster(frame), ["甲", "丁"])
            self.assertEqual(scan_roster(frame), ["甲", "丁"])
            self.assertEqual(match.call_count, 5)
            self.assertEqual(match.call_args_list[0].args[0][55, 55].tolist(), [40, 90, 170])

    def test_darkened_and_unknown_slots_are_not_available(self):
        frame = _grid(222)
        ImageDraw.Draw(frame).rectangle((72, 222, 112, 263), fill="#372c25")
        with patch("pojun.core.avatar_matcher.match_avatar") as match:
            match.return_value = _result("甲", matched=False)
            self.assertEqual(scan_roster(frame), [])
            self.assertEqual(match.call_count, 4)

    def test_optional_model_failure_yields_empty_list(self):
        with patch("pojun.core.avatar_matcher.match_avatar", side_effect=ImportError):
            self.assertEqual(scan_roster(_grid()), [])

    def test_selected_guest_and_hidden_level(self):
        frame = Image.new("RGB", (640, 360), "white")
        pen = ImageDraw.Draw(frame)
        pen.rectangle((104, 89, 112, 97), fill=(166, 220, 30))
        cards = [
            ("甲", (72, 89, 113, 130)),
            ("乙", (72, 166, 113, 207)),
            ("丙", (72, 278, 113, 319)),
        ]
        pen.rectangle((85, 131, 94, 136), fill="black")
        with patch.object(roster_scan, "_visible", return_value=cards), patch.object(
            roster_scan, "_read_strips", return_value=("Lv.77", "Lv.?")
        ):
            result = roster_scan.scan_roster_details(frame)
        self.assertEqual([c["level"] for c in result], [77, None, None])
        self.assertEqual([c["special"] for c in result], [True, False, False])
        self.assertEqual([c["selected"] for c in result], [True, False, False])

    def test_extra_slots_must_come_from_explicit_text(self):
        frame = _grid()
        for line, expected in (
            ("已额外编入3/5名待命角色", (3, 5)),
            ("已额外编入 6／6 名待命角色", (6, 6)),
            ("已额外编入7/2名待命角色", None),
            ("其他3/4名角色", None),
        ):
            with patch.object(roster_scan, "_read_strips", return_value=(line,)):
                self.assertEqual(roster_scan.read_extra_slots(frame), expected)

    def test_confirmation_separates_rows_and_rejects_scroll(self):
        frame = Image.new("RGB", (1280, 720), "#303030")
        pen = ImageDraw.Draw(frame)
        pen.rectangle((150, 125, 1120, 580), fill="#eeeedd")
        pen.rectangle((925, 160, 929, 355), fill="#78787a")
        with patch.object(roster_scan, "_identify", side_effect=[str(i) for i in range(12)]), \
                patch.object(roster_scan, "_read_strips", return_value=("Lv.76",)):
            result = roster_scan.scan_confirmation(frame)
            self.assertEqual(result["opening"][0], {"name": "0", "level": 76})
            self.assertEqual(result["standby"][0], {"name": "6", "level": 76})
            self.assertEqual(len(result["standby"]), 6)
            pen.rectangle((925, 160, 929, 258), fill="#dddddd")
            self.assertIsNone(roster_scan.scan_confirmation(frame))
            self.assertIsNone(roster_scan.scan_confirmation(_grid()))
