"""Fake inputs and clocks only. Mouse-down counts do not measure damage."""
from unittest.mock import Mock, call

import pytest

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.auto_battle import AutoBattle
from pojun.games.genshin_theater.combat_coach import (
    CombatCoach, _parse_online, normalize_repeated_attacks,
)

TEAM = list("甲乙丙丁")
PARTY = dict(enumerate(TEAM, 1))


def test_online_repeats_preserve_short_inputs_and_bounded_hold_time():
    raw = ["甲 E", "甲 普攻@0.5", "甲 普攻@0.5", "乙 EQ", "丙 Q",
           "丁 EQ", "丁 重击@2", "丁 重击@2", "丁 普攻@1"]
    result = normalize_repeated_attacks(raw)
    assert result == ["甲 E", "甲 普攻x2", "乙 EQ", "丙 Q", "丁 EQ", "丁 重击@4", "丁 普攻@1"]
    assert normalize_repeated_attacks(result) == result and len(raw) == 9
    raw[1:3] = ["甲 普攻@0.3~0.6"] * 2
    assert normalize_repeated_attacks(raw) == result
    assert normalize_repeated_attacks(["甲 普攻@1"] * 3) == ["甲 普攻@3"]
    assert normalize_repeated_attacks(["甲 重击@2.5"] * 4) == ["甲 重击@10.0"]
    assert normalize_repeated_attacks(["甲 普攻@0.5", "乙 普攻@0.5"]) == [
        "甲 普攻@0.5", "乙 普攻@0.5"]


@pytest.mark.parametrize("bad", ["普攻@0.19", "普攻@6", "重击@5.1", "重击@0.2~0.4",
                                 "普攻@0.6~0.4", "普攻@0.1~0.3", "普攻@0.3~2", "普攻@nan"])
def test_duplicate_invalid_attacks_cannot_be_repaired_by_merging(bad):
    assert not normalize_repeated_attacks(["甲 " + bad] * 2)


@pytest.mark.parametrize("bad", ["普攻x0", "普攻x11", "普攻x02", "普攻x１", "普攻X2",
                                 "普攻x1.5", "普攻x2@1", "普攻@0.5x2", "重击x2", "Ex2"])
def test_reject_unknown_count_protocol(bad):
    assert not _parse_online(TEAM, ["甲 " + bad, "乙 E"])


def test_same_team_counted_clicks_are_neither_timed_nor_confirmed_hits():
    coach = CombatCoach(online_only=True)
    assert not coach.set_online_rotation(TEAM, ["甲 普攻x6"] * 2)
    assert coach.set_online_rotation(TEAM, ["甲 普攻x2", "乙 E"])
    assert coach.preview(TEAM) == "1 普攻×2 → 2 E"
    assert not coach.same_rotation(TEAM, ["甲 普攻@0.2", "甲 普攻@0.2", "乙 E"])
    def frame(ms):
        return coach.update(HudSnapshot("test", "combat", active_slot=1), PARTY, ms)
    cue = frame(0)
    assert [x["note"] for x in coach.upcoming(PARTY, 0, 1, cue)][:2] == ["点按 1/2", "点按 2/2"]
    for i in range(2):
        cue = frame(10000 * (i+1))
        assert cue["automation"]["count"] == 1 and not cue.get("confirmed")
        assert cue["automation"]["step"] == i+1
        assert coach.acknowledge_action(1, "普攻", 10000 * (i+1))
        assert not coach.acknowledge_action(1, "普攻", 10000 * (i+1))
    assert frame(20100)["automation"]["action"] == "切人"


def test_counted_clicks_obey_setup_and_do_not_inherit_end_of_fight_extension():
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(TEAM, ["甲 E", "甲 普攻x2", "乙 Q"])
    for now in (0, 100, 200):
        snap = HudSnapshot("test", "combat", active_slot=1, skill_ready=False, extra={"checks": {"e_cd": True}})
        cue = coach.update(snap, PARTY, now, remaining_s=3)
    assert cue["automation"]["action"] == "切人"
    assert coach.set_online_rotation(TEAM, ["甲 E", "乙 普攻x1"])
    for now in (300, 400, 500):
        cue = coach.update(snap, PARTY, now, remaining_s=3)
    hud = HudSnapshot("test", "combat", active_slot=2)
    cue = coach.update(hud, PARTY, 600, remaining_s=2)
    assert cue["automation"]["count"] == 1
    assert coach.acknowledge_action(2, "普攻", 600)
    cue = coach.update(hud, PARTY, 700, remaining_s=2)
    assert not cue.get("in_progress") and not cue.get("confirmed")


def test_auto_tap_does_not_repeat_on_stalled_hud_or_missing_slot():
    backend = Mock()
    backend.ready.return_value = True
    now = 0
    auto = AutoBattle(backend, Mock(), Mock(), lambda: now / 1000)
    command = dict(action="普攻", duration=0, count=1, cycle=1, step=1, slot=1)
    auto.frame(PARTY, 1, None, 0, True)
    auto.tick(toggle=True)
    for now in range(0, 1800, 50):
        auto.frame(PARTY, 1, command, now, True)
        auto.tick()
    auto.lost(animation=True)
    for now in range(1800, 2200, 50):
        auto.tick()
    backend.down.assert_called_once_with("LMB")
    assert not auto.repeat and not auto.hold


@pytest.mark.parametrize("cancel", [False, True])
def test_closed_loop_taps_stop_exactly_and_respect_f8(cancel):
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(TEAM, ["甲 普攻x2", "乙 E"])
    backend = Mock()
    backend.ready.return_value = True
    backend.manual_action.return_value = ""
    now = 0
    auto = AutoBattle(backend, coach, Mock(), lambda: now/1000)
    for now in range(0, 650, 10):
        if now % 50 == 0:
            cue = coach.update(HudSnapshot("test", "combat", active_slot=1), PARTY, now)
            assert not cue.get("confirmed")
            auto.frame(PARTY, 1, cue["automation"], now, True, cue.get("in_progress"))
        auto.tick(toggle=now == 0 or (cancel and now == 200))
    clicks = [c for c in backend.down.call_args_list if c == call("LMB")]
    assert len(clicks) == (1 if cancel else 2)
    assert not auto.repeat


@pytest.mark.parametrize(("count", "span"), [(True, 0), (1.0, 0), (2, 0), (1, 1), (0, 0)])
def test_reject_unexpanded_or_ambiguous_press_counts(count, span):
    backend = Mock()
    backend.ready.return_value = True
    auto = AutoBattle(backend, Mock(), Mock(), lambda: 0)
    auto.frame(PARTY, 1, None, 0, True)
    auto.tick(toggle=True)
    auto.frame(PARTY, 1, dict(action="普攻", duration=span, count=count,
                              cycle=1, step=1, slot=1), 0, True)
    assert not auto.enabled
    backend.down.assert_not_called()
