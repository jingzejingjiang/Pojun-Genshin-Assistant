"""Replay combat diagnostics without game input or a real gateway."""
import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater import combat_director, online_choice
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.combat_director import CombatDirector, CombatReport
from pojun.games.genshin_theater.micro_advice import _compact
from pojun.games.genshin_theater.request_time import active_trace, timed_request

TEAM = tuple("甲乙丙丁")
PARTY = dict(enumerate(TEAM, 1))
HAND = [name + " E" for name in TEAM]
CONTEXT = {"act": 2, "enemies": ["目标"]}


def build():
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(list(TEAM), HAND)
    director = CombatDirector(coach, Mock(), Mock())
    director.report.observe(0, 1, {}, {}, ("甲", "E", 0))
    return director


@pytest.mark.parametrize("finish, message, code", [
    ("length", {"content": "AIM"}, "micro_truncated"),
    ("stop", {"content": None, "reasoning_content": "private"}, "micro_reasoning_only"),
    ("stop", {"content": " "}, "micro_empty_content"),
    ("stop", {"content": "private"}, "micro_invalid_advice"),
    ("tool_calls", {}, "micro_not_completed"),
])
def test_no_visible_enum_keeps_rotation_and_logs_a_trace_without_data(finish, message, code):
    director = build()
    request_trace = {}

    def call(body, timeout):
        request_trace.update(active_trace())
        assert timeout == 2 and body["reasoning_effort"] == "none"
        return {"choices": [{"finish_reason": finish, "message": message}]}

    analyst = SimpleNamespace(model="deepseek-test", provider="custom", api_key="private",
                              base_url="https://gateway.example.com", _request=Mock(side_effect=call))
    director._quick_check(analyst, TEAM, CONTEXT, 4200, 65)
    director._quick_worker.join(2)
    director._quick_check(analyst, TEAM, CONTEXT, 4300, 64)
    analyst._request.assert_called_once()
    event = director.log.emit.call_args
    assert event.args == ("combat_micro_error",)
    assert event.kwargs["error_code"] == code
    assert event.kwargs["trace"] == request_trace["trace"]
    assert "private" not in str(event) and director._quick.empty()
    assert director.coach.same_rotation(TEAM, HAND)


@pytest.mark.parametrize("left, expected", [(None, 20), (112, 20), (7, 7)])
def test_full_review_does_not_block_or_replace_hand_after_timeout(monkeypatch, left, expected):
    director = build()
    director._review_requested = True
    started, resume = Event(), Event()

    def call(analyst, team, data):
        started.set()
        assert resume.wait(2)
        return timed_request(analyst, {}, 55)

    analyst = SimpleNamespace(_request=Mock(side_effect=TimeoutError("private")))
    monkeypatch.setattr(online_choice, "ask_rotation", call)
    director._review(analyst, TEAM, CONTEXT, 9000, left)
    try:
        assert started.wait(1) and director._worker.is_alive()
        assert director.coach.same_rotation(TEAM, HAND)
    finally:
        resume.set()
        director._worker.join(2)
    analyst._request.assert_called_once_with({}, timeout=expected)
    event = director.log.emit.call_args
    assert event.args == ("combat_review_error",)
    assert event.kwargs["error_code"] == "timeout" and "private" not in str(event)
    assert director._mail.empty() and director.coach.same_rotation(TEAM, HAND)


def test_late_valid_answer_is_discarded_even_if_gateway_ignored_timeout(monkeypatch):
    director = build()
    director._review_requested = True
    now = [0]
    monkeypatch.setattr(combat_director, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def delayed(*_):
        now[0] = 55.015
        return list(reversed(HAND))

    monkeypatch.setattr(online_choice, "ask_rotation", delayed)
    director._review(Mock(), TEAM, CONTEXT, 9000, None)
    director._worker.join(2)
    assert director.log.emit.call_args.kwargs["error_code"] == "timeout"
    assert director._mail.empty()


def test_omitted_skill_survives_brief_gap_but_never_becomes_permanent():
    report = CombatReport()
    hud = HudSnapshot("test", "combat", active_slot=1, burst_ready_slots=(3,))
    for t in range(0, 8200, 200):
        report.observe(t, 1, {}, {}, ("甲", "普攻", t))
        hud.extra["checks"] = {"buttons_dim": t > 2400}
        report.observe_available(t, PARTY, hud, {("甲", "E")}, {})
    assert report.needs_review(8000)
    assert report.summary(8000)["unplanned_ready_ms"] == {"丙 Q": 2400}
    hud.extra["checks"] = {}
    for t in (10000, 10200, 10400, 10600):
        report.observe(t, 1, {}, {}, ("甲", "普攻", t))
        report.observe_available(t, PARTY, hud, {("甲", "E")}, {})
    assert report.summary(10600)["unplanned_ready_ms"] == {"丙 Q": 600}
    assert not report.needs_review(10600)
    report.observe_available(10700, PARTY, hud, {("丙", "Q")}, {})
    assert "unplanned_ready_ms" not in report.summary(10700)


def test_attack_only_plan_can_report_unplanned_skill_but_confirmation_resets_evidence():
    report = CombatReport()
    report.started = 0
    hud = HudSnapshot("test", "combat", active_slot=1, skill_ready=True)
    for t in (0, 200, 400, 600):
        report.observe_available(t, PARTY, hud, set(), {})
    assert report.summary(600)["unplanned_ready_ms"] == {"甲 E": 600}
    report.record_confirmation(700, {"actor": "甲", "action": "长按E"})
    report.observe_available(800, PARTY, hud, set(), {})
    assert "unplanned_ready_ms" not in report.summary(800)


def test_rapid_advice_receives_aggregate_evidence_only():
    payload = {"observed_s": 4, "unplanned_ready_ms": {"private": 2312, "other": 590}}
    assert json.loads(_compact(payload)) == {"observed_s": 4, "unplanned_count": 1,
                                             "unplanned_max_ms": 2312}


def test_short_remaining_budget_for_micro_never_retries_on_timeout():
    director = build()
    analyst = SimpleNamespace(model="test", provider="custom", api_key="private",
                              base_url="https://gateway.example.com",
                              _request=Mock(side_effect=TimeoutError("private")))
    director._quick_check(analyst, TEAM, CONTEXT, 4500, 1)
    director._quick_worker.join(2)
    director._quick_check(analyst, TEAM, CONTEXT, 4800, 1)
    analyst._request.assert_called_once()
    assert analyst._request.call_args.kwargs["timeout"] == 1
    event = director.log.emit.call_args
    assert event.kwargs["error_code"] == "timeout"
    assert "private" not in str(event) and director._quick.empty()
