"""Regression tests for P0 fixes: offline/ollama routing, error surfacing, GOOD BOM resilience, headless core guards."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.games.genshin_theater.account_store import AccountStore, LiveTheaterProgress
from pojun.games.genshin_theater.deepseek_analyst import DeepSeekTheaterAnalyst
from pojun.games.genshin_theater.theater_decision import TheaterRunState
from pojun.games.genshin_theater.zero_config import ensure_runtime_config
from pojun.importers.irminsul_bridge import IrminsulBridge


class TestP0Fixes(unittest.TestCase):
    def test_offline_provider_ignores_env_key_and_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = tmp_path / "config.json"
            cfg.write_text(json.dumps({"AI_PROVIDER": "offline"}), encoding="utf-8")
            with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "sk-should-be-ignored"}):
                analyst = DeepSeekTheaterAnalyst(config_path=cfg)
                self.assertEqual(analyst.provider, "offline")
                self.assertEqual(analyst.api_key, "")

                called = False

                def _boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
                    nonlocal called
                    called = True
                    raise AssertionError("network must not be called in offline mode")

                analyst._request = _boom  # type: ignore[method-assign]
                store = AccountStore(tmp_path / "accounts.db")
                prog = LiveTheaterProgress(uid="100000001", season_id="s1", current_act=1, max_act=10)
                res = analyst.analyze_live_decision(store=store, uid="100000001", progress=prog)
                self.assertFalse(called)
                self.assertEqual(res.source, "offline-rules")

    def test_ollama_loopback_omits_empty_auth_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = tmp_path / "config.json"
            cfg.write_text(
                json.dumps(
                    {
                        "AI_PROVIDER": "ollama",
                        "DEEPSEEK_BASE_URL": "http://127.0.0.1:11434/v1",
                        "DEEPSEEK_MODEL": "qwen2.5:7b",
                    }
                ),
                encoding="utf-8",
            )
            env_patch = {"DEEPSEEK_API_KEY": ""}
            with patch.dict("os.environ", env_patch):
                import os

                os.environ.pop("DEEPSEEK_API_KEY", None)
                analyst = DeepSeekTheaterAnalyst(config_path=cfg)
                self.assertEqual(analyst.provider, "ollama")
                self.assertEqual(analyst.api_key, "")

                captured_headers: dict[str, str] = {}

                class _FakeResp:
                    def __enter__(self) -> "_FakeResp":
                        return self

                    def __exit__(self, *args: Any) -> None:
                        return None

                    def read(self) -> bytes:
                        payload = {
                            "choices": [
                                {
                                    "message": {
                                        "content": json.dumps(
                                            {
                                                "short_verdict": "测试结论",
                                                "detailed_reasoning": "• 正常",
                                                "start_4": [],
                                                "keep_2": [],
                                                "recommended_squad": [],
                                                "recommended_card_index": -1,
                                            }
                                        )
                                    }
                                }
                            ]
                        }
                        return json.dumps(payload).encode("utf-8")

                def _fake_urlopen(req: Any, timeout: float = 10.0) -> _FakeResp:
                    captured_headers.update({k.lower(): v for k, v in req.header_items()})
                    return _FakeResp()

                with patch("urllib.request.urlopen", _fake_urlopen):
                    store = AccountStore(tmp_path / "accounts.db")
                    prog = LiveTheaterProgress(uid="100000002", season_id="s1", current_act=1, max_act=10)
                    res = analyst.analyze_live_decision(store=store, uid="100000002", progress=prog)
                self.assertNotIn("authorization", captured_headers)
                self.assertEqual(res.source, "deepseek")

    def test_remote_error_surfaces_error_without_silent_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            analyst = DeepSeekTheaterAnalyst(
                api_key="sk-dummy-test",
                base_url="https://api.deepseek.com/v1",
                provider="deepseek",
                config_path=tmp_path / "missing.json",
            )

            def _fail(*args: Any, **kwargs: Any) -> dict[str, Any]:
                raise urllib.error.HTTPError(
                    "https://api.deepseek.com/v1/chat/completions", 401, "Unauthorized", None, None  # type: ignore[arg-type]
                )

            analyst._request = _fail  # type: ignore[method-assign]
            store = AccountStore(tmp_path / "accounts.db")
            prog = LiveTheaterProgress(uid="100000003", season_id="s1", current_act=1, max_act=10)
            res = analyst.analyze_live_decision(store=store, uid="100000003", progress=prog)
            self.assertEqual(res.source, "error")
            self.assertEqual(res.recommended_squad, [])
            self.assertIsNone(res.recommended_card_index)
            self.assertIn("401", res.error)
            self.assertIn("401", analyst.last_error)

    def test_ensure_runtime_config_skips_prompt_for_offline_and_ollama(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            called = False

            def _no_tk(*args: Any, **kwargs: Any) -> bool:
                nonlocal called
                called = True
                return False

            with patch("pojun.games.genshin_theater.zero_config.prompt_api_key_tk", _no_tk), patch.dict(
                "os.environ", {}, clear=False
            ):
                import os

                os.environ.pop("DEEPSEEK_API_KEY", None)
                for prov in ("offline", "ollama"):
                    cfg = tmp_path / f"{prov}.json"
                    cfg.write_text(json.dumps({"AI_PROVIDER": prov}), encoding="utf-8")
                    out = ensure_runtime_config(cfg, interactive=True)
                    self.assertEqual(out.get("AI_PROVIDER"), prov)
            self.assertFalse(called)

    def test_from_good_json_bom_and_malformed_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bom_good.json"
            data = {
                "format": "GOOD",
                "version": 3,
                "characters": [
                    "bad-item",
                    {"key": "Furina", "level": "90", "constellation": "bad", "talent": "oops"},
                ],
                "weapons": ["bad", {"location": "Furina", "level": "not-int"}],
                "artifacts": [None, {"location": "Furina", "level": 20}],
            }
            p.write_text("\ufeff" + json.dumps(data), encoding="utf-8")
            state = TheaterRunState.from_good_json(p)
            self.assertEqual(len(state.roster), 1)
            self.assertEqual(state.roster[0].key, "Furina")

    def test_headless_requires_admin_and_failed_run_does_not_lock_first_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "accounts.db"
            watch = tmp_path / "imports"
            watch.mkdir()
            fake_gui = tmp_path / "irminsul.exe"
            fake_gui.write_bytes(b"gui")
            fake_core = tmp_path / "tv_capture_core.exe"
            fake_core.write_bytes(b"core")

            # Non-admin check
            b_non_admin = IrminsulBridge(
                db_path=db_path,
                irminsul_exe=fake_gui,
                headless_exe=fake_core,
                watch_dirs=[watch],
                is_admin_fn=lambda: False,
            )
            r_admin = b_non_admin.first_run_auto_scan_once(uid="100000010", user_confirmed=True)
            self.assertEqual(r_admin.status, "requires_admin")
            self.assertFalse(b_non_admin.is_initial_scan_done())

            # Admin + non-zero exit with no file -> error, initial_scan_done stays False, redacted log
            class _FailProc:
                def __init__(self) -> None:
                    self.stdout = io.StringIO("fatal sk-secret1234567890 failed\n")

                def poll(self) -> int:
                    return 2

                def wait(self, timeout: float | None = None) -> int:
                    return 2

            b_fail = IrminsulBridge(
                db_path=db_path,
                irminsul_exe=fake_gui,
                headless_exe=fake_core,
                watch_dirs=[watch],
                popen_fn=lambda cmd, **kw: _FailProc(),
                is_admin_fn=lambda: True,
            )
            r_fail = b_fail.first_run_auto_scan_once(uid="100000010", user_confirmed=True)
            self.assertEqual(r_fail.status, "error")
            self.assertNotIn("sk-secret1234567890", r_fail.message)
            self.assertIn("sk-***", r_fail.message)
            self.assertFalse(b_fail.is_initial_scan_done())


if __name__ == "__main__":
    unittest.main()
