from types import SimpleNamespace

import pytest
from pojun.games.genshin_theater import burst_supplement as sup, rotation_sim
from pojun.games.genshin_theater.manual_guide import GuidedRotation, SessionGuide

TEAM = ["阿蕾奇诺","伊安珊","叶洛亚","恰斯卡"]
HAND = GuidedRotation(["阿蕾奇诺 E","伊安珊 E","伊安珊 Q","叶洛亚 E",
                       "恰斯卡 E","恰斯卡 重击@3","阿蕾奇诺 重击@0.5","阿蕾奇诺 普攻x8"],())
CONTEXT = {"team_plan":{"primary":TEAM[0]},"enemies":["浊水喷吐幻灵","浊水粉碎幻灵"]}


def test_missing_decisions_do_not_replace_the_approved_hand():
    assert sup.missing(TEAM,HAND) == [TEAM[0],TEAM[2],TEAM[3]]
    revised = sup.apply(TEAM,HAND,CONTEXT,dict(q_policy={
        TEAM[0]:dict(mode="resource",hp=40), TEAM[2]:dict(mode="buff"),
        TEAM[3]:dict(mode="damage")}))
    assert [k for k in revised if not k.endswith(" Q") or k in HAND] == HAND
    assert revised[-1] == "阿蕾奇诺 Q" and len(HAND)==8
    assert not sup.missing(TEAM,revised)
    source, required, approx = rotation_sim._compile(TEAM,revised,dict(zip(TEAM,"abcd")),[])
    assert approx and "a burst;" not in source and "d burst;" not in source
    assert "c burst;" in source and "b burst;" in source


@pytest.mark.parametrize("extra", [
    {"q_policy": {"阿蕾奇诺":{"mode":"damage"}}},
    {"q_policy": {"阿蕾奇诺":{"mode":"resource","hp":0}}},
    {"q_policy": {"伊安珊":{"mode":"buff"}}},
    {"q_hold":{"阿蕾奇诺":"没亮"}},
    {"blocks":[]},
    {},
])
def test_decline_unsafe_or_partial_response(extra):
    reply = {"q_hold":{"叶洛亚":"保留增益","恰斯卡":"节省动画时间"}}
    if "q_hold" in extra:
        reply["q_hold"].update(extra["q_hold"])
    else:
        reply.update(extra)
    with pytest.raises(ValueError):
        sup.apply(TEAM,HAND,CONTEXT,reply)


def test_timeout_shows_scoped_guide_only(tmp_path):
    guide = SessionGuide(tmp_path/"empty")
    step = SimpleNamespace(stage_label="已选阵容", in_combat=False, squad=TEAM)
    s = SimpleNamespace(_coach=SimpleNamespace(has_rotation=lambda _:False), _battle_context={},
                       _rotation_for=tuple(TEAM), _rotation_error="超时")
    s._mechanic_hint = (s._rotation_for, "攻略参考")
    assert guide.lines(step,s) == ("攻略参考",)
    s._rotation_for = tuple(TEAM)
    assert not guide.lines(step,s)


@pytest.mark.parametrize("event", ["timeout", "combat", "replaced", "ready"])
def test_one_supplement_never_blocks_initial_hand(monkeypatch, event):
    from threading import Event
    from pojun.games.genshin_theater.live_session import LiveTheaterSession
    from pojun.games.genshin_theater.combat_coach import CombatCoach
    from pojun.games.genshin_theater import request_time
    monkeypatch.setattr(request_time, "fast_requests", lambda _: True)
    monkeypatch.setattr(request_time, "split_team", lambda _: True)
    started, release, done = Event(), Event(), Event()
    finished = []
    def log(kind, **fields):
        finished.append(kind)
        if kind != "burst_review_start":
            done.set()
    def review(*args):
        started.set()
        assert release.wait(2)
        if event=="timeout":
            raise TimeoutError()
        return sup.apply(TEAM, HAND, CONTEXT, dict(q_hold={
            TEAM[0]:"保留契约", TEAM[2]:"保留增益", TEAM[3]:"节省动画时间"}))
    monkeypatch.setattr(sup,"review",review)
    coach = CombatCoach(True)
    assert coach.set_online_rotation(TEAM, HAND)
    original = coach.rotation_token
    names = tuple(TEAM)
    s = SimpleNamespace(analyst=object(), _last_step=SimpleNamespace(in_combat=False),
        _rotation_for=names, _burst_reviews=set(), _coach=coach, diagnostics=SimpleNamespace(emit=log),
        _last_screen_type="battle_team", _rotation_bank={}, _selected=names, rotation_memory=None)
    for _ in range(2):
        LiveTheaterSession._complete_burst_plan(s,names,HAND,CONTEXT,"test","key")
    assert started.wait(1) and coach.rotation_token is original
    if event=="combat":
        s._last_step.in_combat = True
    if event=="replaced":
        s._rotation_for = tuple(TEAM)
    release.set()
    assert done.wait(1)
    assert finished.count("burst_review_start")==1
    assert (coach.rotation_token is original) == (event!="ready")
    assert ("key" in s._rotation_bank) == (event=="ready")
