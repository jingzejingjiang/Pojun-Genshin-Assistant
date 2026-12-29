from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import online_choice as planner
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.combat_director import CombatDirector
from pojun.games.genshin_theater.manual_guide import GuidedRotation
from pojun.games.genshin_theater.rotation_memory import RotationMemory

TEAM = ["阿蕾奇诺", "行秋", "伊安珊", "叶洛亚"]
PRIOR = GuidedRotation(["阿蕾奇诺 E", "行秋 E", "伊安珊 E", "叶洛亚 E",
                        "阿蕾奇诺 重击@1.0", "阿蕾奇诺 普攻x8", "阿蕾奇诺 Q"], (), [50,5])
LIT = {"叶洛亚 Q":2313, "行秋 Q":1782, "伊安珊 Q":1782}
FACTS = dict(act=5, enemies=["浊水喷吐幻灵", "浊水粉碎幻灵"],
             combat_feedback=dict(unplanned_ready_ms=LIT, remaining_s=110))
PATCH = {"行秋":"待命", "伊安珊":"EQ", "叶洛亚":"E"}


def test_replay_stable_skills_and_terminal_burst(monkeypatch, tmp_path):
    coach = CombatCoach(True)
    assert coach.set_online_rotation(TEAM,PRIOR)
    report = Mock(started=0)
    report.needs_review.return_value = True
    report.summary.return_value = {"unplanned_ready_ms":LIT}
    d = CombatDirector(coach,Mock(),Mock())
    d.report = report
    d._cycle = 2
    d.meter.objective_snapshot.return_value = dict(defeated=0,total=3)
    ask = Mock(return_value={"moves":PATCH, "guide":["伊安珊先Q再E"]})
    monkeypatch.setattr(planner,"_ask_json",ask)
    d._review(Mock(),TEAM,FACTS,9300,110)
    d._worker.join(3)
    facts = ask.call_args.args[2]
    assert facts["options"] == TEAM[1:]
    assert facts["combat_feedback"]["remaining_s"]==110
    assert facts["combat_feedback"]["total"]==3
    assert "Hydro" in facts["context"]["enemy_hazards"]["immune"]
    assert not any(k in facts for k in ("simulation","kqm","candidate","output"))
    coach._bound = coach._online
    coach._cycle = 12
    assert not d._receive(TEAM,24000,dict(automation=dict(cycle=12,step=2)),True)
    assert coach.same_rotation(TEAM,PRIOR)
    assert d._receive(TEAM,39000,dict(automation=dict(cycle=12,step=1)),True)
    hand = coach.review_hand(TEAM)
    assert list(hand) == PRIOR[:1]+["行秋 待命","伊安珊 E","伊安珊 Q","叶洛亚 E"]+PRIOR[-3:]
    assert tuple(hand.burst_if)==(50,5)
    assert "3 E Q" in coach.guide_for(TEAM)[0]
    assert "先Q" not in str(hand.guide)
    mem = RotationMemory(tmp_path/"cache.json")
    mem.remember("online",FACTS,TEAM,hand)
    assert coach.same_rotation(TEAM,mem.lookup("online",FACTS,TEAM))


@pytest.mark.parametrize("moves",[{},dict(PATCH, 行秋="Q"),dict(PATCH, 阿蕾奇诺="待命"),
                                  dict(PATCH, 伊安珊="普攻x8"),dict(PATCH, 叶洛亚="待命",伊安珊="待命")])
def test_invalid_patch_keeps_hand(moves, monkeypatch):
    monkeypatch.setattr(planner,"_ask_json",Mock(return_value=dict(moves=moves)))
    with pytest.raises(ValueError):
        planner.review_bursts(Mock(),TEAM,FACTS,PRIOR)


def test_brief_ready_or_multi_action_visit_is_not_patched():
    assert planner.burst_review_options(PRIOR,dict(unplanned_ready_ms={
        "阿蕾奇诺 Q":2200, "行秋 Q":590, "伊安珊 E":1200}))==[]


def test_live_revision_is_scoped_to_the_encounter(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from pojun.games.genshin_theater.live_session import LiveTheaterSession
    from pojun.games.genshin_theater.rotation_memory import signature
    from threading import Event
    store = RotationMemory(tmp_path/"cache.json")
    coach = CombatCoach(True)
    monkeypatch.setattr(planner,"_ask_json",Mock(return_value={"moves":PATCH}))
    keys = planner.review_bursts(Mock(),TEAM,FACTS,PRIOR)
    coach.set_online_rotation(TEAM,keys)
    context = {"act":5,"enemies":FACTS["enemies"]}
    ready = Event()
    save = store.remember
    def record(*args):
        save(*args)
        ready.set()
    monkeypatch.setattr(store,"remember",record)
    key = signature("online",context,TEAM)
    s = SimpleNamespace(_coach=coach, analyst=SimpleNamespace(model="online"),
        _rotation_bank={key:PRIOR}, _rotation_context=lambda *_: context, rotation_memory=store)
    LiveTheaterSession._remember_review(s, dict(enumerate(TEAM,1)),40000)
    assert s._rotation_bank[key]==keys and ready.wait(2)
    assert store.lookup("online",context,TEAM)==keys
    assert not store.lookup("online",dict(context,act=6),TEAM)
    assert not store.lookup("online",dict(context,enemies=["其他"]),TEAM)


def test_replay_menu_requires_both_buttons_and_act(monkeypatch):
    from PIL import Image, ImageDraw
    from pojun.games.genshin_theater.live_session import _theater_replay_act
    from pojun.games.genshin_theater import roster_scan
    image = Image.new("RGB",(1280,720),"white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((300,600,960,640),fill="black")
    draw.rectangle((360,610,371,620),fill="red")
    lines = ["正于第7幕战斗","结束表演","继续战斗"]
    monkeypatch.setattr(roster_scan,"_recognize",lambda ocr,boxes:dict(zip(boxes,lines)))
    assert _theater_replay_act(image)==7
    lines[0]="第7幕"
    assert _theater_replay_act(image) is None
    lines[0]="正于第7幕战斗"
    lines[-1]="开始挑战"
    assert _theater_replay_act(image) is None
