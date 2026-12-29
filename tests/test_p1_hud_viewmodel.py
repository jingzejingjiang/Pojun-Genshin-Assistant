"""Unit tests for P1: HudViewModel & ThemeProfile decoupling."""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.core.hud_model import (
    DEFAULT_NEUTRAL_THEME_ID,
    HudSlotGroup,
    HudSlotItem,
    HudStepItem,
    HudViewModel,
    ThemeProfile,
    default_neutral_theme,
)
from pojun.games.genshin_theater.hud_theme import (
    GENSHIN_GOLD_THEME,
    GENSHIN_GOLD_THEME_ID,
    build_genshin_hud_view_model,
)
from pojun.overlay_layered import LayeredHudRenderer, OverlayState, ThemeBRenderer

FORBIDDEN_CORE_TERMS = (
    "先上 4",
    "留 2",
    "开幕推荐",
    "选卡推荐",
    "剧诗待命",
    "立即识别",
    "原神",
    "genshin",
    "genshin_gold",
    "UI_AvatarIcon_",
)


def _custom_ww_theme() -> ThemeProfile:
    """Example non-Genshin theme (teal/cyan) for cross-game injection tests."""
    return ThemeProfile(
        theme_id="ww_teal_test",
        bg=(10, 32, 38, 240),
        bg_inner=(16, 46, 54, 220),
        accent=(72, 220, 210, 255),
        accent_dim=(72, 220, 210, 110),
        accent_bright=(150, 255, 248, 255),
        accent_glow=(90, 255, 236, 180),
        btn_top=(72, 220, 210, 255),
        btn_bot=(40, 170, 165, 255),
        btn_text=(8, 24, 28, 255),
        btn_outline=(180, 255, 248, 220),
        secondary=(140, 172, 182, 180),
        secondary_bg=(20, 44, 52, 215),
        text=(238, 252, 250, 255),
        text_muted=(154, 194, 198, 240),
        info_dot=(120, 240, 255, 255),
        ok_dot=(110, 235, 160, 255),
        ribbon_bg=(14, 48, 56, 235),
        pill_bg=(16, 54, 58, 240),
        pill_border=(72, 220, 210, 235),
        pill_text=(210, 255, 250, 255),
        header_divider=(72, 220, 210, 80),
        group_divider=(72, 220, 210, 60),
        badge_border_default=(72, 220, 210, 160),
        default_badge_style=((24, 62, 70, 245), (220, 252, 248, 255)),
        badge_colors={
            "spectro": ((200, 186, 68, 245), (20, 24, 12, 255)),
        },
        corner_radius=12,
        padding=10,
        button_radius=6,
        show_corner_ornaments=False,
        double_border=False,
        font_scale=1.0,
    )


class TestP1HudViewModel(unittest.TestCase):
    def test_no_reverse_imports_or_game_terms_in_core_hud_model(self) -> None:
        path = ROOT / "pojun" / "core" / "hud_model.py"
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(path))

        offenders: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if "games" in alias.name.split("."):
                        offenders.append(f"import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if "games" in mod.split("."):
                    offenders.append(f"from {mod} import ...")
        self.assertEqual(offenders, [], f"Forbidden reverse imports: {offenders}")

        low_src = src.lower()
        for term in FORBIDDEN_CORE_TERMS:
            self.assertNotIn(term.lower(), low_src, f"Forbidden game-specific term in core/hud_model.py: {term}")

    def test_layered_hud_renderer_has_no_hardcoded_game_copy_or_palette_globals(self) -> None:
        path = ROOT / "pojun" / "overlay_layered.py"
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(path))

        renderer_cls = next(
            node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "LayeredHudRenderer"
        )
        cls_src = ast.get_source_segment(src, renderer_cls) or ""
        for term in ("先上 4", "留 2", "开幕推荐", "选卡推荐", "剧诗待命", "立即识别", "原神"):
            self.assertNotIn(term, cls_src, f"Hardcoded copy leaked into LayeredHudRenderer: {term}")

        used_names = {n.id for n in ast.walk(renderer_cls) if isinstance(n, ast.Name)}
        col_refs = sorted(name for name in used_names if name.startswith("COL_"))
        self.assertEqual(col_refs, [], f"LayeredHudRenderer must read colors from self.theme, found: {col_refs}")

    def test_default_neutral_theme_and_empty_view_model_fallback(self) -> None:
        theme = default_neutral_theme()
        self.assertEqual(theme.theme_id, DEFAULT_NEUTRAL_THEME_ID)
        self.assertEqual(theme.badge_colors, {})
        self.assertEqual(theme.badge_style("unknown"), theme.default_badge_style)

        vm = HudViewModel()
        self.assertTrue(vm.is_empty())

        renderer = LayeredHudRenderer(548, 196)
        self.assertEqual(renderer.theme.theme_id, DEFAULT_NEUTRAL_THEME_ID)
        img = renderer.render_view_model(vm)
        self.assertIsInstance(img, Image.Image)
        self.assertEqual(img.mode, "RGBA")
        self.assertEqual(img.size, (548, 196))
        self.assertEqual(img.getpixel((0, 0))[3], 0)
        self.assertGreater(img.getpixel((274, 98))[3], 180)

    def test_custom_theme_and_viewmodel_injection_and_hot_swap(self) -> None:
        ww_theme = _custom_ww_theme()
        vm = HudViewModel(
            ribbon_title="深塔 4 层",
            status_text="LIVE",
            status_tone="ok",
            pill_tip="弱衍射",
            groups=(
                HudSlotGroup(
                    label="主队 2",
                    capacity=2,
                    ring_style="accent",
                    items=(
                        HudSlotItem(label="角色A"),
                        HudSlotItem(label="角色B"),
                    ),
                ),
                HudSlotGroup(
                    label="协奏 1",
                    capacity=1,
                    ring_style="muted",
                    items=(HudSlotItem(label="角色C", disabled=True),),
                    empty_prefix="协",
                ),
            ),
            steps=(
                HudStepItem(name="角色A", action="E", tag="spectro", glow=False),
                HudStepItem(name="角色B", action="R", tag="spectro", glow=True),
            ),
            active_step_idx=1,
            action_button_label="Scan",
            theme_id=ww_theme.theme_id,
        )
        self.assertFalse(vm.is_empty())

        renderer = LayeredHudRenderer(548, 196, theme=ww_theme, icon_map={})
        img_ww = renderer.render_view_model(vm)
        self.assertEqual(img_ww.size, (548, 196))

        # Interior background pixel should reflect teal theme (B > R, G > R)
        r, g, b, a = img_ww.getpixel((274, 100))
        self.assertGreater(a, 180)
        self.assertGreater(b, r)
        self.assertGreater(g, r)

        # Hot-switch to Genshin black-gold theme without rebuilding renderer
        renderer.set_theme(GENSHIN_GOLD_THEME)
        img_gold = renderer.render_view_model(vm)
        self.assertNotEqual(img_ww.tobytes(), img_gold.tobytes())

        # Also hot-switch to neutral theme
        renderer.set_theme(default_neutral_theme())
        img_neutral = renderer.render_view_model(vm)
        self.assertNotEqual(img_gold.tobytes(), img_neutral.tobytes())

    def test_genshin_builder_parity_and_glow_semantics(self) -> None:
        state = OverlayState(
            stage_label="第 3 幕",
            summary_line="优先火系增益",
            squad_line="甲、乙、丙、丁、戊、己",
            uid_status="UID 100000001",
            uid_locked=True,
            boss_counter_tip="破盾爆发",
            rotation_steps=[
                {"name": "甲", "action": "E", "element": "hydro", "burst_ready": True},
                {"name": "乙", "action": "Q", "element": "pyro", "burst_ready": True},
            ],
            active_step_idx=1,
        )
        vm = build_genshin_hud_view_model(state)
        self.assertEqual(vm.theme_id, GENSHIN_GOLD_THEME_ID)
        self.assertEqual(vm.ribbon_title, "第 3 幕")
        self.assertEqual(vm.action_button_label, "立即识别")
        self.assertEqual(vm.pill_tip, "破盾爆发")
        self.assertEqual(len(vm.groups), 2)
        self.assertEqual(vm.groups[0].label, "先上 4")
        self.assertEqual(vm.groups[0].capacity, 4)
        self.assertEqual([i.label for i in vm.groups[0].items], ["甲", "乙", "丙", "丁"])
        self.assertEqual(vm.groups[1].label, "留 2")
        self.assertEqual(vm.groups[1].capacity, 2)
        self.assertEqual(vm.groups[1].empty_prefix, "留")
        self.assertEqual([i.label for i in vm.groups[1].items], ["戊", "己"])
        # Only Q + burst_ready triggers glow
        self.assertFalse(vm.steps[0].glow)
        self.assertTrue(vm.steps[1].glow)

        # ThemeBRenderer output must match generic LayeredHudRenderer with injected Genshin theme+vm
        tb = ThemeBRenderer(548, 196, icon_map={})
        generic = LayeredHudRenderer(548, 196, theme=GENSHIN_GOLD_THEME, icon_map={})
        self.assertEqual(
            tb.render(state).tobytes(),
            generic.render_view_model(vm).tobytes(),
        )


if __name__ == "__main__":
    unittest.main()
