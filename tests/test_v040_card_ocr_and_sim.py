"""v0.4.0 tests: Event-gated card OCR, multi-scene simulation runner, and non-combat E/Q guard."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.baidu_sim_runner import simulate_frames_dir
from pojun.games.genshin_theater.adapter import GenshinTheaterAdapter
from pojun.games.genshin_theater.card_ocr import (
    LightweightCardOcr,
    OCR_WIDTH_BUCKETS,
    bucket_ocr_crop,
    detect_card_screen_heuristic,
)


def _make_card_select_frame() -> Image.Image:
    im = Image.new("RGB", (1920, 1080), (22, 24, 34))
    draw = ImageDraw.Draw(im)
    for x in (290, 780, 1270):
        draw.rectangle([x, 260, x + 360, 780], fill=(165, 150, 125))
    return im


class TestV040CardOcrAndSim(unittest.TestCase):
    def test_ocr_width_bucketing_prevents_dynamic_shapes(self) -> None:
        crop = Image.new("RGB", (210, 60), (200, 200, 200))
        out = bucket_ocr_crop(crop, target_height=48)
        self.assertEqual(out.height, 48)
        self.assertIn(out.width, OCR_WIDTH_BUCKETS)

    def test_card_screen_heuristic_and_custom_ocr_bridge(self) -> None:
        frame = _make_card_select_frame()
        self.assertTrue(detect_card_screen_heuristic(frame))

        titles = iter(["战斗事件 · 浊水幻灵群落", "战斗事件 · 遗迹重机集群", "战斗事件 · 渊火咏者双人组"])
        ocr = LightweightCardOcr(ocr_fn=lambda _img: next(titles, ""))
        res = ocr.read_event_cards(frame, num_cards=3)
        self.assertEqual(res.backend, "custom")
        self.assertEqual(len(res.texts), 3)
        self.assertIn("遗迹重机", res.texts[1])

    def test_non_combat_guard_suppresses_false_skill_ready(self) -> None:
        adapter = GenshinTheaterAdapter()
        blank = Image.new("RGB", (1920, 1080), (15, 15, 20))
        snap = adapter.analyze_hud(blank)
        self.assertEqual(snap.scene, "unknown")
        self.assertFalse(snap.skill_ready)
        self.assertFalse(snap.burst_ready)
        self.assertEqual(snap.burst_ready_slots, ())

    def test_card_screen_heuristic_rejects_uniform_prep_screen(self) -> None:
        im = Image.new("RGB", (1920, 1080), (22, 24, 34))
        draw = ImageDraw.Draw(im)
        # Uniform bright middle band (no dark vertical gutters between 3 cards)
        draw.rectangle([200, 260, 1720, 780], fill=(165, 150, 125))
        self.assertFalse(detect_card_screen_heuristic(im))

    def test_baidu_sim_runner_end_to_end_on_card_frames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            frame = _make_card_select_frame()
            for i in range(4):
                frame.save(p / f"frame_{i:03d}.jpg", quality=90)

            seq = ["战斗事件 · 浊水幻灵群落", "战斗事件 · 遗迹重机集群", "战斗事件 · 渊火咏者双人组"]
            idx = {"n": 0}

            def _fake_ocr(_img: Image.Image) -> str:
                val = seq[idx["n"] % len(seq)]
                idx["n"] += 1
                return val

            report = simulate_frames_dir(p, act=5, ocr=LightweightCardOcr(ocr_fn=_fake_ocr))
            self.assertEqual(report["frames_tested"], 4)
            self.assertEqual(report["scenes"].get("card_select"), 4)
            self.assertGreaterEqual(report["card_ocr_triggers"], 1)
            self.assertGreaterEqual(report["card_pick_hits"], 1)

    def test_baidu_sim_runner_ignores_garbage_ocr_hits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            frame = _make_card_select_frame()
            for i in range(3):
                frame.save(p / f"frame_{i:03d}.jpg", quality=90)

            report = simulate_frames_dir(p, act=6, ocr=LightweightCardOcr(ocr_fn=lambda _img: "R"))
            self.assertEqual(report["card_pick_hits"], 0)


if __name__ == "__main__":
    unittest.main()
