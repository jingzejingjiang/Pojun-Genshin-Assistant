"""v0.5.0 tests: Multi-account SQLite store, auto-UID ROI, KV-cache full-roster DeepSeek analyst, portable build."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.games.genshin_theater.account_store import (
    AccountStore,
    LiveTheaterProgress,
    extract_uid_from_frame,
    load_local_config,
    save_local_api_key,
)
from pojun.games.genshin_theater.deepseek_analyst import DeepSeekTheaterAnalyst
from pojun.games.genshin_theater.theater_decision import RosterCharacter


def _build_24_char_roster() -> list[RosterCharacter]:
    elems = ("Pyro", "Hydro", "Geo")
    return [
        RosterCharacter(
            key=f"Char_{i:02d}",
            level=80 if i >= 6 else 90,
            constellation=i % 4,
            vigor=2,
            is_carry=(i < 4),
            power_score=130.0 - i * 2.0,
            element=elems[i % 3],
            tags=("pyro_app",) if i % 3 == 0 else (("healer_team",) if i % 3 == 1 else ("geo_break",)),
        )
        for i in range(24)
    ]


class TestV050AccountStoreAndDeepSeek(unittest.TestCase):
    def test_zero_config_api_key_roundtrip_and_uid_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            save_local_api_key("sk-test-123456", config_path=cfg_path)
            loaded = load_local_config(cfg_path)
            self.assertEqual(loaded.get("DEEPSEEK_API_KEY"), "sk-test-123456")

        img = Image.new("RGB", (1920, 1080), (20, 20, 25))
        uid = extract_uid_from_frame(img, ocr_fn=lambda _crop: "UID: 100234567")
        self.assertEqual(uid, "100234567")
        self.assertIsNone(extract_uid_from_frame(img, ocr_fn=lambda _crop: "no digits"))

    def test_multi_account_isolation_login_refresh_and_full_untruncated_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AccountStore(db_path=Path(tmp) / "accounts.db")
            roster24 = _build_24_char_roster()

            prof1, changed1 = store.refresh_account_on_login(
                uid="100000001",
                nickname="主号",
                characters=roster24,
                friend_support_key="Mavuika_C6",
            )
            self.assertTrue(changed1)
            self.assertEqual(len(prof1.characters), 24)

            # Re-login with unchanged box -> changed=False
            _, changed2 = store.refresh_account_on_login(
                uid="100000001",
                nickname="主号",
                characters=roster24,
                friend_support_key="Mavuika_C6",
            )
            self.assertFalse(changed2)

            # Separate account UID is isolated
            prof_b, changed_b = store.refresh_account_on_login(
                uid="200000002",
                nickname="小号",
                characters=roster24[:8],
            )
            self.assertTrue(changed_b)
            self.assertEqual(len(prof_b.characters), 8)
            self.assertEqual(len(store.list_accounts()), 2)

            # Live progress persistence
            prog = LiveTheaterProgress(
                uid="100000001",
                season_id="2026-12",
                current_act=6,
                fantasia_flowers=140,
                vigor_map={"Char_00": 1, "Char_01": 2},
                active_blessings=["蒸发祝福 Lv.2"],
                mystery_caches=["恢复Char_00+1耐力"],
            )
            store.save_live_progress(prog)
            loaded_prog = store.get_live_progress(uid="100000001", season_id="2026-12")
            self.assertIsNotNone(loaded_prog)
            assert loaded_prog is not None
            self.assertEqual(loaded_prog.current_act, 6)
            self.assertEqual(loaded_prog.active_blessings, ["蒸发祝福 Lv.2"])

            # Verify DeepSeek prefix contains ALL 24 characters (NEVER truncated!)
            analyst = DeepSeekTheaterAnalyst(api_key="", config_path=Path(tmp) / "missing.json")
            msgs = analyst.build_messages(
                store=store,
                uid="100000001",
                progress=prog,
                card_options=["遗迹重机集群", "浊水幻灵群落"],
            )
            self.assertEqual(len(msgs), 2)
            self.assertIn("Char_23", msgs[0]["content"])  # 24th char preserved!
            self.assertIn("蒸发祝福 Lv.2", msgs[1]["content"])

            # Verify KV prefix stability: Act 6 and Act 7 produce byte-identical system prefix!
            prog_act7 = LiveTheaterProgress(
                uid="100000001",
                season_id="2026-12",
                current_act=7,
                fantasia_flowers=200,
                vigor_map={"Char_00": 1},
            )
            msgs7 = analyst.build_messages(store=store, uid="100000001", progress=prog_act7)
            self.assertEqual(msgs[0]["content"], msgs7[0]["content"])
            self.assertNotEqual(msgs[1]["content"], msgs7[1]["content"])

    def test_deepseek_live_decision_mock_and_offline_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AccountStore(db_path=Path(tmp) / "accounts.db")
            store.refresh_account_on_login(
                uid="100000001",
                characters=_build_24_char_roster(),
                friend_support_key="Mavuika_C6",
            )
            prog = LiveTheaterProgress(
                uid="100000001",
                season_id="2026-12",
                current_act=6,
                fantasia_flowers=120,
            )

            # Explicit offline mode
            offline = DeepSeekTheaterAnalyst(api_key="", provider="offline", config_path=Path(tmp) / "missing.json")
            res_off = offline.analyze_live_decision(
                store=store,
                uid="100000001",
                progress=prog,
                card_options=["战斗事件 · 浊水幻灵群落", "战斗事件 · 遗迹重机集群"],
            )
            self.assertEqual(res_off.source, "offline-rules")
            self.assertTrue(res_off.short_verdict)

            # Live DeepSeek path (mocked HTTP)
            online = DeepSeekTheaterAnalyst(api_key="sk-live-mock", config_path=Path(tmp) / "missing.json")
            fake_json = {
                "short_verdict": "第6幕优先破岩盾 · 选遗迹重机",
                "detailed_reasoning": "带岩系破盾，留满命玛薇卡给第10幕。",
                "recommended_squad": ["Char_02", "Char_05", "Char_01", "Char_00"],
                "recommended_card_index": 1,
            }
            with patch.object(online, "_post_chat_completions", return_value=fake_json):
                res_on = online.analyze_live_decision(
                    store=store,
                    uid="100000001",
                    progress=prog,
                    card_options=["战斗事件 · 浊水幻灵群落", "战斗事件 · 遗迹重机集群"],
                )
            self.assertEqual(res_on.source, "deepseek")
            self.assertEqual(res_on.recommended_card_index, 1)
            self.assertEqual(len(res_on.recommended_squad), 4)

    def test_portable_packager_and_workflow_files_exist(self) -> None:
        self.assertTrue((ROOT / "scripts" / "build_portable.ps1").exists())
        self.assertTrue((ROOT / ".github" / "workflows" / "release-portable.yml").exists())


if __name__ == "__main__":
    unittest.main()
