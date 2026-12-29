"""Isolated control-center routes and the real menu -> team -> rotation mailbox."""
import json
import threading
import time
import urllib.request
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pojun import hub_inventory as inv
from pojun.hub_api import HubApiServer
from pojun.games.genshin_theater import online_choice as online
from pojun.games.genshin_theater.account_store import AccountStore
from pojun.games.genshin_theater.live_session import LiveTheaterSession, LiveSessionConfig
from pojun.games.genshin_theater.rotation_memory import RotationMemory

UID = "100111222"


def example():
    return dict(format="GOOD", version=3, source="private", characters=[
        dict(key="Furina",level=90,constellation=2,talent=dict(skill=10,burst=8)),
        dict(key="Mavuika",level=90,constellation=1)],
        weapons=[dict(key="Sword",level=80,refinement=2,location="Furina")],
        artifacts=[dict(setKey="A",slotKey="flower",mainStatKey="hp",rarity=5,level=20,location="Furina")])


def test_hub_real_entry_no_game(tmp_path,monkeypatch):
    monkeypatch.setattr(inv,"scanner_available",lambda: True)
    monkeypatch.setattr(inv.windows,"_game_window",lambda:(15,30))
    monkeypatch.setattr(inv.windows,"_trusted_pid",lambda _:30)
    monkeypatch.setattr(inv.HubInventory,"_identity",lambda *_:UID)
    monkeypatch.setattr("pojun.importers.local_good.search_dirs",lambda data:[data,data/"imports"])
    started, finish = threading.Event(), threading.Event()
    def fake_scan(data, cancelled):
        started.set()
        assert finish.wait(3)
        folder = data/"scan_jobs"/"job-synthetic"
        folder.mkdir(parents=True)
        path = folder/"good_export_example.json"
        path.write_text(json.dumps(example()))
        return path
    monkeypatch.setattr(inv,"run_scan",fake_scan)
    server=HubApiServer(config_path=tmp_path/"config.json",db_path=tmp_path/"accounts.db")
    server.backend.inventory.admin=lambda:True
    assert not server.backend.store.get_active_uid()
    server.start_background()
    def api(route, **data):
        req=urllib.request.Request(server.url+"api/"+route,
            data=json.dumps(data).encode() if route!="state" else None,
            headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=5) as r:
            return json.load(r)
    try:
        assert api("state")["inventory_scan"]["enabled"] is False
        assert not api("account/inventory-settings",enabled="true")["ok"]
        assert api("account/inventory-settings",enabled=True)["inventory_scan"]["enabled"]
        assert api("account/scan-inventory")["ok"] and started.wait(2)
        assert not api("account/scan-inventory")["ok"]
        assert not api("overlay/start")["ok"]
        worker=server.backend.inventory._thread
        finish.set()
        worker.join(5)
        state=api("state")
        assert state["inventory_scan"]["status"]=="complete"
        assert state["accounts"]["active_uid"]==UID
        assert state["account_sync"]["counts"]==dict(characters=2,weapons=1,artifacts=1)
        assert len(list((tmp_path/"imports"/UID).glob("*.json")))==1
    finally:
        finish.set()
        server.close()


def test_post_scan_uid_change_never_promotes_file(tmp_path,monkeypatch):
    store=AccountStore(tmp_path/"accounts.db")
    s=inv.HubInventory(store,lambda:"",lambda:True)
    monkeypatch.setattr(inv,"scanner_available",lambda:True)
    monkeypatch.setattr(inv.windows,"_game_window",lambda:(1,2))
    monkeypatch.setattr(inv.windows,"_trusted_pid",lambda _:2)
    monkeypatch.setattr(inv,"run_scan",Mock(return_value=tmp_path/"foreign.json"))
    promote=Mock()
    monkeypatch.setattr(inv,"import_scan",promote)
    s._identity=Mock(side_effect=[UID,"100111223"])
    s.configure(True)
    s.after_login(UID,1,2,dict(counts=dict(characters=1,weapons=1,artifacts=1)))
    assert s._attempt is None
    s.after_login(UID,1,2,dict(counts={}))
    if worker:=s._thread:
        worker.join(2)
    assert s.status()["status"]=="error"
    promote.assert_not_called()
    s.after_login(UID,1,2,dict(counts={}))
    inv.run_scan.assert_called_once()


def test_ocr_to_gateway_and_combat_plan(tmp_path,monkeypatch):
    store=AccountStore(tmp_path/"accounts.db")
    store.import_selected_good(UID,example())
    squad=["芙宁娜","甲","乙","丙"]
    cards={n:dict(name=n,vigor=2,level=90) for n in squad+["玛薇卡"]}
    cards["玛薇卡"]["trial"]=True
    session=LiveTheaterSession(store=store, config=LiveSessionConfig(uid=UID,blocking_analysis=True),
        analyst=SimpleNamespace(model="sample"))
    session.diagnostics.directory=tmp_path
    session.rotation_memory=RotationMemory(tmp_path/"cache.json")
    session._last_screen_type="battle_team"
    session._theater_until=time.monotonic()*1000+10000
    session._battle_context=dict(act=2,enemies=["训练目标"],star_seconds=85)
    sent=[]
    def gateway(analyst,prompt,data,*args,**kwargs):
        sent.append(data)
        if "available" in data:
            return dict(team=squad,primary="丙",strategy="先挂水再输出",reason="测试")
        return dict(guide=["起手","输出","应变"],blocks=[["芙宁娜","E"],["甲","Q"],["乙","待命"],["丙","普攻@2"]])
    monkeypatch.setattr(online,"_ask_json",gateway)
    monkeypatch.setattr(online,"_review_rotation",lambda *_:{})
    try:
        evidence=session._read_builds(cards,battle=True)
        assert evidence["builds"]["芙宁娜"]["武器"]["等级"]==80
        cards["玛薇卡"].pop("trial")
        assert evidence==session._read_builds(cards,battle=True)
        facts=dict(session._battle_context,available=cards,**evidence)
        session._online.submit("配队",facts,squad,"",dict(battle=facts))
        deadline=time.monotonic()+4
        while not session._coach.has_rotation(squad) and time.monotonic()<deadline:
            time.sleep(.01)
        assert session._coach.has_rotation(squad),session._rotation_error
        assert len(sent)==2 and set(sent[0]["builds"])=={"芙宁娜"}
        ctx=sent[1]["context"]
        assert ctx["team_plan"]["primary"]=="丙" and ctx["team_plan"]["strategy"]=="先挂水再输出"
        assert ctx["builds"]==sent[0]["builds"] and UID not in json.dumps(sent)
        session._online.submit("配队",facts,squad,"",dict(battle=facts))
        session._ensure_rotation(dict(enumerate(reversed(squad),1)),time.monotonic()*1000)
        assert len(sent)==2
        assert "team_plan" not in session._rotation_context(["丁","甲","乙","丙"],0)
        assert not online._same_battle(facts,dict(facts,builds={}))
        store.import_selected_good(UID,dict(example(),weapons=[dict(key="Sword",level=90,location="Furina")]))
        session._read_builds(cards,battle=True)
        assert not session._coach.has_rotation(squad)
    finally:
        session.close_diagnostics()


def test_standby_primary_cannot_reach_executor(monkeypatch):
    team=list("甲乙丙丁")
    monkeypatch.setattr(online,"_ask_json",lambda *a,**k: dict(blocks=[
        ["甲","E"],["乙","Q"],["丙","待命"],["丁","待命"]]))
    with pytest.raises(ValueError,match="主输出"):
        online.ask_rotation(SimpleNamespace(),team,dict(team_plan=dict(primary="丁")))


def test_late_enemy_rechecks_plan_without_losing_stage_objective():
    s = SimpleNamespace(_battle_context=dict(act=3,enemies=["甲",""],star_seconds=85,objective="守护"),
                        _rotation_for=tuple("甲乙丙丁"),_coach=Mock())
    LiveTheaterSession._update_encounter(s,dict(act=3,enemies=["甲","火史莱姆"]))
    assert s._battle_context==dict(act=3,enemies=["甲","火史莱姆"],star_seconds=85,objective="守护")
    assert not s._rotation_for


def test_pause_restores_only_unambiguous_evidence(tmp_path):
    base=dict(act=2,enemies=["目标"])
    team=list("甲乙丙丁")
    memory=RotationMemory(tmp_path/"cache.json",parent=42)
    record=dict(parent=42,scope=base,team=team)
    keys=[name+" E" for name in team]
    scope=dict(base,team_plan=dict(primary="乙"),builds={"乙":{"等级":80}})
    memory.remember("example",scope,team,keys)
    assert memory.lookup("example",base,team) is None
    assert memory.reload_candidate(record,"example")== (scope,team,keys)
    memory.remember("example",dict(scope,builds={"乙":{"等级":90}}),team,keys)
    assert not memory.reload_candidate(record,"example")


def test_actual_battle_screen_to_team_request(tmp_path,monkeypatch):
    from pathlib import Path
    from PIL import Image
    source=Path(__file__).resolve().parents[1]/"data/field_tests/20261229/battle-team.png"
    if not source.is_file():
        pytest.skip("requires local replay")
    pytest.importorskip("rapidocr_onnxruntime")
    store=AccountStore(tmp_path/"accounts.db")
    store.import_selected_good(UID,example())
    session=LiveTheaterSession(store=store,config=LiveSessionConfig(uid=UID,blocking_analysis=True),
        analyst=SimpleNamespace(model="example"))
    session.diagnostics.directory=tmp_path
    session._runtime_log_path=tmp_path/"test.log"
    captured=[]
    def gateway(analyst,prompt,data,*args,**kwargs):
        captured.append(data)
        raise TimeoutError
    monkeypatch.setattr(online,"_ask_json",gateway)
    try:
        with Image.open(source) as image:
            session._menu_screen_worker(image.convert("RGB"))
        for worker in list(session._online.running):
            worker.join(5)
        assert len(captured)==1
        facts=captured[0]
        assert facts["act"]==1 and facts["star_seconds"]==85 and len(facts["available"])==8
        assert facts["enemies"]==["冰结镜映体"] and facts["blessing_level"]==8
        assert facts["guest_roles"]=={"叶洛亚":"试用"}
        assert facts["builds"]["芙宁娜"]["武器"]["等级"]==80
        assert UID not in json.dumps(facts)
    finally:
        session.close_diagnostics()
