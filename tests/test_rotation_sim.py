"""Simulate finite online replies. No live account, game, or online credentials."""
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pojun.games.genshin_theater import rotation_sim as sim, online_choice as online
from pojun.games.genshin_theater.account_store import AccountStore
from pojun.games.genshin_theater.live_session import LiveTheaterSession, LiveSessionConfig
from pojun.games.genshin_theater.manual_guide import GuidedRotation

TEAM = ["芙宁娜","希诺宁","班尼特","玛薇卡"]
UID = "100111222"
BLOCKS = [["芙宁娜","EQ"],["希诺宁","E","普攻@1.25"],["班尼特","EQ"],["玛薇卡","EQ","重击@6.5"]]
PLAN = dict(blocks=BLOCKS,guide=["起手","输出","应变"])
ALT = dict(blocks=[BLOCKS[i] for i in [2,0,1,3]],guide=["提前","输出","应变"])


def inventory():
    data = dict(format="GOOD",version=3,source="synthetic",characters=[],weapons=[],artifacts=[])
    for i,key in enumerate(["Furina","Xilonen","Bennett","Mavuika"]):
        data["characters"].append(dict(key=key,level=90,ascension=6,constellation=1,
                                       talent=dict(auto=6,skill=8,burst=9)))
        data["weapons"].append(dict(key="PrototypeArchaic" if i==3 else "FavoniusSword",
                                     level=90,ascension=6,refinement=3,location=key))
        for slot,stat in zip(["flower","plume","sands","goblet","circlet"],
                            ["hp","atk","enerRech_","atk_","critRate_"]):
            data["artifacts"].append(dict(setKey="NoblesseOblige",location=key,level=20,rarity=5,
                slotKey=slot,mainStatKey=stat,substats=[dict(key="critDMG_",value=7.8)]))
    return data


@pytest.fixture
def run(tmp_path,monkeypatch):
    if not sim.policy():
        pytest.skip("local gcsim v2.52.1 required")
    monkeypatch.setattr(sim,"_RUNS",tmp_path/"sim")
    store = AccountStore(tmp_path/"account.db")
    store.import_selected_good(UID,inventory())
    session = LiveTheaterSession(config=LiveSessionConfig(uid=UID,blocking_analysis=True,simulate_rotations=True),
                                 store=store,analyst=SimpleNamespace(model="test"))
    session.diagnostics.directory=tmp_path
    session._last_screen_type="battle_team"
    session._theater_until=time.monotonic()*1000+60000
    session._battle_context=dict(act=1,enemies=["样本"])
    session._read_builds({n:dict(level=90) for n in TEAM},battle=True)
    try:
        yield session
    finally:
        session.close_diagnostics()


def test_actual_sim_account_to_live_overlay_and_slot_cache(run,monkeypatch):
    replies = Mock(return_value=dict(PLAN,alternative=ALT))
    monkeypatch.setattr(online,"_ask_json",replies)
    run._ensure_rotation(dict(enumerate(TEAM,1)),time.monotonic()*1000)
    deadline=time.monotonic()+5
    while not run.simulation_caption(TEAM) and time.monotonic()<deadline:
        time.sleep(.02)
    assert run._coach.has_rotation(TEAM), run._rotation_error
    result=run._simulation_for(TEAM)
    assert result and result["status"]=="ok",result
    assert "实装靶测" in run.simulation_caption(TEAM) and result["equipped"]==TEAM
    assert result["alternative"]["dps"] > 0 and result["main"]["approximate"]
    assert result["main"]["sample_end_s"] < result["window_s"]
    assert "leading" not in result and "alternative_actions" in result
    assert replies.call_count == 1
    req = replies.call_args.args[2]
    assert "simulation_request" in req and UID not in json.dumps(req) and "pieces" not in json.dumps(req)
    files = list(sim._RUNS.glob("*/input.txt"))
    assert len(files)==2
    src = files[0].read_text()
    assert "talent=6,8,9" in src and "refine=3" in src and "count=4" in src
    assert "cd=0.39" in src and "hp=4780" in src and UID not in src
    run._ensure_rotation(dict(enumerate(TEAM[::-1],1)),time.monotonic()*1000)
    assert run._simulation_for(TEAM[::-1]) is result and replies.call_count==1
    run._coach.set_online_rotation(TEAM, ["芙宁娜 E","希诺宁 E","班尼特 E","玛薇卡 E"])
    assert not run.simulation_caption(TEAM)


def test_real_sim_second_team_and_reference_fallback(run):
    team=["行秋","班尼特","香菱","雷电将军"]
    keys=GuidedRotation([n+" EQ" for n in team]+["雷电将军 普攻@5"],[])
    report=sim.benchmark(team,keys,{}, {},run._sim_config)
    assert report["status"]=="ok" and report["main"]["dps"]>0
    assert "基准靶测" in sim.caption(report)
    keys[0]="行秋 长按E@1.2"
    assert sim.benchmark(team,keys,{}, {},run._sim_config)["status"]=="unavailable"


def test_only_eligible_loadouts_and_no_arbitrary_config(run):
    run._read_builds({n:dict(level=90,trial=i==0,is_friend_support=i==1)
                      for i,n in enumerate(TEAM)},battle=True)
    assert set(run._sim_builds)==set(TEAM[2:])
    run._sim_builds[TEAM[2]]["weapon"]='sword";\nattack'
    _,owned,lines=sim._setup(TEAM,run._sim_builds,run._sim_config)
    assert owned==[TEAM[3]] and not any("\nattack" in line for line in lines)
    with pytest.raises(sim.Unavailable):
        sim._setup(TEAM[:3]+["unknown"],{},run._sim_config)


def test_invalid_optional_candidate_does_not_alter_hand(monkeypatch):
    monkeypatch.setattr(online,"_ask_json",Mock(return_value=dict(PLAN,alternative=dict(blocks=[["丙","Q"]]))))
    keys=online.ask_rotation(None,TEAM,dict(simulate_candidates=True))
    assert not getattr(keys,"alternative",None) and keys==online._rotation_keys(PLAN,TEAM)


def test_late_result_is_discarded_and_worker_never_blocks_current_plan(run,monkeypatch):
    gate,done=threading.Event(),threading.Event()
    def fake(*args):
        gate.set()
        done.wait(2)
        return {"status":"ok"}
    monkeypatch.setattr(sim,"benchmark",fake)
    names=run._rotation_for=tuple(TEAM)
    keys=online._rotation_keys(PLAN,TEAM)
    run._coach.set_online_rotation(TEAM,keys)
    event = threading.Event()
    monkeypatch.setattr(run.diagnostics,"emit",lambda kind,**_: event.set() if kind=="simulation_discard" else None)
    run._schedule_simulation(names,keys,{})
    assert gate.wait(1) and run._coach.has_rotation(TEAM)
    run._rotation_for=()
    done.set()
    assert event.wait(2)
    assert not run._sim_cache and not run._sim_result


def test_untrusted_executable_and_timeout_keep_plan(run,monkeypatch):
    keys = online._rotation_keys(PLAN,TEAM)
    spawn = Mock(side_effect=sim.subprocess.TimeoutExpired("gcsim",1))
    monkeypatch.setattr(sim.subprocess,"run",spawn)
    with monkeypatch.context() as ctx:
        ctx.setattr(sim,"_SHA","incorrect")
        assert sim.benchmark(TEAM,keys,{}, {},run._sim_config)["reason"]=="组件未通过校验"
        spawn.assert_not_called()
    assert sim.benchmark(TEAM,keys,{}, {},run._sim_config)["reason"]=="模拟超时"
    assert spawn.call_count==1 and keys==online._rotation_keys(PLAN,TEAM)


def test_real_sim_rejects_truncated_loop(run):
    team=["行秋","班尼特","香菱","雷电将军"]
    keys=GuidedRotation([n+" EQ" for n in team]+["雷电将军 普攻@10"],[])
    result=sim.benchmark(team,keys,{}, {},dict(run._sim_config,window_s=10))
    assert result["status"]=="unavailable" and "窗口内" in result["reason"]


# Exercise the same two online turns and real background jobs as the menu.
def test_live_two_team_comparison_and_enemy_change(run,monkeypatch):
    team = ["行秋","班尼特","香菱","雷电将军"]
    other = ["行秋","班尼特","芙宁娜","雷电将军"]
    reply = dict(team=team, primary=team[-1], strategy="先放战技",
                 candidate=dict(team=other,primary=other[-1],strategy="持续伤害"))
    rotation = dict(team=team,blocks=[[n,"E"] for n in team],
                    candidate=dict(team=other,blocks=[[n,"E"] for n in other]))
    calls = Mock(side_effect=[reply,rotation])
    monkeypatch.setattr(online,"_ask_json",calls)
    run._battle_context=dict(act=3,enemies=["实验性场力发生装置"],star_seconds=85)
    cards = {n:dict(level=90,vigor=2) for n in team+other}
    facts = dict(run._battle_context,available=cards,**run._read_builds(cards,battle=True))
    run._online.submit("配队",facts,list(cards),"",dict(battle=facts,roster=[]))
    end=time.monotonic()+7
    while not run.simulation_caption(team) and time.monotonic()<end:
        time.sleep(.01)
    report = run._simulation_for(team)
    assert report and report["status"]=="ok", (report,run._rotation_error)
    assert calls.call_count == 2 and run._online.result.squad==team
    assert "candidate" in calls.call_args_list[0].args[1]
    assert calls.call_args.args[2]["candidate"]["builds"]["芙宁娜"]["等级"]==90
    assert "芙宁娜" not in calls.call_args.args[2]["context"]["builds"]
    assert "line" not in report["target"] and report["target"]["label"]=="岩抗70%"
    assert report["candidate"]["team"]==other
    assert report["candidate"]["equipped"]==["班尼特","芙宁娜"]
    assert report["equipped"]==["班尼特"] and "leading" not in report
    assert all(report[k]["cycles"]["window_s"]==85 for k in ("main","candidate"))
    assert run._coach.has_rotation(team) and not run._coach.has_rotation(other)
    assert "备队" in run.simulation_labels(team)[1]
    assert run.simulation_labels(other)==("","")
    assert len(list(sim._RUNS.glob("cycles/*/input.txt")))==2
    assert len({p.read_text().splitlines()[1] for p in sim._RUNS.rglob("input.txt")})==1
    payload = sim.for_planner(report)
    assert payload["candidate"]["team"] == other and UID not in json.dumps(payload)
    assert "pieces" not in json.dumps(payload)
    run._update_encounter(dict(act=3,enemies=["火史莱姆"]))
    assert not run.simulation_caption(team)


def test_bad_reserve_never_invalidates_primary(monkeypatch):
    team=["行秋","班尼特","芙宁娜","雷电将军"]
    other=team[:3]+["香菱"]
    available=dict.fromkeys(team+other,{"level":90,"vigor":1})
    facts=dict(available=available,compare_teams=True,enemies=["火史莱姆"])
    for alt in (dict(team=other,primary="香菱"),dict(team=team[::-1],primary="行秋"),
                dict(team=other[:3],primary="行秋"),dict(team=["未知"]+other[1:],primary="芙宁娜")):
        response=dict(team=team,primary="行秋",candidate=alt)
        monkeypatch.setattr(online,"_ask_json",Mock(return_value=response))
        metrics={}
        assert online.ask_team(None,facts,metrics)[0]==team
        assert "candidate" not in metrics
    reply=dict(blocks=[[n,"E"] for n in team],candidate=dict(team=other,blocks=[[n,"E"] for n in team]))
    monkeypatch.setattr(online,"_ask_json",Mock(return_value=reply))
    intent=dict(primary="行秋",candidate=dict(team=other,primary="行秋"))
    result=online.ask_rotation(None,team,dict(team_plan=intent,simulate_candidates=True))
    assert result==[n+" E" for n in team] and not hasattr(result,"candidate")


def test_cache_includes_enemy_phase_and_clock(run,monkeypatch):
    names=run._rotation_for=tuple(TEAM)
    keys=online._rotation_keys(PLAN,TEAM)
    run._coach.set_online_rotation(TEAM,keys)
    mock=Mock(return_value=dict(status="ok",main=dict(cycles=dict(status="ok"))))
    monkeypatch.setattr(sim,"benchmark",mock)
    event=threading.Event()
    monkeypatch.setattr(run.diagnostics,"emit",lambda kind,**_:event.set() if kind=="rotation_simulation" else None)
    for enemies,state,star,count in [(["甲"],"A",60,1),(["甲"],"A",60,1),(["乙"],"A",60,2),
                                     (["乙"],"B",60,3),(["乙"],"B",85,4)]:
        event.clear()
        run._schedule_simulation(names,keys,dict(enemies=enemies,enemy_state=state,star_seconds=star))
        assert event.wait(1) and mock.call_count==count


def test_comparison_requires_two_complete_comparable_windows():
    a=dict(dps=3000,iterations=16,sd=100,second_cycle=True,rankable=True,window_s=85)
    b=dict(a,dps=5000)
    def leading(other,context=None):
        report=dict(target=dict(rankable=True),main=dict(cycles=a),equipped=[],
                    candidate=dict(cycles=other,equipped=[]))
        sim._compare(report,"candidate",context or {})
        return report.get("leading")
    assert leading(b)=="candidate"
    assert leading(dict(b,dps=3020)) is None
    assert leading(dict(b,rankable=False)) is None
    assert leading(dict(b,window_s=60)) is None
    assert leading(b,dict(objective="保护镇石")) is None
