"""Only adjacent, unambiguous enemy observations may reach a burst condition."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater import battle_meter as bm
from pojun.games.genshin_theater.combat_director import CombatDirector
from pojun.games.genshin_theater.manual_guide import GuidedRotation

TEAM = list("甲乙丙丁")
PARTY = dict(enumerate(TEAM, 1))


def bar(hp, x=350, **fields):
    return dict(x=x, y=220, width=190, height=10, percent=hp, **fields)


@pytest.fixture
def sample(monkeypatch):
    meter = bm.BattleMeter(None, "light")
    monkeypatch.setattr(bm, "_progress", lambda _: {})
    monkeypatch.setattr(bm, "_health", lambda frame: frame)

    def submit(stamp, bars):
        meter.observe(bars, stamp)
        for thread in (meter._worker, meter._fast):
            if thread:
                thread.join(2)
                assert not thread.is_alive()
        return bm.single_target_hp(meter.feedback(stamp))
    return meter, submit


def test_only_uninterrupted_visible_target_is_actionable(sample):
    meter, submit = sample
    assert submit(0, [bar(79)]) is None
    assert submit(100, [bar(60)]) == 60
    assert submit(200, [bar(60)]) == 60
    assert bm.single_target_hp(meter.feedback(500)) == 60
    assert bm.single_target_hp(meter.feedback(501)) is None
    assert submit(600, []) is None
    assert "敌血 60%" in meter.observe(None, 600)
    assert submit(700, [bar(29)]) is None
    assert submit(800, [bar(19, x=950)]) is None
    assert submit(900, [bar(17, x=950)]) == 17
    meter.reset()
    assert bm.single_target_hp(meter.feedback(910)) is None


def test_boss_plus_overhead_bar_never_uses_the_lowest_as_a_target(sample):
    _, submit = sample
    boss = bar(100, boss=True)
    assert submit(0, [boss]) is None
    assert submit(100, [boss]) == 100
    assert submit(200, [boss, bar(10, x=950)]) is None
    assert submit(300, [boss, bar(4, x=950)]) is None
    assert submit(400, [boss]) is None
    assert submit(500, [boss]) == 100
    assert submit(600, [boss, bar(101, x=950)]) is None


@pytest.mark.parametrize("invalid", [
    {"age_ms": -1}, {"age_ms": 310}, {"age_ms": None},
    {"visible_count": 2}, {"visible_count": True}, {"compared_count": 0},
    {"drop_pp": None}, {"drop_pp": 80}, {"lowest_hp": 0},
    {"lowest_hp": True}, {"lowest_hp": 29.5}, {"lowest_hp": 101}, {"boss_percent": 10},
])
def test_unreliable_or_conflicting_samples_do_not_satisfy_threshold(invalid):
    sample = dict(age_ms=15, visible_count=1, compared_count=1, lowest_hp=35, drop_pp=5)
    assert bm.single_target_hp(dict(sample, **invalid)) is None


def test_director_publishes_the_same_fresh_reading_before_coach_evaluation(sample):
    meter, submit = sample
    submit(0, [bar(52)])
    submit(100, [bar(36)])
    meter.feedback = Mock(wraps=meter.feedback)
    snapshot = HudSnapshot("test", "combat", active_slot=1)
    coach = Mock()
    coach.has_rotation.return_value = True
    coach.planned_skills.return_value = {("甲", "Q")}
    coach.cooldowns.return_value = {}
    seen = []
    def record(hud, *args, **kwargs):
        seen.append(dict(hud.extra["checks"]))
        return {}
    coach.update.side_effect = record
    d = CombatDirector(coach, meter, Mock())
    d.bind(tuple(TEAM), {}, "example")
    d.observer.observe = Mock(return_value={"stable_hp": 92})
    frame = Image.new("RGB", (640, 360))
    def step(t, verified=True, live=True):
        d.step(frame, snapshot, PARTY, t, verified, None, {}, SimpleNamespace(model="example"), "", live)
    step(120)
    meter.feedback.assert_called_once_with(120)
    assert seen[-1] == {"stable_hp": 92, "target_hp": 36}
    assert d.report.latest["lowest_hp"] == 36
    step(130, live=False)
    assert "target_hp" not in seen[-1]
    step(150, verified=False)
    assert "target_hp" not in seen[-1]
    step(410)
    assert "target_hp" not in seen[-1]


@pytest.mark.parametrize("changed", [False, True])
def test_online_append_cannot_drop_or_loosen_an_existing_enemy_condition(changed):
    coach = Mock()
    d = CombatDirector(coach, Mock(), Mock())
    hand = GuidedRotation(["甲 E", "甲 Q", "乙 E", "丙 E", "丁 E"], ())
    hand.q_policy = {"甲": {"mode": "finish", "enemy": 30}}
    hand.q_hold = {"丙": "留给下一波"}
    revised = GuidedRotation([*hand, "丁 Q"], ())
    if changed:
        revised.q_policy = {"甲": {"mode": "finish", "enemy": 90}}
    d._review_origin = (coach.rotation_token, hand, ["丁"], {}, 5000)
    coach.preview.return_value = "prior"
    coach.same_rotation.return_value = False
    coach.at_cycle_start.return_value = False
    coach.apply_review_at_visit.return_value = True
    d._mail.put(("prior", revised, 0))
    assert d._receive(TEAM, 1000, {"automation": {"action":"切人"}}, True) is not changed
    if changed:
        coach.apply_review_at_visit.assert_not_called()
        return
    applied = coach.apply_review_at_visit.call_args.args[1]
    assert applied.q_policy == hand.q_policy and applied.q_hold == hand.q_hold
    assert applied.q_policy["甲"] is not hand.q_policy["甲"]


@pytest.mark.parametrize("terminal", [False, True])
def test_full_replan_with_only_an_extra_q_preserves_both_authorizations(terminal):
    coach = Mock()
    d = CombatDirector(coach, Mock(), Mock())
    hand = GuidedRotation(["甲 E", "甲 Q", "乙 E", "丙 E", "丁 E", "丁 普攻x2"], ())
    hand.q_policy = {"甲": {"mode": "finish", "enemy": 30}}
    revised = GuidedRotation([*hand, "丁 Q"], (), [30, 4] if terminal else None)
    revised.q_policy = {} if terminal else {"丁": {"mode": "heal", "hp": 40}}
    d._review_origin = (coach.rotation_token, hand, [], {}, 5000)
    coach.preview.return_value = "prior"
    coach.same_rotation.return_value = False
    coach.at_cycle_start.return_value = True
    d._mail.put(("prior", revised, 0))
    assert d._receive(TEAM, 1000, {"automation": {"action": "切人"}}, True)
    applied = coach.set_online_rotation.call_args.args[1]
    assert applied.q_policy == {**hand.q_policy, **revised.q_policy}
    assert applied.burst_if == revised.burst_if
    coach.apply_review_at_visit.assert_not_called()
