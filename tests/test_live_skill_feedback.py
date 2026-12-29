from types import SimpleNamespace
from unittest.mock import Mock
from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.combat_director import CombatReport
from pojun.games.genshin_theater.live_session import LiveTheaterSession
from pojun.games.genshin_theater.rotation_memory import signature, RotationMemory

PARTY = dict(enumerate(("阿蕾奇诺","行秋","伊安珊","叶洛亚"),1))


def setup(*moves):
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(list(PARTY.values()),list(moves))
    return coach


def frame(coach, t, *, active=3, e=True, q=False, timers=None, bursts=()):
    timers = timers or {}
    hud = HudSnapshot("test","combat",active_slot=active,skill_ready=e,burst_ready=q,
                      burst_ready_slots=bursts,extra={"checks":dict(e_cd="E" in timers,
                      q_cd="Q" in timers,timers_ms=timers)})
    return coach.update(hud,PARTY,t,remaining_s=60)


def test_icon_change_and_duplicate_plan_do_not_grant_extra_skill():
    c = setup("伊安珊 E","伊安珊 E","行秋 E")
    frame(c,0)
    assert c.acknowledge_action(3,"E",10)
    c._icon_change_ms = 200
    c._record_cast("伊安珊","E")
    c._seek(1)
    assert frame(c,740)["automation"]["slot"] == 2
    c._seek(0)
    assert frame(c,2000,active=2)["automation"]["action"] == "E"
    c._seek(0)
    assert frame(c,16100,active=2)["automation"]["slot"] == 3


def test_short_sidebar_flash_does_not_override_both_cooldowns():
    c = setup("伊安珊 Q","伊安珊 E","行秋 E")
    frame(c,0,active=2)
    c._cooldown_until.update({("伊安珊","Q"):7100,("伊安珊","E"):4500})
    for t in (10,76,160,350,450):
        c._seek(0)
        assert frame(c,t,active=2,bursts=() if t==160 else (3,))["automation"]["slot"]==2
    c._seek(0)
    assert frame(c,560,active=2,bursts=(3,))["automation"]["slot"]==3


def test_numeric_resume_corrects_nominal_without_granting_a_cast():
    c=setup("行秋 E","伊安珊 E")
    frame(c,0,e=False,timers={"E":4400})
    assert not c.cooldowns(0)
    frame(c,100,e=False,timers={"E":11900})
    assert not c.cooldowns(100)
    frame(c,200,e=False,timers={"E":4200})
    cue=frame(c,300,e=False,timers={"E":4100})
    assert not cue.get("confirmed")
    assert c.cooldowns(500)["伊安珊"]["E"] == 3900
    assert "3号E 3.9秒" in c.cooldown_label(PARTY,3,500)
    c._seek(1)
    assert frame(c,1500,active=2)["automation"]["slot"]==2
    c._seek(1)
    assert frame(c,4600,active=2)["automation"]["slot"]==3


def test_numeric_confirmation_overrides_press_and_handles_early_reset():
    c=setup("伊安珊 E","行秋 E")
    frame(c,0)
    assert c.acknowledge_action(3,"E",10)
    frame(c,100,e=False,timers={"E":8100})
    assert frame(c,200,e=False,timers={"E":8000})["confirmed"]["actor"]=="伊安珊"
    assert c.cooldowns(500)["伊安珊"]["E"]==7700
    frame(c,700)
    assert c.cooldowns(700)
    frame(c,800)
    assert not c.cooldowns(800)


def test_verified_reset_and_resource_timing_are_catalog_driven():
    c=setup("阿蕾奇诺 E","行秋 E","阿蕾奇诺 重击@1","阿蕾奇诺 Q")
    frame(c,0,active=1)
    c._record_preparation("阿蕾奇诺","E",now=100)
    c._record_preparation("阿蕾奇诺","重击",now=1600)
    assert c._decisions[-1]["early_ms"] == 3500
    c._cooldown_until["阿蕾奇诺","E"] = 30000
    c._record_preparation("阿蕾奇诺","Q",now=2000)
    assert c.cooldowns(2100)=={}


def test_only_report_sustained_unplanned_skill():
    report=CombatReport()
    report.started=0
    hud=HudSnapshot("test","combat",active_slot=1,skill_ready=True,burst_ready_slots=(4,),extra={})
    for ms in (0,200,400,600):
        report.observe_available(ms,PARTY,hud,{("阿蕾奇诺","E")},{})
    assert report.summary(600)["unplanned_ready_ms"]=={"叶洛亚 Q":600}


def test_ocr_punctuation_keeps_hand_but_changed_value_invalidates(tmp_path):
    original=dict(act=5,enemies=["目标"],blessing_effect="祝福等级9:攻击力+450")
    other=dict(original,blessing_effect="祝福等级9：攻击力+450")
    changed=dict(other,blessing_effect="祝福等级9：攻击力+400")
    names=list(PARTY.values())
    key=signature("model",original,names)
    assert key==signature("model",other,names)
    assert key!=signature("model",changed,names)
    assert key!=signature("model",dict(original,enemies=["另一目标"]),names)
    session=SimpleNamespace(_battle_context=original,_coach=Mock())
    LiveTheaterSession._update_encounter(session, other)
    session._coach.set_online_rotation.assert_not_called()
    LiveTheaterSession._update_encounter(session, changed)
    session._coach.set_online_rotation.assert_called_once_with([],[])
    memory=RotationMemory(tmp_path/"cache.json")
    moves=["阿蕾奇诺 E","行秋 E","行秋 Q","伊安珊 E","伊安珊 Q","叶洛亚 E","阿蕾奇诺 重击@1","阿蕾奇诺 普攻x8"]
    memory._write({key.replace("9:","9："):moves},None)
    assert memory.lookup("model",original,names)==moves
    assert not memory.lookup("model",changed,names)
    memory.remember("model", original, names, moves)
    assert len(memory._read()) == 1
    assert memory.reload_candidate(dict(parent=memory.parent,team=names,scope=other),"model")[2] == moves
