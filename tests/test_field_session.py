import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from pojun.games.genshin_theater.act_result import ActResult, classify_banner
from pojun.games.genshin_theater.live_session import LiveSessionConfig, LiveTheaterSession
from pojun.games.genshin_theater.card_ocr import LightweightCardOcr
from pojun.games.genshin_theater.account_store import AccountStore
from pojun.games.genshin_theater.deepseek_analyst import DeepSeekTheaterAnalyst
from pojun.games.genshin_theater.offline_planner import suggest_event
from pojun.games.genshin_theater.runtime_engine import live_step_to_overlay_state
from pojun.games.genshin_theater.hud_theme import build_genshin_hud_view_model


class FieldSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.session = LiveTheaterSession(
            config=LiveSessionConfig(uid="123456789", blocking_analysis=True),
            store=AccountStore(db_path=root / "scratch.db"),
            ocr=LightweightCardOcr(ocr_fn=lambda c: "幻想真境剧诗 剩余时间"),
            analyst=DeepSeekTheaterAnalyst(provider="offline", config_path=root / "none.json"),
        )
        self.frame = Image.new("RGB", (960, 540), (18, 20, 26))

    def test_home_is_neither_team_nor_card_screen(self):
        self.session._menu_screen_worker(self.frame)
        state = live_step_to_overlay_state(self.session._pending)
        vm = build_genshin_hud_view_model(state)
        self.assertEqual(vm.ribbon_title, "剧诗主页")
        self.assertFalse(vm.groups)
        self.assertIn("演出准备", vm.summary_line)

    def test_no_vigor_loss_on_weak_evidence(self):
        s = self.session
        s.ocr = LightweightCardOcr(ocr_fn=lambda c: "")
        prior = (s.progress.current_act, dict(s.progress.vigor_map))
        for i in range(15):
            s._update_combat_state_machine(True, self.frame, i * 100)
        for i in range(10):
            s._update_combat_state_machine(False, self.frame, 1500 + i * 100)
        self.assertEqual(prior, (s.progress.current_act, s.progress.vigor_map))
        for msg in ("挑战失败", "重新挑战", "挑战结束", "演出结算", "未完成挑战", "本幕挑战成功 重新挑战"):
            self.assertNotEqual(classify_banner(msg, True), "win")
        self.assertNotEqual(classify_banner("挑战成功", False), "win")
        s._observe_event_progress({"act":2}, 2500)
        self.assertEqual(s.progress.current_act, 1)
        s._observe_event_progress({"act":2}, 2900)
        s._observe_event_progress({"act":2}, 3300)
        self.assertEqual(s.progress.current_act, 2)
        self.assertEqual(s.progress.vigor_map, prior[1])

    def test_single_banner_then_cancel_never_wins(self):
        gate = ActResult()
        def observe(t, text):
            return gate.observe(self.frame, t, lambda _: text, theater=True, blocking=True)
        self.assertEqual(observe(0, "挑战成功"), "")
        self.assertEqual(observe(400, "演出失败"), "cancel")
        gate.reset()
        self.assertEqual(observe(800, "挑战成功"), "")
        self.assertEqual(observe(1200, "挑战成功"), "win")

    def test_purchase_uses_seen_position_and_currency(self):
        cards = dict(options=["战斗·普通", "伙伴·水元素"], costs=[90,-70], flowers=110)
        pick = suggest_event(cards, None, [])
        self.assertEqual(pick[0], 1)
        self.assertIn("40", pick[1])
        cards["flowers"] = 20
        self.assertIsNone(suggest_event(cards, None, []))
