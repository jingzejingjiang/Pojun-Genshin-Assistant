"""Incremental identity matching must never memoize vigor or unknown results."""
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from pojun.games.genshin_theater import partner_portraits as pp


def _row(*colors):
    row = np.zeros((132, 120 * len(colors), 3), dtype=np.uint8)
    for index, value in enumerate(colors):
        row[:, 120*index:120*index+120] = value
    return row, [60 + 120*i for i in range(len(colors))]


def _fake_gallery():
    weights = np.full((2, 2400), 1/2400, np.float32)
    values = np.array([20, 80], dtype=np.float32)
    template = np.repeat(weights, 3, axis=1)*values[:, None]
    return ["甲", "乙"], weights, template, 3*values**2


class TestPortraitCache(TestCase):
    def setUp(self):
        pp._identity_cache.cache_clear()
        self.addCleanup(pp._identity_cache.cache_clear)
        for target in (patch.object(pp, "_ROOT"), patch.object(pp, "_gallery", return_value=_fake_gallery())):
            target.start()
            self.addCleanup(target.stop)
        probe = patch.object(pp, "_scores", wraps=pp._scores)
        self.calls = probe.start()
        self.addCleanup(probe.stop)

    def test_reorder_unchanged_and_rescore_only_changed_or_uncertain(self):
        self.assertEqual(pp._identify(*_row(20, 80)), ["甲", "乙"])
        self.assertEqual(pp._identify(*_row(80, 20)), ["乙", "甲"])
        self.assertEqual(self.calls.call_count, 1)
        for _ in range(2):
            self.assertEqual(pp._identify(*_row(80, 50)), ["乙", ""])
            self.assertEqual(len(self.calls.call_args.args[0]), 1)
        self.assertEqual(self.calls.call_count, 3)

    def test_near_matches_do_not_drift_or_cross_acceptance_threshold(self):
        for color in (20, 21, 22):
            self.assertEqual(pp._identify(*_row(color)), ["甲"])
        self.assertEqual(self.calls.call_count, 1)
        self.assertEqual(pp._identify(*_row(23)), ["甲"])
        self.assertEqual(self.calls.call_count, 2)
        self.assertEqual(pp._identify(*_row(45)), ["甲"])
        self.assertEqual(pp._identify(*_row(47)), [""])
        self.assertEqual(self.calls.call_count, 4)

    def test_cached_identity_does_not_hide_vigor_change(self):
        frame = Image.new("RGB", (2560, 1440), (20, 20, 20))
        pen = ImageDraw.Draw(frame)
        pen.rectangle((1261, 646, 1271, 663), fill="#fff5aa")
        self.assertEqual(pp.scan_available_portraits(frame), [{"name": "甲", "vigor": 1}])
        pen.rectangle((1289, 646, 1299, 663), fill="#fff5aa")
        self.assertEqual(pp.scan_available_portraits(frame), [{"name": "甲", "vigor": 2}])
        self.assertEqual(self.calls.call_count, 1)

    def test_geometry_and_gallery_stamp_are_separate(self):
        for mode in (False, True, "battle"):
            pp._identify(*_row(20), mode)
        self.assertEqual(self.calls.call_count, 3)
        pp._ROOT.__truediv__.return_value.stat.return_value.st_mtime_ns = 128
        pp._identify(*_row(20), "battle")
        self.assertEqual(self.calls.call_count, 4)
        self.assertEqual(pp._identity_cache.cache_info().currsize, 3)
