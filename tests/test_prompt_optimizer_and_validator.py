#!/usr/bin/env python3
"""Offline unit tests for two-layer display/global_plan prompt optimizer & validator."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.games.genshin_theater import prompt_optimizer as po
from pojun.games.genshin_theater import season_validator as sv


HERE = Path(__file__).resolve().parent
SEASON_PATH = HERE.parent / "pojun" / "games" / "genshin_theater" / "2026-12.json"


def _load_season() -> dict:
    return json.loads(SEASON_PATH.read_text(encoding="utf-8"))


def _sample_state(scene_state: str = "team_setup", act: int = 1) -> dict:
    state = {
        "season_id": "2026-12",
        "scene_state": scene_state,
        "act": act,
        "opening_cast": ["阿蕾奇诺", "班尼特", "芙宁娜", "行秋", "娜维娅", "叶洛亚"],
        "standby_pool": ["香菱", "久岐忍", "钟离", "夜兰", "芭芭拉"],
        "disabled_special_guests": ["恰斯卡", "基尼奇"],
        "stamina": {"阿蕾奇诺": 2, "芙宁娜": 2},
        "upcoming_boss_acts": [3, 6, 8, 10],
    }
    if scene_state == "card_select":
        state["candidate_cards"] = ["蒸发强化Lv1", "邀请待命角色", "幻剧之花+15"]
    return state


def _valid_global_plan() -> dict:
    return {
        "standby_roles": [
            {"name": "夜兰", "role": "副C"},
            {"name": "钟离", "role": "破盾"},
            {"name": "芭芭拉", "role": "奶盾"},
        ],
        "support_boss": {
            "support": "高命那维莱特",
            "acts": [
                {"act": 3, "key": "芙宁娜", "note": "芒性关力场"},
                {"act": 6, "key": "娜维娅", "note": "岩系破盾"},
                {"act": 8, "key": "芭芭拉", "note": "奶满清减益"},
                {"act": 10, "key": "阿蕾奇诺", "note": "火点榴果"},
            ],
        },
    }


def _valid_team_setup_json() -> str:
    return json.dumps(
        {
            "display": {
                "opening_deploy": ["阿蕾奇诺", "班尼特", "行秋", "叶洛亚"],
                "opening_reserve": ["芙宁娜", "娜维娅"],
                "next_action": "点确认开始，先补奶盾待命",
            },
            "global_plan": _valid_global_plan(),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _valid_act_prep_json() -> str:
    return json.dumps(
        {
            "display": {
                "lineup": ["阿蕾奇诺", "班尼特", "行秋", "叶洛亚"],
                "tip": "火水蒸发速通，保留主力耐力",
            },
            "global_plan": _valid_global_plan(),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _valid_card_select_json() -> str:
    return json.dumps(
        {
            "display": {
                "card": "幻剧之花+15",
                "reason": "前期越早拿收益越高",
            },
            "global_plan": _valid_global_plan(),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


class TestSeasonValidator(unittest.TestCase):
    def test_2026_12_official_file_passes(self) -> None:
        self.assertEqual(sv.validate_season_file(SEASON_PATH, expected_season_id="2026-12"), [])

    def test_rejects_personal_or_fallback_keys(self) -> None:
        dirty = _load_season()
        dirty["user_roster"] = ["demo_char_a"]
        dirty["local_fallback"] = {"display": {}}
        errors = sv.validate_season_data(dirty, expected_season_id="2026-12")
        self.assertTrue(any("user_roster" in e for e in errors))
        self.assertTrue(any("local_fallback" in e for e in errors))

    def test_rejects_wrong_opening_count(self) -> None:
        dirty = _load_season()
        dirty["official_opening_cast"] = dirty["official_opening_cast"][:5]
        errors = sv.validate_season_data(dirty)
        self.assertTrue(any("exactly 6" in e for e in errors))


class TestTwoLayerScoping(unittest.TestCase):
    def test_valid_team_setup_and_run_confirm_modal(self) -> None:
        for sc in ("team_setup", "run_confirm_modal"):
            parsed = po.validate_decision_payload(_valid_team_setup_json(), _sample_state(sc))
            fg = po.format_overlay_display(parsed)
            self.assertEqual(len(fg["opening_deploy"]), 4)
            self.assertEqual(len(fg["opening_reserve"]), 2)
            self.assertNotIn("support_boss", fg)
            self.assertIn("support_boss", parsed["global_plan"])

    def test_valid_act_prep_and_card_select(self) -> None:
        act_parsed = po.validate_decision_payload(_valid_act_prep_json(), _sample_state("act_prep", act=1))
        self.assertEqual(len(po.format_overlay_display(act_parsed)["lineup"]), 4)

        card_parsed = po.validate_decision_payload(
            _valid_card_select_json(), _sample_state("card_select", act=2)
        )
        self.assertEqual(po.format_overlay_display(card_parsed)["card"], "幻剧之花+15")

    def test_rejects_global_boss_leak_in_display_on_non_boss_scene(self) -> None:
        bad = json.loads(_valid_team_setup_json())
        bad["display"]["next_action"] = "第10幕用火点贪食匿叶龙山王榴果"
        with self.assertRaises(po.DecisionValidationError) as ctx:
            po.validate_decision_payload(
                json.dumps(bad, ensure_ascii=False), _sample_state("team_setup", act=1)
            )
        self.assertIn("leaked", str(ctx.exception))

        bad_act1 = json.loads(_valid_act_prep_json())
        bad_act1["display"]["tip"] = "统筹10幕全局规划留人"
        with self.assertRaises(po.DecisionValidationError):
            po.validate_decision_payload(
                json.dumps(bad_act1, ensure_ascii=False), _sample_state("act_prep", act=1)
            )

    def test_rejects_disabled_special_guest_in_either_layer(self) -> None:
        bad = json.loads(_valid_team_setup_json())
        bad["global_plan"]["support_boss"]["support"] = "恰斯卡"
        with self.assertRaises(po.DecisionValidationError) as ctx:
            po.validate_decision_payload(json.dumps(bad, ensure_ascii=False), _sample_state())
        self.assertIn("恰斯卡", str(ctx.exception))

    def test_rejects_data_gap_fluff_marker(self) -> None:
        bad_text = _valid_team_setup_json() + "\n【数据缺口说明】未提供命座"
        with self.assertRaises(po.DecisionValidationError):
            po.validate_decision_payload(bad_text, _sample_state())


class TestCacheDedupAndBreaker(unittest.TestCase):
    def test_prefix_stability_across_scene_states(self) -> None:
        season = _load_season()
        m1 = po.build_prompt_messages(season, _sample_state("team_setup", act=1))
        m2 = po.build_prompt_messages(season, _sample_state("card_select", act=2))
        self.assertEqual(m1[0]["content"], m2[0]["content"])
        self.assertEqual(
            m1[1]["content"].split("\n")[0],
            m2[1]["content"].split("\n")[0],
        )

    def test_signature_invariance_and_opening_order_sensitivity(self) -> None:
        s1 = _sample_state()
        s2 = _sample_state()
        s2["standby_pool"] = list(reversed(s1["standby_pool"]))
        self.assertEqual(po.compute_state_signature(s1), po.compute_state_signature(s2))

        s3 = _sample_state()
        s3["opening_cast"] = list(reversed(s1["opening_cast"]))
        self.assertNotEqual(po.compute_state_signature(s1), po.compute_state_signature(s3))

    def test_lru_eviction_and_ttl_expiry(self) -> None:
        now = [100.0]
        cache = po.DecisionLRUTTLCache(max_size=2, ttl_seconds=10.0, clock=lambda: now[0])
        cache.set("a", 1)
        cache.set("b", 2)
        self.assertEqual(cache.get("a"), 1)
        cache.set("c", 3)
        self.assertIsNone(cache.get("b"))
        now[0] = 111.0
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.stats()["evictions"], 1)
        self.assertEqual(cache.stats()["expirations"], 1)

    def test_single_flight_deduplication(self) -> None:
        season = _load_season()
        state = _sample_state()
        client = po.OptimizedDecisionClient()
        call_count = [0]
        lock = threading.Lock()

        def fake_transport(payload: dict, timeout_sec: float):
            with lock:
                call_count[0] += 1
            time.sleep(0.05)
            return _valid_team_setup_json(), {"ttft_ms": 180.0, "prompt_cache_hit_tokens": 256}

        results = []
        threads = [
            threading.Thread(
                target=lambda: results.append(client.decide(season, state, fake_transport))
            )
            for _ in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(call_count[0], 1)
        self.assertEqual(sum(1 for _, tel in results if tel.cache_hit), 4)

    def test_circuit_breaker_surfaces_real_error_without_fallback(self) -> None:
        now = [0.0]
        breaker = po.CircuitBreaker(failure_threshold=2, recovery_timeout_sec=10.0, clock=lambda: now[0])
        client = po.OptimizedDecisionClient(
            breaker=breaker,
            timeout_cfg=po.TimeoutBackoffConfig(single_call_timeout_sec=0.5, max_retries=0),
            sleep_fn=lambda _: None,
        )
        season = _load_season()
        state = _sample_state()

        def failing_transport(payload: dict, timeout_sec: float):
            raise TimeoutError("DeepSeek upstream 2.0s timeout")

        with self.assertRaises(TimeoutError):
            client.decide(season, state, failing_transport)
        with self.assertRaises(TimeoutError):
            client.decide(season, state, failing_transport)
        with self.assertRaises(po.CircuitOpenError):
            client.decide(season, state, failing_transport)

        now[0] = 11.0
        parsed, _ = client.decide(
            season,
            state,
            lambda p, t: (_valid_team_setup_json(), {"ttft_ms": 160.0}),
        )
        self.assertEqual(len(parsed["display"]["opening_deploy"]), 4)
        self.assertEqual(breaker.state, "closed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
