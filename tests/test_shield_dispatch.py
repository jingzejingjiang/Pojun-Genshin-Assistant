"""Online hand -> coach -> gate -> actual translation, with a recording backend."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_boss_shield_state import _frame as boss_frame, _read
from test_flight_dispatch import Trial
from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.battle_meter import BattleMeter
from pojun.games.genshin_theater.online_choice import _rotation_keys
from pojun.games.genshin_theater.combat_director import CombatDirector, CombatReport


def trial(*moves, actor="乙"):
    team = ["甲","乙","丙","丁"]
    hand = _rotation_keys(dict(blocks=[[name,"E"] for name in team],
                               shield_block=[actor,*moves]),
                          team, dict(enemy_hazards=dict(shield={"unknown":["敌人"]})))
    return Trial(owner="丙", moves=hand)


def frames(run, start, end, state="present", slot=2, **extra):
    for t in range(start, end, 50):
        cue = run.frame(t, False, slot=slot, shield_state=state, **extra)
    return cue


def test_wait_for_actual_slot_then_plunge_break_return_and_reappear():
    run = trial("下落攻击")
    frames(run,0,400,slot=1)
    assert run.keys == ["2"]
    frames(run,400,2500)
    assert run.keys == ["2","SPACE","LMB","SPACE","LMB"]
    frames(run,2500,3000,"absent")
    assert run.keys[-1] == "1"
    frames(run,3000,3200,"absent",slot=1)
    assert run.keys[-1] == "E"
    frames(run,3200,4750,"present",slot=1,cd=True)
    assert run.keys[-1] == "2"
    frames(run,4750,5800)
    assert run.keys[-2:] == ["SPACE","LMB"]
    assert run.keys.count("E") == 1


def test_obscured_shield_does_not_trigger_plunge_or_announce_break():
    run = trial("下落攻击")
    frames(run,0,400)
    assert run.keys == ["SPACE"]
    cue = frames(run,400,950,None)
    assert "核对盾条" in cue["summary"]
    assert run.keys == ["SPACE"]
    frames(run,950,1350)
    assert "LMB" not in run.keys
    frames(run,1350,2400)
    assert run.keys[:3] == ["SPACE","SPACE","LMB"]
    assert run.down[2][0] - run.down[1][0] >= 420


@pytest.mark.parametrize("flag", ["hp_drop", "dodging", "manual_override", "settling"])
def test_interruption_cancels_stale_jump(flag):
    run = trial("下落攻击")
    frames(run,0,350)
    frames(run,350,1150,**{flag:True})
    frames(run,1150,1400)
    assert "LMB" not in run.keys


def test_stop_between_jump_and_attack():
    run = trial("下落攻击")
    frames(run,0,400)
    run.auto.tick(toggle=True)
    frames(run,400,1000)
    assert run.keys == ["SPACE"]
    assert not run.auto.enabled


def test_switch_confirm_retry_is_bounded_and_cannot_jump_on_original_slot():
    run = trial("下落攻击")
    cue = frames(run,0,6000,slot=1)
    assert run.keys == ["2","2"]
    assert "请手动切到2号" in cue["summary"]
    frames(run,6000,7000,slot=2)
    assert run.keys == ["2","2","SPACE","LMB"]


@pytest.mark.parametrize("flag", ["buttons_dim", "settling"])
def test_short_loss_of_controls_invalidates_pending_plunge(flag):
    run = trial("下落攻击")
    frames(run,0,350)
    frames(run,350,450,**{flag:True})
    frames(run,450,850)
    assert run.keys == ["SPACE"]


@pytest.mark.parametrize("move", ["普攻@3","重击@3"])
def test_end_mouse_segment_when_shield_disappears(move):
    run = trial(move)
    frames(run,0,600)
    assert run.keys[0] == "LMB"
    frames(run,600,1050,"absent")
    assert not run.auto.repeat and run.auto.hold != "LMB"
    assert run.keys[-1] == "1"


def test_no_shield_evidence_never_authorizes_branch():
    run = trial("下落攻击")
    frames(run,0,850,None,slot=1)
    assert run.keys[0] == "E"
    assert "SPACE" not in run.keys


def test_bound_shield_block_survives_review_and_is_part_of_identity():
    run = trial("下落攻击")
    team = list(run.party.values())
    hand = run.coach.review_hand(team)
    assert hand.shield_block == ("乙","下落攻击")
    assert run.coach.same_rotation(team,hand)
    hand.shield_block = ("甲","重击@1")
    assert not run.coach.same_rotation(team,hand)
    hand.shield_block = ("甲","任意键")
    assert run.coach.set_online_rotation(team,hand)
    assert not run.coach.review_hand(team).shield_block


def test_stalled_shield_review_does_not_require_casting_skills():
    report = CombatReport()
    for ms in range(0,8100,100):
        report.observe(ms,2,{},dict(age_ms=0,boss_percent=90,shield_percent=70),
                       ("乙","下落攻击",ms) if ms%1200==0 else None)
    assert report.needs_review(8000)
    report.observe(8100,2,{},dict(age_ms=0,boss_percent=90,shield_percent=48),None)
    assert not report.needs_review(8100)


def test_director_uses_debounced_meter_before_first_action_and_on_break():
    run = trial("下落攻击")
    meter = BattleMeter(None, "light")
    director = CombatDirector(run.coach, meter, Mock())
    director.bind(tuple(run.party.values()), {}, "m")
    director.observer.observe = Mock(return_value=dict(e_cd=False, q_cd=False))
    gold, clear = boss_frame(), boss_frame(shield=False)
    for ms in range(0, 2500, 50):
        run.now = ms
        run.auto.tick()
        frame = gold if ms < 1600 else clear
        if ms % 100 == 0:
            _read(meter, frame, ms)
        hud = HudSnapshot("test", "combat", active_slot=2, skill_ready=True, burst_ready=True,
                          extra={"checks": {}})
        director.step(frame, hud, run.party, ms, True, run.auto, {}, SimpleNamespace(model="m"), "")
        if ms == 0:
            run.auto.tick(toggle=True)
    assert run.keys[:2] == ["SPACE", "LMB"]
    assert run.keys[-1] == "1"
    assert all(ms >= 1800 for ms, key in run.down if key == "1")


def test_review_cannot_silently_remove_active_branch():
    run = trial("下落攻击")
    director = CombatDirector(run.coach, BattleMeter(None, "light"), Mock())
    names = tuple(run.party.values())
    director._pending = (run.coach.preview(names), ["乙 E", "甲 E", "丙 E", "丁 E"], 0)
    assert not director._receive(names, 100, {"phase":"shield"}, True)
    assert director._pending is None
    assert run.coach.review_hand(names).shield_block == ("乙", "下落攻击")


@pytest.mark.parametrize("result", ["stable", "progress", "respawn", "invalid"])
def test_shield_review_is_scoped_to_one_bar_and_cannot_rewrite_skills(monkeypatch, result):
    from pojun.games.genshin_theater import online_choice as oc
    run = trial("普攻@3")
    names = tuple(run.party.values())
    director = CombatDirector(run.coach, BattleMeter(None, "light"), Mock())
    report = director.report
    def sample(ms, value):
        report.observe(ms,2,{},dict(age_ms=0,boss_percent=90,shield_percent=value),
                       ("乙","普攻",ms) if ms%1000==0 else None)
    for ms in range(0,8100,100):
        sample(ms,70)
    original = run.coach.review_hand(names)
    block = ["甲","下落攻击"] if result != "invalid" else ["甲","Q"]
    remote = Mock(return_value=dict(shield_block=block, blocks=[["乙","Q"]]))
    monkeypatch.setattr(oc, "_ask_json", remote)
    director._review(None, names, {"act":1}, 8000, 26)
    director._worker.join(3)
    assert remote.call_count == 1
    assert remote.call_args.args[2]["recent"]["shield_last_percent"] == 70
    if result == "respawn":
        sample(8100,None)
        for ms in range(8200,12500,100):
            sample(ms,70)
        assert report.shield_stalled(12400)
    if result == "progress":
        sample(8100,60)
    now = 12400 if result=="respawn" else 8100
    cue = run.frame(now, False, slot=2, shield_state="present")
    changed = director._receive(names,now,cue,True)
    assert changed == (result=="stable")
    revised = run.coach.review_hand(names)
    assert revised == original
    assert revised.shield_block == (tuple(block) if changed else original.shield_block)
