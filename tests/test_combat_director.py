from unittest.mock import Mock
from threading import Event
from PIL import Image
from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater import online_choice, micro_advice
from pojun.games.genshin_theater.combat_director import CombatDirector, CombatReport
from pojun.games.genshin_theater.combat_coach import CombatCoach

NAMES=tuple("甲乙丙丁")
PARTY=dict(enumerate(NAMES,1))
SCOPE=dict(act=1,star_seconds=85,enemies=["目标"])
PLAN=["甲 E","乙 E","丙 E","丁 E"]
NEW=["丁 Q","丙 E","乙 E","甲 E"]


def director():
    coach=CombatCoach(online_only=True)
    coach.set_online_rotation(list(NAMES),PLAN)
    d=CombatDirector(coach,Mock(),Mock())
    d.bind(NAMES,SCOPE,"model")
    d.meter.remaining.return_value=62
    d.meter.feedback.return_value={}
    return d


def test_report_never_counts_duplicates_or_assumes_missing_hp_is_no_damage():
    r=CombatReport()
    for i in range(8):
        r.observe(i*100,1,{},dict(age_ms=i*100,visible_count=1,lowest_hp=90,compared_count=1,drop_pp=8),
                  ("甲","E",0))
    s=r.summary(700)
    assert s["comparable_samples"]==s["samples_with_hp_loss"]==s["issued"]["E"]==1
    assert "visible_count" not in r.summary(1000)
    r.observe(1100,2,{},dict(age_ms=0,visible_count=0,compared_count=0,drop_pp=None),None)
    assert r.comparisons==1 and r.switches==0
    r.observe(1200,2,{}, {}, None)
    assert r.switches==1
    r.reset()
    assert not r.summary(2000)


def test_confirmed_cast_during_objective_gap_counts_without_arming():
    d = director()
    d.report.observe(0, 1, {}, {}, ("甲", "Q", 0))
    d.observer.observe = Mock(return_value={})
    d.coach.update = Mock(return_value={"confirmed":dict(actor="甲", action="Q")})
    auto = Mock()
    d.step(Image.new("RGB",(1280,720)), HudSnapshot("test","combat",active_slot=1),
           PARTY, 1500, False, auto, SCOPE, Mock(model="model"), "", live=True)
    assert d.report.summary(1500)["confirmed"] == {"甲 Q":1}
    assert auto.frame.call_args.args[4] is False


def test_queue_is_invalidated_even_if_party_returns(monkeypatch):
    d=director()
    gate=Event()
    def answer(*args):
        gate.wait(1)
        return NEW
    monkeypatch.setattr(online_choice,"ask_rotation",answer)
    d._review_requested=True
    d._review(Mock(),NAMES,SCOPE,0,75)
    d.bind(NAMES[::-1],SCOPE,"model")
    d.bind(NAMES,SCOPE,"model")
    gate.set()
    d._worker.join(2)
    assert d._mail.empty() and not d._pending
    old=d._mail
    d.bind(NAMES,dict(SCOPE,act=2),"model")
    assert old is not d._mail
    old=d._mail
    d.reset()
    assert old is not d._mail


def test_same_review_never_restarts_the_rotation():
    d=director()
    d._mail.put((d.coach.preview(NAMES),PLAN,0))
    assert not d._receive(NAMES,100,{},True)
    assert d._pending is None
    d.log.emit.assert_called_with("combat_review_discard",reason="动作和时长均未变化")


def test_review_only_installs_at_fresh_cycle():
    d=director()
    c=d.coach
    snap=HudSnapshot("test","combat",active_slot=1,skill_ready=True)
    cue=c.update(snap,PARTY,0)
    d._mail.put((c.preview(NAMES),NEW,0))
    assert not d._receive(NAMES,100,cue,True)
    c._cycle=2
    cue=c.update(snap,PARTY,200)
    assert not d._receive(NAMES,200,cue,False)
    assert d._receive(NAMES,300,cue,True)
    assert c.preview(NAMES).startswith("4 Q")
    c.update(snap,PARTY,400)
    d._mail.put((c.preview(NAMES),PLAN,0))
    assert not d._receive(NAMES,61000,cue,True) and not d._pending


def test_micro_is_bounded_and_does_not_write_game_input(monkeypatch):
    d=director()
    f=Mock(return_value="AIM")
    monkeypatch.setattr(micro_advice,"ask_micro",f)
    d.report.observe(0,1,{}, {}, ("甲","E",0))
    d._quick_check(Mock(),NAMES,SCOPE,5000,60)
    d._quick_worker.join(2)
    d._quick_check(Mock(),NAMES,SCOPE,5100,60)
    f.assert_called_once()
    cue=dict(summary="动作",automation={"slot":2})
    d._accept_hint(5100,cue)
    assert "对准" in cue["summary"] and cue["automation"]=={"slot":2}
    d._quick.put((0,"REVIEW"))
    d._accept_hint(7100,cue)
    assert not d._review_requested


def test_gate_only_blocks_command_and_does_not_acknowledge(monkeypatch):
    d=director()
    d.observer.observe=Mock(return_value={"e_cd":False})
    d._rules={"team":sorted(NAMES),"rules":{"甲":{"E":((("q-ready",None),),)}}}
    snap=HudSnapshot("test","combat",active_slot=1,skill_ready=True,burst_ready=False)
    auto=Mock(override_label="",last_action=None,enabled=False,requested=True)
    analyst=Mock(model="model")
    image=Image.new("RGB",(1280,720))
    cue=d.step(image,snap,PARTY,0,True,auto,SCOPE,analyst,"")
    assert not cue["automation"] and cue["blocked"] and not d.coach.acknowledge_action(1,"E",0)
    snap.burst_ready=True
    cue=d.step(image,snap,PARTY,200,True,auto,SCOPE,analyst,"")
    assert cue["automation"]["action"]=="E"


def test_early_damage_does_not_hide_later_stall_or_make_it_permanent(monkeypatch):
    d = director()
    d._cycle = 2
    for second in range(11):
        t = second*1000
        reading = dict(age_ms=0, compared_count=1, drop_pp=20 if second==1 else 0,
                       boss_percent=80 if second else 100)
        d.report.observe(t, 1, {"confirmed":dict(actor="甲", action="E")}, reading, ("甲","E",t))
        if second == 9:
            assert not d.report.needs_review(t)
    assert d.report.needs_review(10000)
    request = Mock(return_value=NEW)
    monkeypatch.setattr(online_choice, "ask_rotation", request)
    d._review(Mock(), NAMES, SCOPE, 10000, 50)
    d._worker.join(2)
    feedback = request.call_args.args[2]["combat_feedback"]
    assert feedback["samples_with_hp_loss"] == 1
    assert feedback["recent"]["samples_with_hp_loss"] == 0
    assert feedback["recent"]["issued"] == {"甲 E":9}
    d.report.observe(10200,1,{},dict(age_ms=0,compared_count=1,drop_pp=7),None)
    assert not d._receive(NAMES,10200,{},True)
    assert not d._pending and not d.report.needs_review(10200)


def test_missing_bars_or_sparse_feedback_do_not_trigger_stall():
    r = CombatReport()
    for i in range(10):
        r.observe(i*1000, 1, {"confirmed":dict(actor="甲", action="E")},
                  dict(age_ms=0, compared_count=1, drop_pp=0), ("甲", "E", i*1000))
    assert r.needs_review(9000)
    assert not r.needs_review(9800)
    assert not r.needs_review(18000)
    assert not r.summary(18000)["recent"]["confirmed"]
