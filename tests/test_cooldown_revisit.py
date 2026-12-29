"""Revisit decisions taken from the act-four guard encounter, without game input."""
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.core.plugin import HudSnapshot

TEAM = dict(enumerate(("哥伦比娅", "兹白", "娜维娅", "行秋"), 1))


def create(*keys):
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(list(TEAM.values()), list(keys))
    return coach


def cue(coach, ms, active, *, e=False, bursts=(), timer=False, checks=None):
    flags = {"e_cd": timer, "q_cd": False}
    flags.update(checks or {})
    snap = HudSnapshot("test", "combat", active_slot=active, skill_ready=e,
                       burst_ready_slots=bursts, burst_ready=active in bursts,
                       extra={"checks": flags})
    return coach.update(snap, TEAM, ms, remaining_s=160)


def test_charged_skill_timer_prevents_speculative_return_after_negative_observation():
    coach = create("娜维娅 E","娜维娅 普攻x1","兹白 E")
    assert cue(coach, 0, 3, e=True)["automation"]["action"] == "E"
    assert coach.acknowledge_action(3, "E", 10)
    cue(coach, 100, 3, timer=True)
    cue(coach, 200, 3, timer=True)
    cue(coach, 300, 3, timer=True)
    assert coach.cooldowns(300)["娜维娅"]["E"] == 8710
    coach._seek(0)
    # The previous loop switched into this slot with 4625 ms still on its timer.
    assert cue(coach,4385,2,e=True)["automation"]["action"] == "E"
    coach._seek(0)
    assert cue(coach,9011,2,e=True)["automation"]["slot"] == 3


def test_unconfirmed_e_is_not_a_cast_but_timer_extends_its_recheck():
    coach = create("兹白 E","兹白 普攻x4","行秋 Q")
    cue(coach,0,2,e=True)
    assert coach.acknowledge_action(2,"E",10)
    coach._defer_probe("兹白","E",4000,visible_timer=True)
    coach._seek(0)
    assert coach.cooldowns(4001)=={}
    assert cue(coach,9000,4,bursts=(4,))["automation"]["action"]=="Q"
    coach._seek(0)
    assert cue(coach,9300,2,e=True)["automation"]["action"]=="E"


def test_no_cycle_through_failed_skills_and_real_sidebar_signal_recovers():
    coach = create("行秋 Q","行秋 E","哥伦比娅 E","哥伦比娅 Q",
                   "娜维娅 E","娜维娅 普攻x1","兹白 E","兹白 普攻x4")
    cue(coach,0,4)
    coach._cooldown_until.update({("行秋","E"):13000, ("行秋","Q"):12000,
                                  ("哥伦比娅","E"):15000, ("娜维娅","E"):4600})
    coach._defer_probe("娜维娅","E",100,visible_timer=True)
    coach._defer_probe("兹白","E",100,visible_timer=True)
    coach._defer_probe("哥伦比娅","Q",100)
    coach._seek(0)
    for now in range(200,4500,100):
        assert cue(coach,now,4,timer=True)["automation"] is None
    assert cue(coach,4500,4,bursts=(1,))["automation"]["slot"]==1
