"""PID 26976 observed hand and timing. All gateway choices below are synthetic."""
from unittest.mock import Mock

import pytest

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater import online_choice
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.combat_director import CombatDirector, CombatReport
from pojun.games.genshin_theater.manual_guide import GuidedRotation

TEAM = ["恰斯卡", "阿蕾奇诺", "伊安珊", "叶洛亚"]
HAND = ["阿蕾奇诺 E", "伊安珊 E", "伊安珊 Q", "叶洛亚 E", "阿蕾奇诺 重击@1.0",
        "阿蕾奇诺 普攻x4", "恰斯卡 E", "恰斯卡 重击@5.5"]
LIT = {"叶洛亚 Q": 984, "恰斯卡 Q": 6187, "阿蕾奇诺 Q": 734}
CONTEXT = {"act": 5, "combat_feedback": {"unplanned_ready_ms": LIT}}


def run_review(monkeypatch):
    coach = CombatCoach(True)
    assert coach.set_online_rotation(TEAM, HAND)
    director = CombatDirector(coach, Mock(), Mock())
    director.meter.objective_snapshot.return_value = {"defeated": 0, "total": 3}
    director._cycle = 2
    director.report.observe(0, 2, {}, {}, ("阿蕾奇诺", "E", 0))
    director.report.observe(9000, 1, {}, {}, ("恰斯卡", "重击", 9000))
    starts = {TEAM.index(key[:-2])+1: 14200-ms for key, ms in LIT.items()}
    for now in sorted({*starts.values(), *range(8100, 14201, 100)}):
        lit = tuple(slot for slot, t in starts.items() if now >= t)
        hud = HudSnapshot("test", "combat", active_slot=1, burst_ready=True, burst_ready_slots=lit)
        director.report.observe_available(now, dict(enumerate(TEAM, 1)), hud, {("恰斯卡","E")}, {})
    assert director.report.omitted == LIT
    reply = Mock(return_value={"moves": {"叶洛亚": "追加Q", "恰斯卡": "追加Q"}})
    monkeypatch.setattr(online_choice, "_ask_json", reply)
    director._review(Mock(), TEAM, CONTEXT, 14200, 105)
    director._worker.join(2)
    director._review(Mock(), TEAM, CONTEXT, 18000, 101)
    assert reply.call_count == 1
    assert reply.call_args.args[2]["options"] == ["叶洛亚", "恰斯卡"]
    assert not director._mail.empty()
    return director


def test_ready_for_next_visit_after_window_has_expired(monkeypatch):
    d = run_review(monkeypatch)
    coach = d.coach
    coach._bound = coach.rotation_token
    coach._cycle = 3
    coach._cursor = next(i for i, step in enumerate(coach._bound[1]) if step[0] == "恰斯卡")
    coach._offer = (1, "切人")
    cue = {"automation": {"step": coach._cursor+1, "cycle": 3, "action": "切人", "slot": 1}}
    assert not d.report.needs_review(29121)
    assert not d._receive(TEAM, 29121, cue, False)
    assert d._pending and coach.same_rotation(TEAM, HAND)
    coach._issued = True
    assert not d._receive(TEAM, 32000, cue, True)
    coach._issued = False
    assert d._receive(TEAM, 34600, cue, True)
    revised = coach.review_hand(TEAM)
    assert revised == HAND[:4] + ["叶洛亚 Q"] + HAND[4:] + ["恰斯卡 Q"]
    assert coach._cycle == 3 and coach._bound[1][coach._cursor][:2] == ("恰斯卡", "E")
    assert d._pending is None


@pytest.mark.parametrize("reason", ["manual", "new_plan", "expired"])
def test_late_patch_requires_same_plan_and_unspent_bursts(monkeypatch, reason):
    d = run_review(monkeypatch)
    d.coach._cycle = 3
    if reason == "manual":
        d.report.record_confirmation(26000, {"actor": "恰斯卡", "action": "Q"})
    if reason == "new_plan":
        d.coach.set_online_rotation(TEAM, HAND)
    d.coach._bound = d.coach.rotation_token
    now = 76000 if reason == "expired" else 29121
    assert not d._receive(TEAM, now, {"automation": {"step": 1, "cycle": 3}}, True)
    assert d._pending is None and d.coach.same_rotation(TEAM, HAND)


def test_held_or_resource_consuming_bursts_are_excluded():
    hand = GuidedRotation(HAND, ())
    hand.q_hold = {"恰斯卡": "保留收尾"}
    assert online_choice.burst_review_options(hand, CONTEXT["combat_feedback"]) == ["叶洛亚"]
    hand = GuidedRotation(["阿蕾奇诺 E", "阿蕾奇诺 重击@1", "阿蕾奇诺 普攻x4"], ())
    assert online_choice.burst_review_options(hand, CONTEXT["combat_feedback"]) == []


@pytest.mark.parametrize("unsafe", ["待命", "EQ", "Q", "重击@2"])
def test_cannot_rewrite_or_skip_an_attack_window(monkeypatch, unsafe):
    reply = Mock(return_value={"moves": {"叶洛亚": "保留", "恰斯卡": unsafe}})
    monkeypatch.setattr(online_choice, "_ask_json", reply)
    with pytest.raises(ValueError):
        online_choice.review_bursts(Mock(), TEAM, CONTEXT, GuidedRotation(HAND, ()))
    assert reply.call_count == 1


def test_repeated_ready_spans_enable_review_but_held_q_does_not_trigger_full_rewrite(monkeypatch):
    report = CombatReport()
    report.observe(0, 2, {}, {}, ("阿蕾奇诺", "E", 0))
    report.observe(4000, 2, {}, {}, ("阿蕾奇诺", "重击", 4000))
    hud = HudSnapshot("test", "combat", active_slot=2, burst_ready_slots=(1,))
    for t in (5100, 5300, 5500, 5700, 7100, 7300, 7500, 7700):
        report.observe_available(t, dict(enumerate(TEAM, 1)), hud, {("阿蕾奇诺", "E")}, {})
    assert report.needs_review(8200)
    hand = GuidedRotation(HAND, ())
    hand.q_hold = {"恰斯卡": "留给下一波"}
    coach = CombatCoach(True)
    coach.set_online_rotation(TEAM, hand)
    d = CombatDirector(coach, Mock(), Mock())
    d.report, d._cycle = report, 2
    call = Mock()
    monkeypatch.setattr(online_choice, "_ask_json", call)
    d._review(Mock(), TEAM, CONTEXT, 8200, 110)
    assert not d._attempted and d._worker is None
    call.assert_not_called()
