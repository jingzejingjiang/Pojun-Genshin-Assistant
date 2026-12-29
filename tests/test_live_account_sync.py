import json
from unittest.mock import patch

from PIL import Image
from pojun.games.genshin_theater import account_sync as sync
from pojun.games.genshin_theater.account_store import AccountStore
from pojun.games.genshin_theater.live_session import LiveSessionConfig, LiveTheaterSession
from pojun.games.genshin_theater import live_session

A, B = "100111222", "100222333"


def test_requires_uid_literal_not_just_numbers(monkeypatch):
    tile = Image.new("RGB",(220,22))
    for text, expected in [(A,""),("UID: " + A,A),("UID"+A+"01",""),("UID?", "")]:
        monkeypatch.setattr(sync, "_recognize", lambda _, strips: {strips[0]: text})
        assert sync.read_watermark(tile) == expected


def test_binding_twice_switches_cleanly_and_imports_once(tmp_path, monkeypatch):
    store = AccountStore(tmp_path / "accounts.db")
    store.set_active_uid(A)
    (tmp_path / "GOOD.json").write_text(json.dumps(dict(uid=B,characters=[dict(key="Alpha",level=80)])))
    monkeypatch.setattr("pojun.importers.local_good.search_dirs",lambda _: [tmp_path])
    session = LiveTheaterSession(config=LiveSessionConfig(
        auto_discover_good=True, blocking_analysis=True),store=store)
    session.diagnostics.directory = tmp_path
    frame = Image.new("RGB",(1280,720))
    with patch.object(live_session, "read_watermark", side_effect=[A,"",B,B,B,A,A]):
        for i in range(3):
            assert not session.ensure_account(frame,i*6000)
        assert session.ensure_account(frame,18000)==B
        assert sync.get_account_sync(store)["counts"]["characters"]==1
        assert [char.key for char in store.get_account(B).characters]==["Alpha"]
        with patch.object(store, "auto_import_good", side_effect=AssertionError):
            assert session.ensure_account(frame,24000)==B
        session._planning_roster=[dict(name="Trial")]
        assert session.ensure_account(frame,30000)==B
        assert session.ensure_account(frame,36000)==A
        assert not session._planning_roster and not store.get_account(A)
        assert sync.get_account_sync(store)["status"]=="uid_mismatch"


def test_sightings_are_separate_not_owned(tmp_path):
    store = AccountStore(tmp_path / "accounts.db")
    store.set_active_uid(A)
    sync.remember_seen(store,A,"s",{"Trial":{"level":90}})
    sync.remember_seen(store,A,"s",{"Trial":{}, "Guest":{"vigor":1}})
    assert sync.observations(store,A)=={"Trial":{"level":90},"Guest":{}}
    assert sync.get_account_sync(store)["observed_count"]==2
    assert store.get_account(A) is None
    store.set_active_uid(B)
    sync.remember_seen(store,A,"s",{"Other":{}})
    assert len(sync.observations(store,A))==2
    assert not sync.get_account_sync(store)["observed_count"]
    sync.remember_seen(store,B,"s",{"New":{}})
    sync.remember_seen(store,B,"s",{"Next":{}},new_run=True)
    assert sync.observations(store,B)=={"Next":{}}


def test_late_export_after_login_without_restarting_or_reimporting(tmp_path, monkeypatch):
    # Use the same directory name as production. Parent test names can contain
    # "login", which the discovery filter deliberately excludes.
    tmp_path = tmp_path / "data"
    tmp_path.mkdir()
    store = AccountStore(tmp_path/"accounts.db")
    monkeypatch.setattr("pojun.importers.local_good.search_dirs",lambda _: [tmp_path,tmp_path/"imports"])
    session = LiveTheaterSession(config=LiveSessionConfig(auto_discover_good=True,blocking_analysis=True),
                                 store=store)
    session.diagnostics.directory = tmp_path
    frame = Image.new("RGB",(1280,720))
    monkeypatch.setattr(live_session,"read_watermark",lambda _: A)
    try:
        session.ensure_account(frame,0)
        session.ensure_account(frame,6000)
        assert sync.get_account_sync(store)["status"]=="not_found"
        folder = tmp_path/"imports"/A
        folder.mkdir(parents=True)
        file = folder/"scan.json"
        file.write_text("{",encoding="utf8")
        session.ensure_account(frame,12000)
        assert sync.get_account_sync(store)["status"]=="invalid"
        file.write_text(json.dumps(dict(format="GOOD",version=3,
            characters=[dict(key="TestActor",level=88)],weapons=[dict(key="TestSword",level=70)])))
        session.ensure_account(frame,18000)
        assert sync.get_account_sync(store)["counts"]==dict(characters=1,weapons=1,artifacts=0)
        assert "TestActor" in session.progress.vigor_map
        with patch.object(store,"auto_import_good",side_effect=AssertionError):
            session.ensure_account(frame,24000)
        file.write_text(json.dumps(dict(uid=B,characters=[dict(key="Wrong",level=90)])))
        session.ensure_account(frame,30000)
        assert sync.get_account_sync(store)["status"]=="uid_mismatch"
        assert [c.key for c in store.get_account(A).characters]==["TestActor"]
    finally:
        session.close_diagnostics()


def test_fixed_uid_receives_late_export_without_watermark(tmp_path,monkeypatch):
    store = AccountStore(tmp_path/"accounts.db")
    monkeypatch.setattr("pojun.importers.local_good.search_dirs",lambda _: [tmp_path])
    session = LiveTheaterSession(config=LiveSessionConfig(uid=A,auto_discover_good=True,
                                 blocking_analysis=True),store=store)
    try:
        (tmp_path/"GOOD.json").write_text(json.dumps(dict(uid=A,characters=[dict(key="Alpha",level=88)])))
        with patch.object(live_session,"watermark",side_effect=AssertionError):
            session.ensure_account(None,6000)
        assert [c.key for c in store.get_account(A).characters]==["Alpha"]
    finally:
        session.close_diagnostics()


def test_live_telemetry_writes_health_off_thread(tmp_path):
    from pojun.core.plugin import HudSnapshot
    from pojun.games.genshin_theater.live_diagnostics import LiveDiagnostics
    from pojun.games.genshin_theater import combat_telemetry
    session = LiveTheaterSession(store=AccountStore(tmp_path / "accounts.db"))
    session.diagnostics = LiveDiagnostics(tmp_path)
    session.diagnostics.async_writes()
    snap = HudSnapshot("test", "combat", active_slot=2, skill_ready=True)
    with patch.object(combat_telemetry, "collect", return_value=dict(
            active_slot=2, active_hp=15000, active_hp_max=22000,
            boss_hp_percent=16, party_hp_percent=[51,68,97,None])) as collect:
        session._sample_combat(Image.new("RGB",(1280,720)),snap,{2:"乙"},{"active":1},0,"")
        session.close_diagnostics()
    assert collect.call_args.kwargs["read_numbers"]
    record=json.loads((tmp_path/"latest.json").read_text(encoding="utf8"))
    assert record["active_name"]=="乙" and record["active_hp"]==15000
    assert record["boss_hp_percent"]==16 and record["party_hp_percent"][3] is None
