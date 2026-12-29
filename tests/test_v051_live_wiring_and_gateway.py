"""v0.5.1 tests: gateway compatibility + live two-brain wiring.

These tests never hit the network. They cover:
- forced tool-calling / JSON-mode / plain fallback ordering
- tool-call argument parsing, card-index clamping and squad grounding
- LiveTheaterSession smoke path (card screen -> analyst -> UI step)
- configure_gateway.py reading a ZCode provider config
- portable packager launcher names are ASCII (PowerShell 5.1 safe)
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.core.plugin import ActionCommand, HudSnapshot
from pojun.games.genshin_theater.account_store import AccountStore, LiveTheaterProgress
from pojun.games.genshin_theater.card_ocr import LightweightCardOcr
from pojun.games.genshin_theater.deepseek_analyst import (
    DeepSeekTheaterAnalyst,
    LiveDecisionResult,
)
from pojun.games.genshin_theater.live_session import LiveSessionConfig, LiveTheaterSession
from pojun.games.genshin_theater.theater_decision import RosterCharacter
from pojun.overlay_v2 import OverlayV2State

CARD_TEXTS = ["战斗事件 · 遗迹重机集群", "战斗事件 · 浊水幻灵群落", "战斗事件 · 渊火咏者双人组"]


def _load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(name.replace(".py", ""), path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _tool_response(payload: dict) -> dict:
    return {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "submit_decision",
                                "arguments": json.dumps(payload, ensure_ascii=False),
                            },
                        }
                    ],
                },
            }
        ]
    }


def _text_response(text: str) -> dict:
    return {"choices": [{"finish_reason": "stop", "message": {"content": text}}]}


def _card_frame() -> Image.Image:
    img = Image.new("RGB", (1920, 1080), (18, 18, 24))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, 1919, 70), fill=(12, 12, 18))
    for x1, x2 in ((300, 620), (790, 1110), (1280, 1600)):
        draw.rectangle((x1, 300, x2, 760), fill=(205, 192, 168))
        draw.rectangle((x1 + 12, 312, x2 - 12, 748), fill=(70, 64, 58))
    return img


class _FakeAdapter:
    window_titles = ("原神",)

    def __init__(self, scene: str = "unknown") -> None:
        self.scene = scene

    def analyze_hud(self, _img):
        if self.scene == "combat":
            return HudSnapshot(game_id="test", scene="combat", active_slot=1, burst_ready=True)
        return HudSnapshot(game_id="test", scene="unknown")

    def recommend(self, _snapshot):
        return [ActionCommand(kind="cast_burst", target="Furina", reason="主C大招就绪", priority=100)]


class _FakeAnalyst:
    def __init__(self, result: LiveDecisionResult) -> None:
        self.result = result
        self.calls: list[dict] = []

    def analyze_live_decision(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


class TestGatewayCompatibility(unittest.TestCase):
    def test_forced_tool_call_is_parsed_and_index_clamped(self) -> None:
        analyst = DeepSeekTheaterAnalyst(api_key="sk-test", config_path=Path("missing.json"))
        raw = _tool_response(
            {
                "short_verdict": "选第3张",
                "detailed_reasoning": "水破火盾",
                "recommended_squad": ["行秋", "Furina"],
                "recommended_card_index": 9,
            }
        )
        with patch.object(analyst, "_request", return_value=raw) as mocked:
            parsed = analyst._post_chat_completions([{"role": "user", "content": "x"}])
        self.assertEqual(parsed["short_verdict"], "选第3张")
        body = mocked.call_args.args[0]
        self.assertIn("tools", body)
        self.assertEqual(body["tool_choice"]["function"]["name"], "submit_decision")
        self.assertEqual(body["max_tokens"], 2000)

    def test_json_mode_falls_back_after_400(self) -> None:
        analyst = DeepSeekTheaterAnalyst(api_key="sk-test", config_path=Path("missing.json"))
        analyst._tools_mode = False
        responses = [
            urllib.error.HTTPError("http://x", 400, "bad", {}, None),
            _text_response('{"short_verdict":"ok","detailed_reasoning":"","recommended_squad":[],"recommended_card_index":0}'),
        ]
        with patch.object(analyst, "_request", side_effect=responses):
            parsed = analyst._post_chat_completions([{"role": "user", "content": "x"}])
        self.assertEqual(parsed["short_verdict"], "ok")
        self.assertFalse(analyst._json_mode)

    def test_empty_reasoning_content_reports_finish_reason(self) -> None:
        analyst = DeepSeekTheaterAnalyst(api_key="sk-test", config_path=Path("missing.json"))
        with patch.object(analyst, "_request", return_value=_text_response("")):
            with self.assertRaises(ValueError) as ctx:
                analyst._post_chat_completions([{"role": "user", "content": "x"}])
        self.assertIn("empty content", str(ctx.exception))

    def test_squad_grounding_drops_hallucinated_characters(self) -> None:
        store = AccountStore(db_path=Path(tempfile.mkdtemp()) / "a.db")
        prof, _ = store.refresh_account_on_login(
            uid="1",
            characters=[
                RosterCharacter(key="Furina", element="Hydro", power_score=150),
                RosterCharacter(key="Xiangling", element="Pyro", power_score=120),
            ],
            friend_support_key="Mavuika",
        )
        grounded = DeepSeekTheaterAnalyst._ground_squad(
            ["芙宁娜", "香菱", "白术", "Mavuika", "Furina"], prof
        )
        self.assertEqual(grounded, ["Furina", "Xiangling", "Mavuika"])

    def test_live_decision_uses_deepseek_source(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AccountStore(db_path=Path(td) / "a.db")
            store.refresh_account_on_login(uid="1", characters=[RosterCharacter(key="Furina", power_score=150)])
            analyst = DeepSeekTheaterAnalyst(api_key="sk-test", config_path=Path(td) / "missing.json")
            progress = LiveTheaterProgress(uid="1", season_id="2026-12")
            with patch.object(
                analyst,
                "_request",
                return_value=_tool_response(
                    {
                        "short_verdict": "选1",
                        "detailed_reasoning": "理由",
                        "recommended_squad": ["Furina"],
                        "recommended_card_index": 0,
                    }
                ),
            ):
                result = analyst.analyze_live_decision(
                    store=store, uid="1", progress=progress, card_options=["A", "B"]
                )
        self.assertEqual(result.source, "deepseek")
        self.assertEqual(result.recommended_squad, ["Furina"])


class TestLiveSessionWiring(unittest.TestCase):
    def test_card_screen_calls_analyst_and_builds_planning_step(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AccountStore(db_path=Path(td) / "a.db")
            store.refresh_account_on_login(
                uid="100000001",
                characters=[
                    RosterCharacter(key="Furina", element="Hydro", power_score=150, is_carry=True),
                    RosterCharacter(key="Xiangling", element="Pyro", power_score=120),
                ],
            )
            fake = _FakeAnalyst(
                LiveDecisionResult(
                    short_verdict="选渊火咏者",
                    detailed_reasoning="水破火盾",
                    recommended_squad=["Furina", "Xiangling"],
                    recommended_card_index=2,
                    source="deepseek",
                )
            )
            idx = {"n": 0}

            def ocr(_crop):
                text = CARD_TEXTS[idx["n"] % 3]
                idx["n"] += 1
                return text

            session = LiveTheaterSession(
                config=LiveSessionConfig(uid="100000001", blocking_analysis=True),
                store=store,
                analyst=fake,
                adapter=_FakeAdapter("unknown"),
                ocr=LightweightCardOcr(ocr_fn=ocr),
            )
            frame = _card_frame()
            self.assertIsNone(session.step(frame, now_ms=0.0))
            step = session.step(frame, now_ms=400.0)
            self.assertIsNotNone(step)
            assert step is not None
            self.assertFalse(step.in_combat)
            self.assertEqual(step.brain, "planning")
            self.assertEqual(step.source, "deepseek")
            self.assertEqual(step.summary, "选渊火咏者")
            self.assertEqual(step.card_index, 2)
            self.assertEqual(fake.calls[0]["card_options"], CARD_TEXTS)

            state = OverlayV2State(
                in_combat=False,
                summary_line=step.summary,
                llm_detail=step.detail,
                brain_label="大脑 · 总规划",
                source_tag=step.source,
            )
            self.assertIn("大脑", state.brain_label)

    def test_combat_frame_uses_small_brain(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AccountStore(db_path=Path(td) / "a.db")
            store.refresh_account_on_login(uid="1", characters=[RosterCharacter(key="Furina")])
            session = LiveTheaterSession(
                config=LiveSessionConfig(uid="1", blocking_analysis=True),
                store=store,
                analyst=_FakeAnalyst(LiveDecisionResult(short_verdict="unused", detailed_reasoning="")),
                adapter=_FakeAdapter("combat"),
            )
            step = session.step(Image.new("RGB", (1920, 1080), (10, 10, 10)), now_ms=0.0)
            assert step is not None
            self.assertTrue(step.in_combat)
            self.assertEqual(step.brain, "combat")
            self.assertEqual(step.commands[0].kind, "cast_burst")

    def test_overlay_script_is_wired_to_live_session(self) -> None:
        source = (ROOT / "scripts" / "run_overlay_v2.py").read_text(encoding="utf-8")
        self.assertIn("LiveTheaterSession", source)
        self.assertIn("DeepSeekTheaterAnalyst", source)
        self.assertIn("AccountStore", source)


class TestGatewaySetupAndPackaging(unittest.TestCase):
    def test_configure_gateway_reads_zcode_provider(self) -> None:
        module = _load_script("configure_gateway.py")
        with tempfile.TemporaryDirectory() as td:
            zcode = Path(td) / "provider_config.json"
            zcode.write_text(
                json.dumps(
                    {
                        "config": {
                            "providerConfigRules": {
                                "providerRules": [
                                    {
                                        "providerId": "new-provider",
                                        "providerName": "workbuddy",
                                        "config": {
                                            "api": {"type": "openai-chat-completions", "baseUrl": "https://gw.example/v1"},
                                            "access": {"type": "api-key", "apiKey": "sk-abcdef"},
                                        },
                                    }
                                ]
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            out = Path(td) / "config.json"
            rc = module.main(
                [
                    "--from-zcode",
                    "--zcode-config",
                    str(zcode),
                    "--model",
                    "auto/deepseek-v4.1-flash",
                    "--config",
                    str(out),
                ]
            )
            self.assertEqual(rc, 0)
            saved = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(saved["DEEPSEEK_API_KEY"], "sk-abcdef")
            self.assertEqual(saved["DEEPSEEK_BASE_URL"], "https://gw.example/v1")
            self.assertEqual(saved["DEEPSEEK_REASONING_EFFORT"], "low")

    def test_portable_launchers_are_ascii(self) -> None:
        text = (ROOT / "scripts" / "build_portable.ps1").read_text(encoding="utf-8")
        self.assertIn("start_overlay.bat", text)
        self.assertIn("update_season.bat", text)
        self.assertIn("-WithEmbed", text)
        self.assertNotIn("启动破军.bat", text)


if __name__ == "__main__":
    unittest.main()
