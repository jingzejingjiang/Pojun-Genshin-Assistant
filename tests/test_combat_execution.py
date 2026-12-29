"""Isolated combat state transitions. No desktop, client, saved strategy or network."""
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.combat_director import CombatDirector


PARTY = dict(enumerate("甲乙丙丁", 1))


def setup(*keys):
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(list(PARTY.values()), list(keys))
    return coach


def frame(coach, now, *, slot=1, e=False, q=False, remaining=50, icon=None, **checks):
    hud = HudSnapshot("test", "combat", active_slot=slot, skill_ready=e, burst_ready=q,
                      extra={"checks": dict(e_cd=False, q_cd=False, settling=False) | checks})
    return coach.update(hud, PARTY, now, remaining_s=remaining, skill_icon=icon)


def test_burst_dependency_survives_intervening_skill_and_multiple_attacks(monkeypatch):
    monkeypatch.setattr("pojun.games.genshin_theater.strategy_guides.burst_stances", lambda _: {"甲"})
    c = setup("甲 Q", "甲 E", "甲 重击@1", "甲 普攻@2", "乙 E")
    for ms in (0, 90, 180):
        cue = frame(c, ms, e=True)
    assert cue["automation"]["action"] == "E"
    assert c.acknowledge_action(1, "E", 180)
    frame(c, 330, e_cd=True)
    cue = frame(c, 440, e_cd=True)
    assert cue["confirmed"]["action"] == "E"
    assert cue["steps"][0]["action"] == "切人"
    assert frame(c, 700)["automation"]["slot"] == 2


def test_failed_setup_does_not_leak_across_repeated_rotation():
    c = setup("甲 E", "甲 普攻@1", "乙 E")
    frame(c, 0, e=True)
    c.acknowledge_action(1, "E", 0)
    frame(c, 100, e_cd=True)
    assert frame(c, 200, e_cd=True)["automation"]["action"] == "普攻"
    c.acknowledge_action(1, "普攻", 200)
    frame(c, 1250)
    frame(c, 1400, slot=2, e=True)
    c.acknowledge_action(2, "E", 1400)
    frame(c, 1500, slot=2, e_cd=True)
    frame(c, 1600, slot=2, e_cd=True)
    for ms in (1850, 1930, 2030):
        cue = frame(c, ms, e_cd=True)
    # Both skills are now cooling. Neither a switch back nor an unbuffed attack.
    assert not cue["automation"] and not cue.get("confirmed")
    assert "跳过后续攻击" in cue["adjustment"]


def test_one_decimal_flash_after_darkening_does_not_grant_followup():
    c = setup("甲 E", "甲 普攻@3", "乙 E")
    for ms in (0, 80):
        frame(c, ms, e=True)
    frame(c, 160)
    cue = frame(c, 240, e_cd=True)
    assert not cue["automation"] and not cue.get("confirmed")
    assert frame(c, 320, e=True)["automation"]["action"] == "E"


@pytest.mark.parametrize("move", ["E", "Q"])
def test_near_duplicate_timer_frames_cannot_unlock_attack_or_switch(move):
    c = setup("甲 " + move, *(["甲 普攻@2"] if move == "E" else []), "乙 E")
    ready = {move.lower(): True}
    cd = {move.lower() + "_cd": True}
    frame(c, 0, **ready)
    assert c.acknowledge_action(1, move, 10)
    for ms in (100, 100, 111, 150):
        cue = frame(c, ms, **cd)
        assert not cue.get("confirmed") and not cue["automation"]
    # A brief timer-shaped flash disappears and must not count as a cast.
    assert not frame(c, 180, **ready)["automation"]
    assert not frame(c, 250, **cd).get("confirmed")
    cue = frame(c, 310, **cd)
    assert cue["confirmed"]["action"] == move
    if move == "E":
        assert cue["automation"]["action"] == "普攻"
    else:
        assert cue["blocked"] == "技能收招" and not cue["automation"]


def test_live_dim_alone_is_not_a_single_use_skill_confirmation():
    def tile(value):
        image = Image.new("L", (72, 72), 140)
        ImageDraw.Draw(image).rectangle((29, 8, 43, 64), fill=value)
        return image
    c = setup("甲 E", "甲 普攻@2", "乙 Q")
    frame(c, 0, e=True, icon=tile(245))
    c.acknowledge_action(1, "E", 0)
    for ms in (110, 240, 400):
        cue = frame(c, ms, e=True, icon=tile(175))
        assert not cue.get("confirmed") and not cue["automation"]


def test_fast_burst_cd_does_not_trigger_the_premature_switch_seen_in_replay():
    c = setup("甲 Q", "乙 E")
    frame(c, 0, q=True)
    c.acknowledge_action(1, "Q", 0)
    frame(c, 180, q_cd=True)
    assert frame(c, 250, q_cd=True)["confirmed"]["action"] == "Q"
    assert not frame(c, 510, q_cd=True)["automation"]
    assert not frame(c, 610, q_cd=False)["automation"]
    assert frame(c, 810, q_cd=True)["automation"]["slot"] == 2


def test_explicit_manual_switch_preempts_an_older_switch_deadline():
    c = setup("乙 E", "丙 Q", "丁 E")
    frame(c, 0)
    c.acknowledge_action(2, "切人", 0)
    frame(c, 100, manual_switch=3)
    assert not frame(c, 190, slot=3, settling=True)["automation"]
    cue = frame(c, 300, slot=3, q=True)
    assert (cue["automation"]["slot"], cue["automation"]["action"]) == (3, "Q")


def test_manual_switch_gives_new_slot_time_to_appear_but_expires_on_failure():
    c = setup("甲 E", "乙 E")
    assert frame(c, 0, e=True)["automation"]
    assert not frame(c, 100, e=True, manual_switch=2)["automation"]
    assert not frame(c, 690, e=True)["automation"]
    assert frame(c, 780, e=True)["automation"]["action"] == "E"


@pytest.mark.parametrize("action", ["重击", "长按E", "普攻"])
def test_prompt_renewal_cannot_extend_stale_manual_input(monkeypatch, action):
    from pojun.games.genshin_theater import combat_input
    now, down = 0, False
    monkeypatch.setattr(combat_input, "time", Mock(monotonic=lambda: now))
    monkeypatch.setattr(combat_input, "_foreground", lambda hwnd: True)
    monkeypatch.setattr(combat_input, "_down", lambda key: down)
    buttons = combat_input.CombatInput(lambda: 1)
    buttons.prompt(1, action, 0)
    buttons.sample()
    now, down = .01, True
    buttons.sample()
    for now in (.2, .4, .6):
        buttons.prompt(1, action, 0)
    if action != "普攻":
        down = False
        buttons.sample()
    assert buttons.take(1) is None


def test_dodge_breaks_numeric_evidence_and_keeps_active_attack_time():
    c = setup("甲 E", "甲 普攻@2", "乙 E")
    frame(c, 0, e=True)
    c.acknowledge_action(1, "E", 0)
    frame(c, 100, e_cd=True)
    assert not frame(c, 180, dodging=True, e_cd=True)["automation"]
    assert not frame(c, 500, e_cd=True)["automation"]
    assert frame(c, 600, e_cd=True)["automation"]["action"] == "普攻"
    c.acknowledge_action(1, "普攻", 600)
    frame(c, 900)
    assert not frame(c, 1000, dodging=True)["automation"]
    assert frame(c, 1650)["in_progress"]["remaining"] == pytest.approx(1.7)


def test_missing_skill_probe_advances_only_in_verified_timed_hud():
    c = setup("甲 E", "甲 普攻@1", "乙 E")
    for ms in (0, 120, 230, 320, 430):
        assert not frame(c, ms, e=None)["automation"]
    cue = frame(c, 570, e=None)
    assert cue["automation"]["slot"] == 2 and not cue.get("confirmed")


def test_local_condition_defers_without_issuing_or_unlocking_the_dependent_attack(monkeypatch):
    monkeypatch.setattr("pojun.games.genshin_theater.strategy_reference.strategy_conditions",
                        lambda _: {"team": sorted(PARTY.values()), "rules": {"甲": {"E": ((("q-ready", None),),)}}})
    c = setup("甲 E", "甲 普攻@2", "乙 E")
    d = CombatDirector(c, Mock(), Mock())
    d.bind(tuple(PARTY.values()), {}, None)
    d.meter.remaining.return_value = 2
    d.meter.feedback.return_value = {}
    d.observer.observe = Mock(return_value={"e_cd": False})
    d._review = d._quick_check = Mock()
    auto = Mock(enabled=True, requested=True, override_label="", last_action=None)
    image = Image.new("RGB", (1280, 720))
    def observe(ms):
        snap = HudSnapshot("test", "combat", active_slot=1, skill_ready=True, burst_ready=False)
        return d.step(image, snap, PARTY, ms, True, auto, {}, None, "")
    for ms in (0, 100, 200, 320):
        cue = observe(ms)
        assert not cue["automation"] and not c.acknowledge_action(1, "E", ms)
    assert "条件未满足" in cue["adjustment"]
    assert observe(450)["automation"]["slot"] == 2
