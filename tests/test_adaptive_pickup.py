"""Non-roster examples. Mechanics, deadlines and the tap count are independent."""
import pytest
from unittest.mock import Mock
from pojun.games.genshin_theater import combat_coach as mod
from pojun.games.genshin_theater.request_time import RequestTime, timed_request
from pojun.core.plugin import HudSnapshot

PARTY = dict(enumerate("甲乙丙丁",1))


def trial(monkeypatch, upgrade, *, empowered=True, taps="普攻x5"):
    effects = {"E":{"grant":["标记"],"upgrade_after_s":upgrade},
               "重击":{"consume":["标记"],"grant":["状态"]},
               "普攻":{"requires":["状态"]}}
    monkeypatch.setattr(mod,"_ordered_moves",lambda steps: {"丙":effects})
    c = mod.CombatCoach(True)
    assert c.set_online_rotation(list(PARTY.values()),["丙 E","丙 重击@0.5","丙 "+taps])
    def run(t,left=20,**checks):
        s = HudSnapshot("test","combat",active_slot=3,skill_ready=t==0,burst_ready=False,
                        extra={"checks":dict(e_cd=t>0,q_cd=False,**checks)})
        return c.update(s,PARTY,t,remaining_s=left)
    assert run(0)["automation"]["action"]=="E"
    if empowered:
        c._prepared["丙"]={"状态"}
    assert c.acknowledge_action(3,"E",0)
    run(100)
    return c,run


@pytest.mark.parametrize("upgrade,empowered,taps,left,action",[
    (1.5,True,"普攻x5",20,"普攻"),
    (0.5,True,"普攻x5",20,"重击"),
    (3,False,"普攻x5",20,"重击"),
    (3,True,"普攻x1",20,"重击"),
    (3,True,"普攻@2",20,"重击"),
    (3,True,"普攻x5",2,"重击"),
    (0,True,"普攻x5",20,"重击")])
def test_upgrade_is_optional_and_uses_only_available_taps(monkeypatch,upgrade,empowered,taps,left,action):
    c,run=trial(monkeypatch,upgrade,empowered=empowered,taps=taps)
    result=run(200,left)
    assert result["confirmed"]["action"]=="E"
    assert result["automation"]["action"]==action


def test_each_tap_used_once_and_no_wait_or_new_cycle(monkeypatch):
    c,run=trial(monkeypatch,1.2)
    actions=[]
    for t in (200,450,700,1200,1450,1700):
        cue=run(t)
        cmd=cue["automation"]
        assert cmd["cycle"]==1
        actions.append(cmd["step"])
        assert c.acknowledge_action(3,cmd["action"],t)
        if cmd["action"]=="重击":
            c.charge_released(t,500)
    assert actions==[3,4,2,5,6,7]


def test_interrupted_pickup_cannot_unlock_more_taps(monkeypatch):
    c,run=trial(monkeypatch,1)
    run(200)
    assert c.acknowledge_action(3,"普攻",200)
    assert run(550)["automation"]["action"]=="重击"
    assert c.acknowledge_action(3,"重击",550)
    c.charge_released(550,100)
    assert not run(700)["automation"]
    assert not c._pickup_route


@pytest.mark.parametrize("stream",[False,True])
def test_review_budget_also_limits_plain_requests(stream):
    timer = RequestTime(budget_s=3)
    timer.state = (2,None)
    api = Mock()
    timer.run(lambda:timed_request(api,{},30,stream=stream))
    call = api._stream_request if stream else api._request
    assert call.call_args.kwargs["timeout"]==1
    timer.state=(3,None)
    with pytest.raises(TimeoutError):
        timer.run(lambda:timed_request(api,{},30,stream=stream))
    assert call.call_count==1
