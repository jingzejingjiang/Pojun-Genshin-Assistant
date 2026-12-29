"""Unit tests for v0.6.0 runtime refactor:
- 3-thread AsyncOverlayRuntime mailbox
- Off-thread card OCR & throttled UID OCR (zero main-thread blocking)
- Run state machine (combat -> exit deducts vigor & advances act)
- Brain -> small-brain party sync
- Zero-config GOOD discovery & opening-cast trial seeding
- Hotkey regression guard (VK_F9=0x78, VK_F10=0x79)
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import scripts.run_overlay_v2 as overlay_cli
from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.account_store import AccountStore
from pojun.games.genshin_theater.adapter import GenshinTheaterAdapter
from pojun.games.genshin_theater.card_ocr import LightweightCardOcr
from pojun.games.genshin_theater.deepseek_analyst import (
    DeepSeekTheaterAnalyst,
    LiveDecisionResult,
)
from pojun.games.genshin_theater.live_session import (
    LiveSessionConfig,
    LiveTheaterSession,
)
from pojun.games.genshin_theater.runtime_engine import AsyncOverlayRuntime
from pojun.games.genshin_theater.zero_config import (
    discover_latest_good_json,
    seed_opening_cast_if_empty,
)


def _make_card_frame() -> Image.Image:
    img = Image.new("RGB", (1920, 1080), (18, 18, 24))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, 1919, 70), fill=(12, 12, 18))
    for x1, x2 in ((300, 620), (790, 1110), (1280, 1600)):
        draw.rectangle((x1, 300, x2, 760), fill=(205, 192, 168))
        draw.rectangle((x1 + 12, 312, x2 - 12, 748), fill=(70, 64, 58))
    return img


class TestV060RuntimeRefactor(unittest.TestCase):
    def test_hotkeys_match_win32_vk_f9_and_vk_f10(self) -> None:
        from pojun.overlay_layered import VK_F9 as LAYERED_VK_F9

        self.assertEqual(LAYERED_VK_F9, 0x78)
        self.assertEqual(overlay_cli.VK_F10, 0x79)
        self.assertEqual(overlay_cli.VK_F11, 0x7A)

    def test_zero_config_good_discovery_and_opening_cast_seed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "random.json").write_text('{"foo": 1}', encoding="utf-8")
            good_old = root / "genshin_old_GOOD.json"
            good_old.write_text(
                json.dumps({"format": "GOOD", "version": 2, "characters": []}),
                encoding="utf-8",
            )
            time.sleep(0.02)
            good_new = root / "bettergi_GOOD.json"
            good_new.write_text(
                json.dumps({"format": "GOOD", "version": 2, "characters": [{"key": "Furina", "level": 90}]}),
                encoding="utf-8",
            )
            found = discover_latest_good_json([root])
            self.assertEqual(found, good_new)

            store = AccountStore(db_path=root / "accounts.db")
            from pojun.games.genshin_theater.season_db import SeasonData, SeasonDatabase

            fake_db = MagicMock(spec=SeasonDatabase)
            fake_db.get_active_season.return_value = SeasonData(
                season_id="2027-01",
                season_number=33,
                elements=["Electro", "Cryo", "Anemo"],
                opening_characters=["YaeMiko", "Beidou", "Sandrone", "Charlotte", "Mizuki", "Jahoda"],
            )
            seeded = seed_opening_cast_if_empty(store, "100999888", season_db=fake_db)
            self.assertTrue(seeded)
            acct = store.get_account("100999888")
            self.assertIsNotNone(acct)
            self.assertEqual(len(acct.characters), 6)
            # Second call is a no-op
            self.assertFalse(seed_opening_cast_if_empty(store, "100999888", season_db=fake_db))

    def test_async_card_ocr_does_not_block_step_and_syncs_squad_to_adapter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AccountStore(db_path=Path(td) / "accounts.db")
            adapter = GenshinTheaterAdapter(party_names=["芙宁娜", "那维莱特", "枫原万叶", "希诺宁"])

            def slow_ocr(_crop: Image.Image) -> str:
                time.sleep(0.35)
                return "战斗事件 · 遗迹重机集群"

            analyst = DeepSeekTheaterAnalyst(api_key="")
            analyst.analyze_live_decision = MagicMock(
                return_value=LiveDecisionResult(
                    short_verdict="选第1张 · 保留主力",
                    detailed_reasoning="测试理由",
                    recommended_squad=["Arlecchino", "Bennett", "Xingqiu", "Navia"],
                    recommended_card_index=0,
                    source="deepseek",
                    latency_ms=42.0,
                )
            )
            session = LiveTheaterSession(
                config=LiveSessionConfig(
                    uid="100123456",
                    auto_discover_good=False,
                    blocking_analysis=False,
                ),
                store=store,
                analyst=analyst,
                adapter=adapter,
                ocr=LightweightCardOcr(ocr_fn=slow_ocr),
            )
            frame = _make_card_frame()
            # Production step() enforces strict mutual-exclusion header routing & SceneGate throttling:
            # non-blocking calls return None immediately without hammering OCR.
            self.assertIsNone(session.step(frame, now_ms=0.0))
            session._scene_gate.is_static_frame = lambda _f: (False, 0)  # type: ignore[method-assign]
            self.assertIsNone(session.step(frame, now_ms=400.0))

            # Exercise the async card-OCR worker path directly (zero main-thread blocking).
            t0 = time.perf_counter()
            step = session._analyze_card_screen(frame)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertIsNotNone(step)
            self.assertIn("大脑分析中", step.summary)
            # Must return immediately without waiting for slow_ocr (3 * 350ms = 1050ms)
            self.assertLess(elapsed_ms, 650.0)

            # Poll until background worker completes (without hammering 1080p analyze_hud)
            result = None
            for _ in range(15):
                time.sleep(0.15)
                polled = session.step(frame, now_ms=500.0)
                if polled is not None and polled.decision is not None:
                    result = polled
                    break
            self.assertIsNotNone(result)
            self.assertEqual(result.summary, "选第1张 · 保留主力")
            self.assertEqual(
                [adapter.party_slots[i] for i in (1, 2, 3, 4)],
                ["Arlecchino", "Bennett", "Xingqiu", "Navia"],
            )

    def test_run_state_machine_requires_confirmed_victory_after_combat(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AccountStore(db_path=Path(td) / "accounts.db")
            adapter = GenshinTheaterAdapter(party_names=["Arlecchino", "Bennett", "Furina", "Xingqiu"])

            combat_snap = HudSnapshot(game_id="genshin_theater", scene="combat", active_slot=1)
            idle_snap = HudSnapshot(game_id="genshin_theater", scene="unknown", active_slot=None)
            state_box = {"snap": combat_snap}
            adapter.analyze_hud = lambda _img: state_box["snap"]  # type: ignore[method-assign]
            from pojun.games.genshin_theater.theater_decision import RosterCharacter

            store.refresh_account_on_login(
                uid="100888777",
                characters=[
                    RosterCharacter(key="Arlecchino", level=90, power_score=145.0, is_carry=True),
                    RosterCharacter(key="Bennett", level=80, power_score=118.0),
                    RosterCharacter(key="Furina", level=90, power_score=150.0, is_carry=True),
                    RosterCharacter(key="Xingqiu", level=80, power_score=115.0),
                ],
            )
            session = LiveTheaterSession(
                config=LiveSessionConfig(
                    uid="100888777",
                    auto_discover_good=False,
                    blocking_analysis=True,
                    min_combat_frames_for_act=3,
                    exit_combat_frames_for_act=2,
                ),
                store=store,
                analyst=DeepSeekTheaterAnalyst(api_key=""),
                adapter=adapter,
            )
            self.assertEqual(session.progress.current_act, 1)
            self.assertEqual(session.progress.vigor_map.get("Arlecchino"), 2)

            blank = Image.new("RGB", (64, 64), (0, 0, 0))
            for i in range(3):
                session.step(blank, now_ms=float(i * 100))
            state_box["snap"] = idle_snap
            for i in range(2):
                session.step(blank, now_ms=float((i + 4) * 100))

            self.assertEqual(session.progress.current_act, 1)
            self.assertEqual(session.progress.vigor_map.get("Bennett"), 2)
            session.ocr = LightweightCardOcr(ocr_fn=lambda _: "本幕挑战成功")
            for stamp in (900, 1300, 1700):
                session.step(blank, now_ms=stamp)
            self.assertEqual(session.progress.current_act, 2)
            self.assertEqual(session.progress.vigor_map.get("Arlecchino"), 1)
            self.assertEqual(session.progress.vigor_map.get("Bennett"), 1)
            saved = store.get_live_progress(uid="100888777", season_id=session.progress.season_id)
            self.assertIsNotNone(saved)
            self.assertEqual(saved.current_act, 2)

    def test_uid_ocr_is_cooldown_throttled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AccountStore(db_path=Path(td) / "accounts.db")
            calls = {"n": 0}
            session = LiveTheaterSession(
                config=LiveSessionConfig(
                    uid="",
                    auto_discover_good=False,
                    blocking_analysis=True,
                    uid_retry_interval_ms=5000.0,
                ),
                store=store,
                analyst=DeepSeekTheaterAnalyst(api_key=""),
            )
            session.ocr = LightweightCardOcr(
                ocr_fn=lambda _c: (calls.__setitem__("n", calls["n"] + 1) or "")
            )
            frame = Image.new("RGB", (1920, 1080), (0, 0, 0))
            session.ensure_account(frame, now_ms=0.0)
            session.ensure_account(frame, now_ms=1000.0)
            session.ensure_account(frame, now_ms=4000.0)
            self.assertEqual(calls["n"], 1)
            session.ensure_account(frame, now_ms=5500.0)
            self.assertEqual(calls["n"], 2)

    def test_async_overlay_runtime_publishes_to_mailbox(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AccountStore(db_path=Path(td) / "accounts.db")
            adapter = GenshinTheaterAdapter(party_names=["Arlecchino", "Bennett", "Furina", "Xingqiu"])
            adapter.analyze_hud = lambda _img: HudSnapshot(  # type: ignore[method-assign]
                game_id="genshin_theater", scene="combat", active_slot=1, skill_ready=True
            )
            session = LiveTheaterSession(
                config=LiveSessionConfig(uid="100555666", auto_discover_good=False),
                store=store,
                analyst=DeepSeekTheaterAnalyst(api_key=""),
                adapter=adapter,
            )

            class _FakeGrabber:
                def grab(self):
                    return Image.new("RGB", (64, 64), (10, 10, 10)), None

                def close(self) -> None:
                    pass

            rt = AsyncOverlayRuntime(grabber=_FakeGrabber(), session=session, fps=25.0)
            rt.start()
            try:
                step = None
                for _ in range(30):
                    time.sleep(0.02)
                    step = rt.poll_step()
                    if step is not None:
                        break
                self.assertIsNotNone(step)
                self.assertTrue(step.in_combat)
                self.assertGreater(rt.frames_processed, 0)
            finally:
                rt.stop()


if __name__ == "__main__":
    unittest.main()
