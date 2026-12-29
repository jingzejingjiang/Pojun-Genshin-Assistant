"""No real game, OCR scanner, or user database. Exercise the live handoff in isolation."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pojun import overlay_inventory as oi
from pojun.games.genshin_theater.account_store import AccountStore
from pojun.games.genshin_theater.account_sync import save_sync_result
from pojun.importers import local_good

UID = "111222333"


def payload():
    return dict(format="GOOD", version=3, source="GGScannerOCR",
                characters=[dict(key="Furina", level=90, ascension=6, constellation=0)],
                weapons=[dict(key="FavoniusSword", level=90, ascension=6, refinement=1, location="Furina")],
                artifacts=[dict(setKey="NoblesseOblige", rarity=5, level=20, location="Furina",
                                slotKey=s, mainStatKey=m, substats=[dict(key="critDMG_", value=7.8)])
                           for s, m in zip(("flower", "plume", "sands", "goblet", "circlet"),
                                          ("hp", "atk", "enerRech_", "hp_", "critRate_"))])


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    a = SimpleNamespace(t=1., safe=True, foreground=True, read=UID, pid=22)
    store = AccountStore(tmp_path / "accounts.db")
    store.set_state(oi.inv._SETTING,"1")
    store.set_active_uid(UID)
    a.s = SimpleNamespace(store=store, _world_active=True, _world_engaged=False, _uid=UID, _uid_in_flight=False,
                          auto=Mock(enabled=False,requested=False), diagnostics=Mock(), _init_missing_vigor_entries=Mock())
    a.flow = Mock(target=())
    a.h = oi.OverlayInventory(a.s, a.flow, lambda:11, lambda:True, lambda:a.t)
    a.poll = lambda **kw: a.h.handle_input(**dict(dict(toggle=False,select=False,visible=True,
                                                       cancel=False,emergency=False), **kw))
    a.poll()
    a.flow.handle_input.reset_mock()
    def step(dt=.3):
        a.t += dt
        return a.h.observe(None, a.t)
    a.step = step
    monkeypatch.setattr(oi, "_protect_children", Mock())
    monkeypatch.setattr(oi, "_world_shortcuts", lambda _:a.safe)
    monkeypatch.setattr(oi.inv, "_check_scene", Mock())
    monkeypatch.setattr(oi.inv, "_in_foreground", lambda _:a.foreground)
    monkeypatch.setattr(oi.inv.windows, "_trusted_pid", lambda _:a.pid)
    monkeypatch.setattr(oi.inv.windows, "_game_window", lambda :(11,a.pid))
    monkeypatch.setattr(oi.inv, "read_uid", lambda _:a.read)
    monkeypatch.setattr(oi.inv, "scanner_available", lambda:True)
    monkeypatch.setattr(oi.inv.HubInventory, "_identity", lambda *_:a.read)
    monkeypatch.setattr(local_good,"search_dirs",lambda base:[base / "imports"])
    def scan(base, cancelled, still_active, progress=None):
        assert still_active() and not cancelled.is_set()
        job = base / "scan_jobs" / "job-test"
        job.mkdir(parents=True)
        path = job / "good_export_example.json"
        path.write_text(json.dumps(payload()), encoding="utf8")
        return path
    a.scan=Mock(side_effect=scan)
    monkeypatch.setattr(oi.inv, "run_scan", a.scan)
    return a


def arm(a):
    assert a.step() is None
    assert "5 秒" in a.step(.6).summary
    assert a.h.login == (UID,11,22)


def failed_scan(a):
    for _ in range(17):
        a.step()
    if thread := a.h.worker._thread:
        thread.join(5)
    return a.step()


def test_ocr_failure_returns_to_safe_world_once(ctx):
    a = ctx
    a.scan.side_effect = oi.inv.ScanReadError("天赋漏读")
    arm(a)
    assert "回到安全大世界" in failed_scan(a).summary
    a.s._world_active = False
    idle = oi.LiveStep(False, "planning", "")
    for _ in range(30):
        assert a.step(.6) is None
    assert "天赋漏读" in a.h.result_notice(idle, a.t).summary
    assert a.scan.call_count == 1
    a.s._world_active = True
    arm(a)
    assert "重试" not in failed_scan(a).summary
    for _ in range(30):
        assert a.step(.6) is None
    assert a.scan.call_count == 2
    assert not (a.s.store.db_path.parent/"imports").exists()


@pytest.mark.parametrize("issue", ["manual", "pid", "combat", "uid", "invalid"])
def test_no_automatic_retry_after_cancellation_or_changed_context(ctx, issue):
    a = ctx
    a.scan.side_effect = ValueError("校验失败") if issue=="invalid" else oi.inv.ScanReadError("漏读")
    arm(a)
    failed_scan(a)
    if issue=="manual": a.poll(emergency=True)
    if issue=="pid": a.pid=77
    if issue=="combat": a.s._world_engaged=True
    if issue=="uid": a.s._uid="111222444"
    a.step(6)
    a.pid, a.s._uid, a.s._world_engaged = 22, UID, False
    for _ in range(20):
        a.step(.6)
    assert not a.h.pending_retry
    assert a.scan.call_count == 1


@pytest.mark.parametrize("issue", ["notworld","f8","party","uid","foreground","combat","off","identity","clock"])
def test_never_arm_when_ineligible(ctx,issue):
    a=ctx
    if issue=="notworld": a.safe=False
    if issue=="f8": a.s.auto.requested=True
    if issue=="party": a.flow.target=("甲",)
    if issue=="uid": a.read="111222444"
    if issue=="foreground": a.foreground=False
    if issue=="combat": oi.inv._check_scene.side_effect=ValueError("敌人")
    if issue=="off": a.s.store.set_state(oi.inv._SETTING,"0")
    if issue=="identity": a.pid=0
    for _ in range(4):
        assert a.step(2 if issue=="clock" else .6) is None
    assert not a.h.login
    a.scan.assert_not_called()


@pytest.mark.parametrize("issue",["focus","f8","esc","f12","hidden","enemy","disable","uid","pid","close","loss"])
def test_cancel_is_latched_and_consumes_shortcut(ctx,issue):
    a=ctx
    arm(a)
    if issue=="focus": a.foreground=False
    if issue=="f8": assert a.poll(toggle=True)
    if issue=="esc": assert a.poll(cancel=True)
    if issue=="f12": assert a.poll(emergency=True)
    if issue=="hidden": assert a.poll(visible=False)
    if issue=="enemy": a.safe=False
    if issue=="disable": a.s.store.set_state(oi.inv._SETTING,"0")
    if issue=="uid": a.read="111222444"
    if issue=="pid": a.pid=77
    if issue=="close": a.h.close()
    assert "取消" in a.step(1. if issue=="loss" else .6).summary
    a.safe=a.foreground=True
    a.pid=22
    a.read=UID
    for _ in range(15):
        a.step(.6)
    assert not a.h.login
    a.scan.assert_not_called()
    a.flow.handle_input.assert_not_called()


def test_real_good_follows_countdown_and_scan_then_readback(ctx):
    a=ctx
    arm(a)
    for _ in range(17):
        assert a.poll()
        a.step()
    if t := a.h.worker._thread:
        t.join(5)
    assert "已导入" in a.step().summary
    assert not a.h.login
    assert oi.get_account_sync(a.s.store)["counts"]["weapons"] == 1
    assert oi.inv.equipped_coverage(a.s.store,UID)=={"eligible":1,"equipped":1}
    assert len(list((a.s.store.db_path.parent/"imports"/UID).glob("GOOD_scan_*.json"))) == 1
    a.scan.assert_called_once()
    a.flow.handle_input.assert_not_called()
    a.s._init_missing_vigor_entries.assert_called_once_with(UID)


@pytest.mark.parametrize("stop", [{"visible":False}, {"emergency":True}, {"right_button":True}])
def test_scanner_esc_ignored_while_real_stop_cancels(ctx,stop):
    a=ctx
    arm(a)
    a.h.worker.start=Mock(return_value={"ok":True})
    a.h.worker.status=Mock(return_value=dict(running=True, message="扫描中"))
    for _ in range(17):
        a.step()
    assert a.poll(cancel=True) and not a.h.cancelled
    assert "右键" in a.step().automation_status
    assert a.poll(**stop) and a.h.cancelled
    assert a.h.worker._closed.is_set()
    a.flow.handle_input.assert_not_called()


def test_live_session_reaches_world_with_f8_off(ctx,tmp_path):
    from pojun.games.genshin_theater import live_session
    from PIL import Image, ImageDraw
    a=ctx
    frame = Image.new("RGB",(2560,1440),"#7dabbe")
    for x in (80,2470,2360,2250,2140,2030):
        ImageDraw.Draw(frame).rectangle((x-22,46,x+22,86),fill="white")
    s=live_session.LiveTheaterSession(store=a.s.store, analyst=SimpleNamespace(model="offline-test"))
    s.diagnostics.directory=tmp_path
    s.ensure_account=Mock()
    s._sample_combat=Mock()
    s._party_reader.submit=Mock()
    s.auto=a.s.auto
    s.adapter.analyze_hud=Mock(return_value=SimpleNamespace(scene="combat",active_slot=1,
        skill_ready=True,burst_ready=False,burst_ready_slots=(),extra={}))
    try:
        assert not s._world_active and not s.auto.requested
        assert s.step(frame).stage_label=="日常"
        assert s._world_active and not s._world_engaged
        a.h.s=s
        arm(a)
    finally:
        s.close_diagnostics()


@pytest.mark.parametrize("mode",["1","each_login"])
def test_equipped_only_refreshes_on_opt_in(ctx,mode):
    a=ctx
    a.s.store.set_state(oi.inv._SETTING,mode)
    counts,_=a.s.store.import_selected_good(UID,payload())
    save_sync_result(a.s.store,UID,dict(status="imported",counts=counts))
    a.step()
    a.step(.6)
    assert bool(a.h.login)==(mode=="each_login")


def test_complete_database_does_not_scan_even_if_login_summary_is_missing(ctx):
    a=ctx
    a.s.store.import_selected_good(UID,payload())
    assert oi.get_account_sync(a.s.store)["status"] == "waiting"
    a.step()
    a.step(.6)
    assert a.h.login is None
