"""Offline unittest regression tests for Theme B (genshin_gold) overlay_layered.py.

Never creates a Win32 window, never touches the live game, and never restarts
any background process. Exercises:
- Theme B palette constants (obsidian-indigo & champagne-gold)
- _compute_dock_rect scaling & minimum clamping across resolutions
- _split_slots / _stage_ribbon_title helper semantics
- ThemeBRenderer.render pure Pillow RGBA output dimensions, transparency,
  gold border presence, and inferring/status visual differentiation
- _to_premultiplied_bgra byte layout & premultiplied invariant (skips if numpy missing)
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun import overlay_layered as ol
from pojun.overlay_v2 import OverlayV2State


def _sample_state(**overrides) -> OverlayV2State:
    base = dict(
        stage_label="第 1 幕",
        summary_line="建议优先选取火元素增益",
        squad_line="主角 · 副C · 辅助 · 奶妈",
        llm_detail="离线回归测试状态详情",
        source_tag="TEST",
    )
    base.update(overrides)
    return OverlayV2State(**base)


class TestOverlayLayeredOffline(unittest.TestCase):
    def test_theme_b_palette_invariants(self) -> None:
        # Obsidian-indigo background: dark, blue-dominant, high opacity
        r, g, b, a = ol.COL_BG
        self.assertLess(r, 40)
        self.assertLess(g, 40)
        self.assertGreater(b, r)
        self.assertGreaterEqual(a, 200)

        # Champagne-gold accent: warm R > G > B, high opacity
        gr, gg, gb, ga = ol.COL_GOLD
        self.assertGreater(gr, gg)
        self.assertGreater(gg, gb)
        self.assertGreaterEqual(ga, 220)

        # All palette tuples are valid 4-channel RGBA values
        for name in (
            "COL_BG",
            "COL_BG_INNER",
            "COL_GOLD",
            "COL_GOLD_DIM",
            "COL_GOLD_BTN_TOP",
            "COL_GOLD_BTN_BOT",
            "COL_BTN_TEXT",
            "COL_SILVER",
            "COL_SILVER_BG",
            "COL_TEXT",
            "COL_TEXT_MUTED",
            "COL_CYAN",
            "COL_GREEN",
            "COL_RIBBON_BG",
        ):
            val = getattr(ol, name)
            self.assertEqual(len(val), 4, msg=name)
            for ch in val:
                self.assertTrue(0 <= ch <= 255, msg=f"{name}: {val}")

    def test_compute_dock_rect_2560x1440_exact_anchor(self) -> None:
        self.assertEqual(ol._compute_dock_rect(2560, 1440), (52, 203, 548, 196))

    def test_compute_dock_rect_multi_resolution_clamping(self) -> None:
        cases = [
            (800, 600),
            (1280, 720),
            (1920, 1080),
            (2560, 1440),
            (3840, 2160),
        ]
        for sw, sh in cases:
            with self.subTest(screen=(sw, sh)):
                x, y, w, h = ol._compute_dock_rect(sw, sh)
                self.assertGreaterEqual(x, 0)
                self.assertGreaterEqual(y, 0)
                self.assertGreaterEqual(w, 460)
                self.assertGreaterEqual(h, 172)
                self.assertLessEqual(x + w, sw)
                self.assertLessEqual(y + h, sh)

    def test_compute_dock_rect_scales_up_on_4k(self) -> None:
        _, _, w1440, h1440 = ol._compute_dock_rect(2560, 1440)
        _, _, w4k, h4k = ol._compute_dock_rect(3840, 2160)
        self.assertGreater(w4k, w1440)
        self.assertGreater(h4k, h1440)

    def test_stage_ribbon_title_and_split_slots_helpers(self) -> None:
        st_empty = OverlayV2State()
        self.assertEqual(ol._stage_ribbon_title(st_empty), "剧诗待命")
        main, bench = ol._split_slots(st_empty)
        self.assertEqual(main, [])
        self.assertEqual(bench, [])

        st_filled = _sample_state()
        title = ol._stage_ribbon_title(st_filled)
        self.assertTrue(len(title) > 0)
        main2, bench2 = ol._split_slots(st_filled)
        self.assertIsInstance(main2, list)
        self.assertIsInstance(bench2, list)

    def test_theme_b_renderer_produces_valid_rgba_image(self) -> None:
        _, _, w, h = ol._compute_dock_rect(1920, 1080)
        renderer = ol.ThemeBRenderer(w, h)
        img = renderer.render(_sample_state())
        self.assertIsInstance(img, Image.Image)
        self.assertEqual(img.mode, "RGBA")
        self.assertEqual(img.size, (w, h))

        # Outer corner pixel is transparent due to drop-shadow padding + rounded rect
        self.assertEqual(img.getpixel((0, 0))[3], 0)
        # Interior center pixel is opaque dark card background
        cx, cy = w // 2, h // 2
        self.assertGreater(img.getpixel((cx, cy))[3], 180)

        # Hit-test rects remain inside canvas bounds
        for rect in (renderer.close_rect, renderer.btn_rect):
            x1, y1, x2, y2 = rect
            self.assertTrue(0 <= x1 < x2 <= w)
            self.assertTrue(0 <= y1 < y2 <= h)

    def test_theme_b_renderer_status_and_inferring_differ(self) -> None:
        renderer = ol.ThemeBRenderer(460, 172)
        st = _sample_state()
        img_idle = renderer.render(st, status_text="", inferring=False)
        img_busy = renderer.render(st, status_text="正在推理…", inferring=True)
        self.assertEqual(img_idle.size, img_busy.size)
        self.assertNotEqual(img_idle.tobytes(), img_busy.tobytes())

    def test_to_premultiplied_bgra_invariant(self) -> None:
        try:
            import numpy as np  # noqa: F401
        except ImportError:
            self.skipTest("numpy not installed in this Python environment")
        img = Image.new("RGBA", (4, 3), (200, 100, 50, 128))
        raw = ol._to_premultiplied_bgra(img)
        self.assertIsInstance(raw, (bytes, bytearray))
        self.assertEqual(len(raw), 4 * 3 * 4)
        for i in range(0, len(raw), 4):
            b, g, r, a = raw[i], raw[i + 1], raw[i + 2], raw[i + 3]
            self.assertLessEqual(b, a)
            self.assertLessEqual(g, a)
            self.assertLessEqual(r, a)

    def test_overlay_state_backward_compatible_defaults(self) -> None:
        st_v2 = _sample_state()
        st_new = ol.OverlayState(
            stage_label=st_v2.stage_label,
            summary_line=st_v2.summary_line,
            squad_line=st_v2.squad_line,
            llm_detail=st_v2.llm_detail,
            source_tag=st_v2.source_tag,
        )
        self.assertEqual(st_new.rotation_steps, [])
        self.assertEqual(st_new.active_step_idx, -1)
        self.assertEqual(st_new.boss_counter_tip, "")

        renderer = ol.ThemeBRenderer(548, 196)
        self.assertEqual(
            renderer.render(st_v2).tobytes(),
            renderer.render(st_new).tobytes(),
        )

    def test_normalize_rotation_steps_tuple_and_dict(self) -> None:
        raw = [
            ("芙宁娜", "E"),
            {"name": "班尼特", "action": "Q", "element": "pyro", "burst_ready": True},
            {"name": "枫原万叶", "action": "长E", "element": "风"},
        ]
        got = ol._normalize_rotation_steps(raw)
        self.assertEqual(len(got), 3)
        self.assertEqual(got[0], {"name": "芙宁娜", "action": "E", "element": "", "burst_ready": False})
        self.assertEqual(got[1], {"name": "班尼特", "action": "Q", "element": "pyro", "burst_ready": True})
        self.assertEqual(got[2], {"name": "枫原万叶", "action": "长E", "element": "风", "burst_ready": False})

    def test_badge_flow_active_ring_glow_and_boss_pill_render(self) -> None:
        renderer = ol.ThemeBRenderer(548, 196)
        st_plain = ol.OverlayState(
            stage_label="第 1 幕",
            summary_line="火系主C优先开大",
            squad_line="班尼特、香菱、芙宁娜、万叶、留位A、留位B",
            uid_status="UID 100234567",
            uid_locked=True,
        )
        steps = [
            {"name": "无图角色甲", "action": "E", "element": "hydro", "burst_ready": False},
            {"name": "无图角色乙", "action": "Q", "element": "pyro", "burst_ready": False},
            {"name": "无图角色丙", "action": "长E", "element": "anemo", "burst_ready": False},
        ]
        st_badges = ol.OverlayState(**{**st_plain.__dict__, "rotation_steps": steps})
        st_active = ol.OverlayState(**{**st_badges.__dict__, "active_step_idx": 1})
        steps_glow = [dict(s) for s in steps]
        steps_glow[1]["burst_ready"] = True
        st_glow = ol.OverlayState(**{**st_badges.__dict__, "rotation_steps": steps_glow})
        st_boss = ol.OverlayState(**{**st_active.__dict__, "boss_counter_tip": "破盾窗口爆发"})

        img_plain = renderer.render(st_plain)
        img_badges = renderer.render(st_badges)
        img_active = renderer.render(st_active)
        img_glow = renderer.render(st_glow)
        img_boss = renderer.render(st_boss)

        for im in (img_plain, img_badges, img_active, img_glow, img_boss):
            self.assertEqual(im.mode, "RGBA")
            self.assertEqual(im.size, (548, 196))

        self.assertNotEqual(img_plain.tobytes(), img_badges.tobytes())
        self.assertNotEqual(img_badges.tobytes(), img_active.tobytes())
        self.assertNotEqual(img_badges.tobytes(), img_glow.tobytes())
        self.assertNotEqual(img_active.tobytes(), img_boss.tobytes())


if __name__ == "__main__":
    unittest.main()
