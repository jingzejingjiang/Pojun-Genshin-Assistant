"""Synthetic cross-visit checks. No file-backed account, game window or real input."""
from unittest.mock import patch

import pytest

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.combat_coach import CombatCoach


PARTY = dict(enumerate(["阿蕾奇诺", "行秋", "伊安珊", "哥伦比娅"], 1))
PLAN = ["阿蕾奇诺 E", "行秋 E", "阿蕾奇诺 重击@0.5", "阿蕾奇诺 普攻x2"]


def setup(keys=PLAN):
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(list(PARTY.values()), keys)
    return coach


@pytest.mark.parametrize("ready", [True, False])
def test_return_for_orphan_taps_only_if_next_skill_not_known_ready(ready):
    coach = setup(PLAN + ["伊安珊 E"])
    tick(coach, 0)
    coach._record_preparation("阿蕾奇诺", "E")
    coach._record_preparation("阿蕾奇诺", "重击")
    coach._seek(2)
    coach._cooldown_until["伊安珊", "E"] = 500 if ready else 9000
    cue = tick(coach, 1200, slot=2)
    assert cue["automation"]["slot"] == (3 if ready else 1)


@pytest.mark.parametrize("bright", [True, False])
def test_avoid_probe_of_unlit_off_field_q_while_e_still_cooling(bright):
    coach = setup(["伊安珊 E", "伊安珊 Q", "行秋 E"])
    tick(coach, 0)
    coach._cooldown_until["伊安珊", "E"] = 9000
    snapshot = HudSnapshot("test","combat", active_slot=1, skill_ready=True, burst_ready=False,
                           burst_ready_slots=(2,3) if bright else (2,), extra={})
    cue = coach.update(snapshot, PARTY, 1200, remaining_s=65)
    assert cue["automation"]["slot"] == (3 if bright else 2)


def tick(coach, now, slot=1, *, e=False, q=False, **checks):
    snapshot = HudSnapshot("test", "combat", active_slot=slot, skill_ready=e, burst_ready=q,
                           extra={"checks": dict(e_cd=False, q_cd=False) | checks})
    return coach.update(snapshot, PARTY, now, remaining_s=75)


def cast(coach, now, slot):
    assert tick(coach, now, slot, e=True)["automation"]["action"] == "E"
    assert coach.acknowledge_action(slot, "E", now)
    tick(coach, now+100, slot, e_cd=True)
    assert tick(coach, now+200, slot, e_cd=True)["confirmed"]["slot"] == slot


def returned():
    coach = setup()
    cast(coach, 0, 1)
    assert tick(coach, 400, e_cd=True)["automation"]["slot"] == 2
    cast(coach, 600, 2)
    assert tick(coach, 1000, 2, e_cd=True)["automation"]["slot"] == 1
    assert tick(coach, 1200, e_cd=True)["automation"]["action"] == "重击"
    assert coach.acknowledge_action(1, "重击", 1200)
    return coach


def test_preparation_only_spent_once_across_support_and_cooldown_cycles():
    coach = returned()
    coach.charge_released(1200, 500)
    for now in (1700, 2100, 2400, 2700):
        cue = tick(coach, now, e_cd=True)
        assert cue["automation"]["action"] == "普攻"
        assert not cue.get("confirmed")
        assert coach.acknowledge_action(1, "普攻", now)
    # A new confirmed E can prepare the next hold, even before nominal CD.
    cast(coach, 3100, 1)
    # The previous hold granted the prerequisite. Borrow only one of the
    # two authorized taps and preserve the other for after this pickup.
    first = tick(coach, 3500, e_cd=True)["automation"]
    assert first["action"] == "普攻"
    assert coach.acknowledge_action(1, "普攻", 3500)
    second = tick(coach, 3750, e_cd=True)["automation"]
    assert second["action"] == "重击"
    assert coach.acknowledge_action(1, "重击", 3750)
    coach.charge_released(3750, 500)
    last = tick(coach, 4250, e_cd=True)["automation"]
    assert last["action"] == "普攻" and last["step"] == first["step"]+1
    assert first["cycle"] == second["cycle"] == last["cycle"]


def test_no_opening_cast_means_no_switch_back_for_unprepared_hold():
    coach = setup()
    for now in (0, 100, 200):
        cue = tick(coach, now, e_cd=True)
    assert cue["automation"]["slot"] == 2
    cast(coach, 500, 2)
    for now in (900, 1100, 1300):
        assert not tick(coach, now, 2, e_cd=True)["automation"]


def test_initial_failed_charge_cannot_claim_success_and_a_new_cast_recovers():
    coach = returned()
    coach.charge_released(1200, 312, hud_gap=True)
    assert not tick(coach, 1630, e_cd=True)["automation"]
    # A stable new E is eligible despite the old forecast. A single flash
    # during its cooldown confirmation must not release dependent attacks.
    assert tick(coach, 2000, e=True)["automation"]["action"] == "E"
    assert coach.acknowledge_action(1, "E", 2000)
    assert not tick(coach, 2100, e_cd=True)["automation"]
    assert not tick(coach, 2200, e=True)["automation"]
    assert not tick(coach, 2300, e_cd=True)["automation"]
    cue = tick(coach, 2400, e_cd=True)
    assert cue["confirmed"]["action"] == "E" and cue["automation"]["action"] == "重击"


@pytest.mark.parametrize("hud_gap", [False, True])
def test_shortened_hold_does_not_grant_followup_or_repeat(hud_gap):
    coach = returned()
    coach.charge_released(1200, 312, hud_gap=hud_gap)
    if hud_gap:
        coach.pause_input()
    else:
        assert not tick(coach, 1530, dodging=True)["automation"]
    cue = tick(coach, 1640, e_cd=True)
    assert "重击中断" in cue["adjustment"]
    assert not cue["automation"] and not cue.get("confirmed")
    assert not tick(coach, 2000, e_cd=True)["automation"]


def test_manual_burst_requires_visual_edge_before_cancelling_followups():
    coach = returned()
    coach.charge_released(1200, 500)
    assert tick(coach, 1700, e_cd=True, q=True)["automation"]["action"] == "普攻"
    coach.note_manual_burst(1710)
    assert tick(coach, 1800, e_cd=True, q=True)["automation"]["action"] == "普攻"
    tick(coach, 1900, e_cd=True, q_cd=True)
    cue = tick(coach, 2010, e_cd=True, q_cd=True)
    assert cue["confirmed"]["action"] == "Q" and not cue["automation"]
    assert not tick(coach, 2400, e_cd=True, q_cd=True)["automation"]


def test_unrelated_and_standalone_attacks_still_work():
    coach = setup(["阿蕾奇诺 普攻x1", "行秋 E"])
    assert tick(coach, 0)["automation"]["action"] == "普攻"
    # Removal of a data-driven rule must not leave an actor-name exception.
    with patch("pojun.games.genshin_theater.combat_coach._ordered_moves", return_value={}):
        coach = returned()
        coach.charge_released(1200, 312, hud_gap=True)
        assert tick(coach, 1680, e_cd=True)["automation"]["action"] == "普攻"
