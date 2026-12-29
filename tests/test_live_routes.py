"""Offline contracts for staged requests, season changes and repeated UI frames."""
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

from pojun.games.genshin_theater import online_choice as planner
from pojun.games.genshin_theater.request_time import route_model, split_team
from pojun.games.genshin_theater.season_library import SeasonLibrary
from pojun.games.genshin_theater.season_notes import nominations


TEAM = ["玛薇卡","芙宁娜","希诺宁","班尼特"]
SEASON = SimpleNamespace(season_id="A",elements=["Geo","Pyro","Hydro"],opening_characters=[],special_guests=[])


class Gateway:
    model = "main"
    base_url = "https://example.invalid/v1"
    api_key = "fake"
    provider = "custom"
    _parse_json_content = staticmethod(json.loads)

    def __init__(self):
        self.planning_routes = dict(team="team-fast", rotation="hand", choice="global",
                                    guide="library", precompute=True, thinking_off=True, split=True)
        self.sent = []

    def _stream_request(self, body, *, timeout, on_content):
        self.sent.append(body)
        response = {"team-fast":dict(team=TEAM, primary=TEAM[0]),
                    "hand":dict(blocks=[[TEAM[2],"E","普攻x2"],[TEAM[1],"EQ"],[TEAM[3],"E","Q"],
                                        [TEAM[0],"E","Q","重击@7"]]),
                    "global":dict(pick=1),
                    "library":dict(pairs=[TEAM[:2],TEAM[:2][::-1],["行秋","温迪"],["错误","链接"]])}
        return {"choices":[{"message":{"content":json.dumps(response[body["model"]])}}]}


def join(lib):
    worker = lib.worker
    if worker:
        worker.join(5)
    assert not lib.worker


def test_route_isolation_and_evidence():
    g=Gateway()
    assert planner.ask_choice(g,"选卡",dict(options=["甲","乙"]))[0]==0
    result=planner.ask_team(g,dict(available=dict.fromkeys(TEAM,{})))
    hand=planner.ask_rotation(g,result[0],{})
    assert "希诺宁 普攻x2" in hand
    assert [r['model'] for r in g.sent]==["global","team-fast","hand"]
    assert all(r["thinking"]=={"type":"disabled"} for r in g.sent)
    assert all(r["response_format"]=={"type":"json_object"} for r in g.sent)
    payload=g.sent[-1]['messages'][0]['content']
    assert '"kqm"' in payload and '战意' in payload and '产球' in payload
    assert g.model=="main"
    g.planning_routes["split"]=False
    assert split_team(g)
    g.planning_routes["team"]="hand"
    assert not split_team(g)
    assert route_model(None,"rotation") is None


def test_stream_progress_extends_only_until_budget(monkeypatch):
    from pojun.games.genshin_theater import deepseek_analyst as transport
    clock = SimpleNamespace(monotonic=lambda:10.)
    monkeypatch.setattr(transport, "time", clock)
    deadline = transport._ProgressDeadline(12., 20.)
    assert transport._time_left(deadline)==2.
    deadline.progress()
    assert transport._time_left(deadline)==6.
    clock.monotonic=lambda:15.
    deadline.progress()
    assert transport._time_left(deadline)==5.
    clock.monotonic=lambda:20.
    with pytest.raises(TimeoutError):
        transport._time_left(deadline)


def test_repair_borrows_only_unspent_stage_time():
    from pojun.games.genshin_theater.request_time import RequestTime, compact_request
    class Split(Gateway):
        total_budget_s = 55
        def _stream_planning(self, body, *, timeout, on_content, progress_budget):
            return timeout, progress_budget
    g=Split()
    timer=RequestTime()
    def repair():
        return compact_request(g, "fix", 6, 250, stage="rotation")
    timer.state=(21.,None)
    assert timer.run(repair)==(12,34.)
    timer.state=(51.,None)
    assert timer.run(repair)==(4.,4.)
    timer.state=(55.,None)
    with pytest.raises(TimeoutError):
        timer.run(repair)


def test_default_model_split_team_keeps_enemy_and_run_context():
    g=Gateway()
    g.model="auto/deepseek-v4.1-flash"
    g.planning_routes.update(team="", rotation="", choice="", guide="")
    def reply(body, *, timeout, on_content):
        assert timeout==12 and body["model"]==g.model
        assert body["reasoning_effort"]=="none"
        payload=body["messages"][0]["content"]
        assert "敌方目标" in payload and "后续首领名" in payload and "mechanics" in payload
        return {"choices":[{"message":{"content":json.dumps(dict(team=TEAM, primary=TEAM[0]))}}]}
    g._stream_request=reply
    facts=dict(available=dict.fromkeys(TEAM,{}), enemies=["敌方目标"],run={"next":"后续首领名"})
    assert planner.ask_team(g,facts)[0]==TEAM


def test_only_relevant_pairs_and_no_raw_inputs(tmp_path):
    g=Gateway()
    lib=SeasonLibrary(g,tmp_path,Mock())
    lib.observe(SEASON,TEAM+["温迪","UID123456789"])
    join(lib)
    assert len(g.sent)==1 and "温迪" not in str(g.sent) and "123456789" not in str(g.sent)
    assert lib.relevant("A",TEAM)==[TEAM[:2]]
    assert not lib.relevant("B",TEAM) and not lib.relevant("A",TEAM[1:])
    restarted=SeasonLibrary(g,tmp_path,Mock())
    restarted.observe(SEASON,TEAM)
    join(restarted)
    assert len(g.sent)==1 and restarted.relevant("A",TEAM)==[TEAM[:2]]
    assert not nominations(dict(pairs=[TEAM[:2]+["错误机制"]]),TEAM)
    for _ in range(10):
        restarted.observe(SEASON,TEAM)
    assert len(g.sent)==1
    restarted.observe(SEASON,TEAM+["行秋"])
    join(restarted)
    assert len(g.sent)==1
    current=next(tmp_path.glob("*.json"))
    obj=json.loads(current.read_text(encoding='utf8'))
    obj["created"]=1
    current.write_text(json.dumps(obj),encoding='utf8')
    expires=SeasonLibrary(g,tmp_path,Mock())
    expires.observe(SEASON,TEAM)
    join(expires)
    assert len(g.sent)==1  # no weekly refresh
    assert expires.relevant("A",TEAM)==[TEAM[:2]]
    assert "行秋" in obj["names"] and len(obj["names"]) > len(TEAM)
    g.planning_routes["precompute"] = False
    reader = SeasonLibrary(g,tmp_path,Mock())
    reader.observe(SEASON, TEAM[:1])
    assert reader.relevant("A",TEAM)==[TEAM[:2]] and not reader.worker


def test_off_and_late_reply(tmp_path):
    g=Gateway()
    g.planning_routes['precompute']=False
    lib=SeasonLibrary(g,tmp_path,Mock())
    lib.observe(SEASON,TEAM)
    assert not lib.worker and not g.sent
    g.planning_routes['precompute']=True
    lib=SeasonLibrary(g,tmp_path,Mock())
    delay=threading.Event()
    entered=threading.Event()
    request=g._stream_request
    def blocked(*args,**kw):
        entered.set()
        assert delay.wait(3)
        return request(*args,**kw)
    g._stream_request=blocked
    lib.observe(SEASON,TEAM)
    assert entered.wait(3)
    lib.observe(SimpleNamespace(**{**vars(SEASON),'season_id':"B","elements":["Unknown"]}),TEAM[:1])
    delay.set()
    join(lib)
    assert not lib.relevant("B",TEAM) and not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize("sequence,expected",[
    (["普攻@0.5","普攻@0.5"],"普攻x2"),
    (["普攻@0.3~0.6","普攻@0.3~0.6"],"普攻x2"),
    (["重击@2","重击@2"],"重击@4"),
    (["普攻@1.5秒"],"普攻@1.5"),
])
def test_recorded_repetitions(sequence,expected):
    reply=dict(blocks=[["甲","战技",*sequence],["乙","Q"],["丙","E"],["丁","E"]])
    team=list("甲乙丙丁")
    keys=planner._rotation_keys(reply,team)
    assert keys[:2]==["甲 E","甲 "+expected] and planner._valid_rotation(team,keys)


def test_two_skills_need_reset_evidence_unless_charged():
    from pojun.games.genshin_theater.mechanic_review import review_rotation
    report = review_rotation(["行秋","娜维娅"],["行秋 E","行秋 Q","行秋 E","娜维娅 E","娜维娅 E"])
    hints = "".join(report.get("hints",[]))
    assert "21秒" in hints and "娜维娅：同次站场" not in hints


def test_benefit_depends_on_actual_team_not_on_character_name():
    pool = ["娜维娅","希诺宁","叶洛亚","班尼特"]
    assert planner.conflicting_claim(pool, "班尼特加攻，希诺宁采样减抗")
    assert not planner.conflicting_claim(pool, "希诺宁无法减抗")
    assert not planner.conflicting_claim(TEAM, "希诺宁采样减抗")
    assert planner.conditional_roles(pool)["希诺宁"]["from"]==["班尼特"]
    keys=planner._rotation_keys({"blocks":[[n,"E"] for n in pool],"guide":["希诺宁先E挂减抗"]},pool)
    assert "不足" in keys.guide[0]
