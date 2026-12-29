"""Online UI checks with synthetic states, without Win32 windows or network calls."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from pojun import overlay_layered as ol
from pojun.games.genshin_theater.hud_theme import build_genshin_hud_view_model


class OnlineOverlayTests(unittest.TestCase):
    def test_event_reason_and_selection_fit_on_normal_sized_hud(self):
        reason = "免费补足水系增伤，保留幻剧之花供后续招募"
        summary = "推荐第 2 张 · 奇妙助益 免费"
        state = ol.OverlayState(source_tag="在线规划", stage_label="选卡",
                                summary_line=summary, llm_detail=reason + "\n战斗  奇妙助益  战斗",
                                portraits=(("", "战斗", False), ("", "奇妙助益", True), ("", "战斗", False)))
        for w, h in ((360, 150), (460, 196), (548, 196)):
            renderer = ol.ThemeBRenderer(w, h, icon_map={})
            with patch.object(ImageDraw.ImageDraw, "text", autospec=True) as draw:
                renderer.render(state)
            text = [call.args[2] for call in draw.call_args_list]
            self.assertIn("理由  " + reason, text)
            self.assertIn(summary, text)

    def test_all_eleven_party_candidates_remain_visible(self):
        names = "希诺宁 芙宁娜 那维莱特 兹白 叶洛亚 枫原万叶 纳西妲 娜维娅 班尼特 香菱 行秋".split()
        state = ol.OverlayState(source_tag="在线规划", stage_label="配队", opponent="深渊法师",
                                portraits=tuple((n, n, False) for n in names))
        for w, h in ((360, 150), (460, 196), (548, 196), (820, 320)):
            renderer = ol.ThemeBRenderer(w, h, icon_map={})
            renderer._get_circular_avatar = Mock(return_value=None)
            with patch.object(ImageDraw.ImageDraw, "text", autospec=True) as draw:
                renderer.render(state)
            keys = [c.args[0] for c in renderer._get_circular_avatar.call_args_list]
            self.assertEqual(keys[:11], names)
            text = [call.args[2] for call in draw.call_args_list]
            self.assertIn("11", text)
            if w >= 460:
                self.assertIn("行秋", text)

    def test_title_text_and_details(self):
        for stage in ("在线识图", "在线错误", "伙伴招募", "伙伴详情", "选卡", "配队",
                      "战斗中", "剧诗主页", "等待画面", "演出结算"):
            state = ol.OverlayState(
                source_tag="在线规划", stage_label=stage, summary_line="选择第二张",
                llm_detail="选择第二张\n• 补足水系\n补足水系\n选择第二张 · 留耐力\nUID 123",
            )
            vm = build_genshin_hud_view_model(state, status_text="UID 123")
            self.assertEqual(vm.ribbon_title, "在线规划" if stage == "在线识图" else stage)
            self.assertEqual(vm.status_text, "已读图 · 等待建议" if stage == "在线识图" else "本地读图 · 在线规划")
            self.assertEqual(vm.headline, "选择第二张")
            self.assertEqual(vm.detail_lines, ("补足水系", "留耐力"))
            self.assertFalse(vm.groups)
            self.assertEqual(vm.inferring, stage == "在线识图")

    def test_width_and_line_budget(self):
        td = ImageDraw.Draw(Image.new("RGB", (360, 150)))
        font = ol._load_font(12)
        for width in (180, 304, 492, 864):
            lines = ol._recommendation_lines(td, ["第一行" * 100, "第二行"], font, width)
            self.assertEqual(len(lines), 2)
            self.assertTrue(lines[-1].endswith("…"))
            self.assertTrue(all(td.textlength(line, font=font) <= width for line in lines))

    def test_uses_only_front_faces_even_when_side_gallery_present(self):
        from pojun.games.genshin_theater import hud_theme
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "icons"
            d.mkdir()
            (d.parent / "hud_faces").mkdir()
            (d.parent / "side_icons").mkdir()
            image = Image.new("RGBA", (32, 32), "green")
            def icon(folder, stem):
                path = folder / ("UI_AvatarIcon_" + stem + ".png")
                image.save(path)
                return path
            front = icon(d, "Navia")
            extra = icon(d.parent / "hud_faces", "Zibai")
            fallback = icon(d.parent / "hud_faces", "Illuga")
            wrong = icon(d.parent / "side_icons", "Side_Zibai")
            icon(d, "Side_Illuga")
            (d.parent / "side_to_zh.json").write_text('{"UI_AvatarIcon_Side_Zibai":"兹白"}', encoding="utf8")
            with patch.object(hud_theme, "GENSHIN_ICONS_DIR", d):
                icons = hud_theme.load_genshin_icon_map()
            self.assertEqual(icons["娜维娅"], front)
            self.assertEqual(icons["兹白"], extra)
            self.assertEqual(icons["叶洛亚"], fallback)
            self.assertFalse(any("Side_" in f.name for f in icons.values()))
            renderer = ol.ThemeBRenderer(548, 196, icon_map={"兹白": wrong})
            self.assertIsNone(renderer._get_circular_avatar("兹白", 48, False))

    def test_manual_screenshot_is_identified_separately(self):
        state = ol.OverlayState(source_tag="在线规划", stage_label="在线识图", summary_line="在线截图识别中")
        vm = build_genshin_hud_view_model(state, status_text="在线规划 · 5.0s")
        self.assertEqual(vm.ribbon_title, "截图识别")
        self.assertIn("手动发图", vm.status_text)
        state.stage_label = "截图识别"
        state.boss_counter_tip = "截图参考 · 请核对"
        self.assertFalse(build_genshin_hud_view_model(state).pill_tip)
        state.stage_label, state.opponent, state.boss_counter_tip = "配队", "敌人", "敌人"
        self.assertFalse(build_genshin_hud_view_model(state).pill_tip)
        state.llm_detail = "第一条理由\n以文字推荐为准 · 截图参考 · 选第一张"
        vm = build_genshin_hud_view_model(state)
        self.assertEqual(vm.status_text, "在线规划 · 截图参考")
        self.assertIn("以文字推荐为准", vm.detail_lines[0])

    def test_adaptive_portrait_diameters_and_button(self):
        names = ("甲", "乙", "丙", "丁")
        state = ol.OverlayState(source_tag="在线规划", stage_label="伙伴招募",
                                portraits=tuple((n, n, n == "乙") for n in names))
        for w, h, minimum in [(360, 150, 30), (548, 196, 53), (820, 320, 95)]:
            renderer = ol.ThemeBRenderer(w, h, icon_map={})
            renderer._get_circular_avatar = Mock(return_value=None)
            image = renderer.render(state)
            self.assertEqual(image.size, (w, h))
            self.assertEqual(renderer._get_circular_avatar.call_count, 4)
            self.assertTrue(all(c.args[1] >= minimum for c in renderer._get_circular_avatar.call_args_list))
            self.assertGreaterEqual(renderer.btn_rect[2] - renderer.btn_rect[0], 96)
            self.assertLess(renderer.btn_rect[2], w - 28)
            battle = ol.OverlayState(in_combat=True, squad_line="、".join(names), rotation_steps=[
                {"name": "2 乙", "action": "Q"}, {"name": "1 甲", "action": "切人"}])
            renderer._get_circular_avatar.reset_mock()
            renderer.render(battle)
            renderer._get_circular_avatar.assert_not_called()
            self.assertLess(renderer.btn_rect[2], 0)

    def test_no_empty_reserve_or_combat_slots(self):
        state = ol.OverlayState(source_tag="在线规划", stage_label="配队", squad_line="甲、乙、丙、丁、戊")
        vm = build_genshin_hud_view_model(state)
        self.assertEqual([g.label for g in vm.groups], ["出战"])
        self.assertEqual(len(vm.groups[0].items), 4)
        state.squad_line += "、己"
        self.assertEqual(len(build_genshin_hud_view_model(state).groups), 2)
        state.in_combat = True
        state.rotation_steps = [{"name": "2 乙", "action": "E"}]
        combat = build_genshin_hud_view_model(state)
        self.assertEqual(len(combat.groups[0].items), 4)
        self.assertTrue(combat.action_mode)
        self.assertEqual(combat.steps[0].action, "E")

    def test_refresh_drops_stale_state(self):
        overlay = ol.LayeredTheaterOverlay.__new__(ol.LayeredTheaterOverlay)
        overlay.state = ol.OverlayState(source_tag="在线视觉", stage_label="伙伴招募",
                                        summary_line="旧推荐", llm_detail="旧理由", squad_line="甲、乙")
        overlay._render_and_present = Mock()
        with tempfile.TemporaryDirectory() as tmp, patch.object(ol, "FORCE_FLAG_PATH", Path(tmp) / "refresh"):
            overlay._trigger_force_recognize()
            self.assertTrue(ol.FORCE_FLAG_PATH.exists())
        self.assertEqual(overlay.state.stage_label, "在线识图")
        self.assertEqual(overlay.state.source_tag, "在线规划")
        self.assertTrue(overlay._status_text()[0].startswith("在线规划"))
        self.assertEqual(overlay.state.squad_line, "")
        self.assertEqual(overlay.state.llm_detail, "")
        self.assertNotIn("旧", overlay.state.summary_line)
        self.assertTrue(overlay._status_text()[1])
        overlay._infer_started_at -= 100
        self.assertFalse(overlay._status_text()[1])
        self.assertEqual(overlay.state.stage_label, "在线错误")
        self.assertEqual(overlay._status_text()[0], "本地读图 · 在线规划")
