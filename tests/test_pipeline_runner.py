"""Offline unittest tests for theater_pipeline_v2.json and pipeline_runner.py."""

from __future__ import annotations


import unittest
import sys
from pathlib import Path as _TestPath
_REPO_ROOT = _TestPath(__file__).resolve().parents[1]
for _p in (str(_REPO_ROOT), str(_REPO_ROOT / "pojun" / "pipeline")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import copy
import json
from pathlib import Path

from pipeline_runner import (
    PipelineRunner,
    PipelineValidationError,
    load_pipeline,
    parse_pipeline,
)

PIPELINE_PATH = (_REPO_ROOT / "pojun" / "pipeline" / "theater_pipeline_v2.json")


class FakeClock:
    def __init__(self, start: float = 50.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class TestPipelineRunner(unittest.TestCase):
    def test_load_theater_pipeline_v2_valid(self) -> None:
        spec = load_pipeline(PIPELINE_PATH)
        assert spec.entry_node == "team_setup"
        assert set(spec.nodes.keys()) == {
            "team_setup",
            "run_confirm_modal",
            "act_prep",
            "card_select",
            "boss_act",
        }
        # Only boss_act allows boss_hint; ZERO nodes allow global_route in foreground
        for node_id, node in spec.nodes.items():
            assert node.display_scope.allow_global_route is False
            if node_id == "boss_act":
                assert node.requires_boss_or_arcana is True
                assert node.display_scope.allow_boss_hint is True
            else:
                assert node.requires_boss_or_arcana is False
                assert node.display_scope.allow_boss_hint is False


    def test_invalid_pipeline_schema_rejected(self) -> None:
        base = json.loads(PIPELINE_PATH.read_text(encoding="utf-8"))

        # Unknown next target
        bad_next = copy.deepcopy(base)
        bad_next["nodes"]["team_setup"]["next"].append("nonexistent_node")
        with self.assertRaises(PipelineValidationError):
            parse_pipeline(bad_next)

        # Non-boss node leaking boss_hint
        bad_boss = copy.deepcopy(base)
        bad_boss["nodes"]["act_prep"]["display_scope"]["allow_boss_hint"] = True
        with self.assertRaises(PipelineValidationError):
            parse_pipeline(bad_boss)

        # Any node leaking global_route
        bad_global = copy.deepcopy(base)
        bad_global["nodes"]["act_prep"]["display_scope"]["allow_global_route"] = True
        with self.assertRaises(PipelineValidationError):
            parse_pipeline(bad_global)

        # Hardcoded roster key forbidden
        bad_roster = copy.deepcopy(base)
        bad_roster["nodes"]["team_setup"]["opening_cast_names"] = ["示例角色"]
        with self.assertRaises(PipelineValidationError):
            parse_pipeline(bad_roster)


    def test_transitions_with_debounce_and_boss_guard(self) -> None:
        clock = FakeClock()
        spec = load_pipeline(PIPELINE_PATH)
        runner = PipelineRunner(spec, clock=clock.now)
        assert runner.current_node.node_id == "team_setup"

        # Illegal direct jump team_setup -> boss_act blocked
        r_bad_jump = runner.observe("boss_act", is_boss_or_arcana=True)
        assert not r_bad_jump.ok
        assert r_bad_jump.status == "BLOCKED_INVALID_JUMP"

        # Unknown node blocked
        r_unknown = runner.observe("combat_autoplay")
        assert not r_unknown.ok
        assert r_unknown.status == "BLOCKED_INVALID_NODE"

        # Debounced transition: team_setup -> run_confirm_modal (needs 2 frames & 0.3s)
        r1 = runner.observe("run_confirm_modal")
        assert r1.status == "DEBOUNCING"
        assert runner.current_node.node_id == "team_setup"

        clock.advance(0.35)
        r2 = runner.observe("run_confirm_modal")
        assert r2.status == "TRANSITIONED"
        assert runner.current_node.node_id == "run_confirm_modal"

        # Transition run_confirm_modal -> act_prep
        assert runner.observe("act_prep").status == "DEBOUNCING"
        clock.advance(0.45)
        assert runner.observe("act_prep", act_index=1).status == "TRANSITIONED"
        assert runner.current_node.node_id == "act_prep"

        # Non-boss act MUST be blocked from entering boss_act
        r_non_boss = runner.observe("boss_act", is_boss_or_arcana=False, act_index=1)
        assert not r_non_boss.ok
        assert r_non_boss.status == "BLOCKED_NOT_BOSS_OR_ARCANA"
        assert runner.current_node.node_id == "act_prep"

        # Card select transition
        assert runner.observe("card_select", act_index=1).status == "DEBOUNCING"
        clock.advance(0.4)
        assert runner.observe("card_select", act_index=1).status == "TRANSITIONED"

        # Reaching Boss/Arcana act (act 3) allows boss_act
        assert runner.observe("boss_act", is_boss_or_arcana=True, act_index=3).status == "DEBOUNCING"
        clock.advance(0.45)
        r_boss = runner.observe("boss_act", is_boss_or_arcana=True, act_index=3)
        assert r_boss.ok
        assert r_boss.status == "TRANSITIONED"
        assert runner.current_node.node_id == "boss_act"


    def test_foreground_never_leaks_global_route_or_non_boss_hints(self) -> None:
        clock = FakeClock()
        runner = PipelineRunner(load_pipeline(PIPELINE_PATH), clock=clock.now)

        raw = {
            "title": "第 1 幕配队",
            "lines": ["L1", "L2", "L3", "L4", "L5", "L6"],
            "global_route": {"acts": [1, 2, 3, 4]},
            "global_plan": "LONG_PLAN",
            "boss_hint": "SECRET_BOSS_HINT",
        }

        # On team_setup (non-boss): strip global_route, global_plan, boss_hint; cap lines at 5
        filtered_non_boss = runner.filter_foreground_payload(raw)
        assert "global_route" not in filtered_non_boss
        assert "global_plan" not in filtered_non_boss
        assert "boss_hint" not in filtered_non_boss
        assert len(filtered_non_boss["lines"]) == 5

        # Advance to act_prep -> boss_act
        runner.observe("act_prep")
        clock.advance(0.5)
        runner.observe("act_prep", act_index=1)
        assert "boss_hint" not in runner.filter_foreground_payload(raw)

        runner.observe("boss_act", is_boss_or_arcana=True, act_index=3)
        clock.advance(0.5)
        runner.observe("boss_act", is_boss_or_arcana=True, act_index=3)
        filtered_boss = runner.filter_foreground_payload(raw)
        # On boss_act: boss_hint IS allowed, global_route is STILL stripped
        assert filtered_boss["boss_hint"] == "SECRET_BOSS_HINT"
        assert "global_route" not in filtered_boss
        assert "global_plan" not in filtered_boss


    def test_llm_gate_throttling_and_per_act_cap(self) -> None:
        clock = FakeClock()
        runner = PipelineRunner(load_pipeline(PIPELINE_PATH), clock=clock.now)

        # team_setup requires 2 stable frames before LLM allowed
        assert not runner.can_call_llm().allowed
        runner.observe("team_setup")
        runner.observe("team_setup")
        ok1 = runner.can_call_llm()
        assert ok1.allowed
        assert ok1.prompt_layer == "opening_cast_4_hold_2"
        runner.record_llm_call()

        # Immediate second call blocked by min_interval_s (8.0s)
        blocked_cd = runner.can_call_llm()
        assert not blocked_cd.allowed
        assert blocked_cd.cooldown_remaining_s > 0

        # After 8.1s -> second call allowed
        clock.advance(8.1)
        assert runner.can_call_llm().allowed
        runner.record_llm_call()

        # Third call on same act blocked by max_calls_per_act (2)
        clock.advance(15.0)
        blocked_cap = runner.can_call_llm()
        assert not blocked_cap.allowed
        assert blocked_cap.calls_used_in_act == 2

        # Transition to run_confirm_modal -> llm_gate strictly disabled
        runner.observe("run_confirm_modal")
        clock.advance(0.4)
        runner.observe("run_confirm_modal")
        assert not runner.can_call_llm().allowed


    def test_node_timeout_detected(self) -> None:
        clock = FakeClock()
        runner = PipelineRunner(load_pipeline(PIPELINE_PATH), clock=clock.now)
        clock.advance(125.0)  # exceeds team_setup timeout_s=120.0
        res = runner.observe("act_prep")
        assert not res.ok
        assert res.status == "TIMED_OUT"


if __name__ == "__main__":
    unittest.main()
