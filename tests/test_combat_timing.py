"""Replays of observed input/HUD timings. All clocks and key sinks are local fakes."""
from unittest.mock import Mock
import pytest
from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.auto_battle import AutoBattle

PARTY = {1:"玛薇卡", 2:"芙宁娜", 3:"班尼特", 4:"希诺宁"}


def setup(*steps):
    c = CombatCoach(online_only=True)
    assert c.set_online_rotation(list(PARTY.values()), list(steps))
    return c


def frame(c, ms, slot=3, e=False, q=False, **checks):
    hud = HudSnapshot("test", "combat", active_slot=slot, skill_ready=e, burst_ready=q,
                      extra={"checks":dict({"settling":False,"q_cd":False,"e_cd":False}, **checks)})
    return c.update(hud, PARTY, ms, remaining_s=51)


def skill_start():
    c = setup("班尼特 EQ","玛薇卡 Q","玛薇卡 重击@6.5","芙宁娜 E")
    assert frame(c, 0, e=True)["automation"]["action"] == "E"
    assert c.acknowledge_action(3,"E",0)
    frame(c, 430, e_cd=True)
    assert frame(c, 548, e_cd=True)["confirmed"]["action"] == "E"
    return c


def test_energy_probe_sees_late_burst_and_does_not_assume_a_hit():
    c = skill_start()
    for ms in (661,764,879,999):
        assert not frame(c, ms, e_cd=True)["automation"]
    ready = frame(c, 1060, e_cd=True, q=True)
    assert ready["automation"]["action"] == "Q"
    assert ready["decisions"][0]["decision"] == "Q已亮"
    assert "confirmed" not in ready


@pytest.mark.parametrize("cd,end", [(False,1420),(True,800)])
def test_energy_probe_expires_or_ends_on_visible_cooldown(cd,end):
    c = skill_start()
    frame(c, 663, e_cd=True, q_cd=cd)
    result = frame(c, end, e_cd=True, q_cd=cd)
    assert result["automation"]["action"] == "切人"
    assert "未发键" in result["adjustment"]


def test_background_burst_cooldown_skips_its_charge_only():
    c = setup("玛薇卡 Q","玛薇卡 重击@6.5","芙宁娜 E")
    frame(c, 0)
    c._cooldown_until["玛薇卡","Q"] = 5860
    result = frame(c, 100)
    assert result["automation"]["slot"] == 2
    assert result["decisions"][0]["cooldown_ms"] == 5760


def test_no_burst_no_stance_attack_but_other_characters_keep_independent_attacks():
    for actor, slot, expected in (("玛薇卡",1,"切人"),("班尼特",3,"重击")):
        c = setup(actor+" Q",actor+" 重击@6.5","芙宁娜 E")
        for t in (0,110,220):
            result = frame(c,t,slot)
        assert result["automation"]["action"] == expected


def test_short_hud_gap_recovers_only_remaining_hold_on_confirmed_stance():
    c = setup("玛薇卡 Q","玛薇卡 重击@6.5","芙宁娜 E")
    frame(c,0,1,q=True)
    c.acknowledge_action(1,"Q",0)
    frame(c,2100,1,q_cd=True)
    now = 2.3
    backend = Mock()
    backend.ready.return_value = True
    backend.manual_action.return_value = ""
    a = AutoBattle(backend,c,Mock(),lambda:now)
    def drive(t):
        nonlocal now
        now = t
        result = frame(c,t*1000,1,q_cd=True)
        a.frame(PARTY,1,result.get("automation"),t*1000,True,result.get("in_progress"))
        a.tick()
        return result
    drive(2.30)
    a.tick(toggle=True)
    drive(2.41)
    drive(2.52)
    assert a.hold == "LMB"
    now = 2.739
    a.lost(animation=True)
    assert not a.hold
    assert drive(3.63)["automation"]["duration"] == pytest.approx(5.39)
    drive(3.74)
    drive(3.85)
    assert a.hold == "LMB" and a.until == pytest.approx(9.02)
    now = 4
    a.lost(animation=True)
    assert drive(4.31)["automation"]["action"] == "切人"
    assert backend.down.call_count == 2


def test_verified_skill_chain_does_not_spend_an_extra_frame():
    now = 0.
    backend = Mock()
    backend.manual_action.return_value = ""
    backend.ready.return_value = True
    a = AutoBattle(backend, Mock(), Mock(), lambda:now)
    def offer(key, i):
        a.frame(PARTY,3,dict(slot=3,action=key,cycle=1,step=i,duration=0),now*1000,True)
    offer("E",1)
    a.tick(toggle=True)
    offer("E",1)
    backend.down.assert_not_called()
    now = .051
    offer("E",1)
    now = .13
    a.tick()
    now = .23
    a.frame(PARTY,3,None,230,True)
    now = .33
    offer("Q",2)
    assert [c.args[0] for c in backend.down.call_args_list] == ["E","Q"]
    assert a.diag.emit.call_args.kwargs["offer_to_down_ms"] == 0


def test_first_setup_not_mistaken_for_failed_rotation_or_lost_boss_damage():
    from pojun.games.genshin_theater.combat_director import CombatDirector
    d = CombatDirector(Mock(),Mock(),Mock())
    for i in range(10):
        d.report.observe(i*1000,3,{"confirmed":dict(actor="甲",action="E")},
                         dict(age_ms=0,compared_count=1,drop_pp=0,boss_percent=100),("甲","E",i*1000))
    assert d.report.needs_review(9000)
    d._cycle = 1
    d._review(Mock(),tuple(PARTY.values()),dict(act=3),9000,66)
    assert not d._attempted
    d.report.observe(11000,1,{},dict(age_ms=0,compared_count=0,drop_pp=None,boss_percent=74),None)
    assert not d.report.needs_review(11000)
    assert d.report.summary(11000)["boss_last_percent"] == 74


def test_capture_cadence_tracks_automation_only_in_combat():
    from pojun.games.genshin_theater.runtime_engine import AsyncOverlayRuntime
    session = Mock()
    r = AsyncOverlayRuntime(grabber=Mock(),session=session)
    session.auto.requested = True
    assert r._next_interval(0) == .1
    r._combat_until = 10
    assert r._next_interval(2) == .05
    session.auto.requested = False
    assert r._next_interval(2) == .1


def test_rejected_tap_retries_once_only_with_continuous_ready_evidence():
    c = setup("班尼特 Q","芙宁娜 E")
    backend = Mock()
    backend.manual_action.return_value = ""
    backend.ready.return_value = True
    now = 0.
    a = AutoBattle(backend,c,Mock(),lambda:now)
    for ms in (0,50,100,203,321,429,531,653,783,890,990,1090,1200,1300,1400):
        now = ms/1000
        result = frame(c,ms,q=True,e_cd=True)
        a.frame(PARTY,3,result.get("automation"),ms,True)
        a.tick(toggle=ms==0)
        assert backend.down.call_count == (0 if ms < 100 else 1 if ms < 653 else 2)
        assert "confirmed" not in result


def test_fading_burst_must_not_trigger_early_retry():
    c = setup("班尼特 Q","芙宁娜 E")
    frame(c,0,q=True)
    c.acknowledge_action(3,"Q",0)
    for ms in (100,200,300,400,500,600,700):
        assert not frame(c,ms,q=ms<500,q_cd=ms>=700)["automation"]
    assert frame(c,810,q_cd=True)["confirmed"]["action"]=="Q"


def test_buffered_frames_before_key_or_out_of_order_never_reach_coach():
    from pojun.games.genshin_theater.runtime_engine import AsyncOverlayRuntime
    session = Mock()
    session.auto.enabled = True
    session.auto.last_action = ("甲", "Q", 1010)
    runtime = AsyncOverlayRuntime(grabber=Mock(), session=session)
    assert not runtime._accept_frame(1.0, 1.02)
    assert not runtime._accept_frame(1.01, 1.02)
    assert runtime._accept_frame(1.02, 1.03)
    assert not runtime._accept_frame(1.02, 1.04)
    assert not runtime._accept_frame(1.015, 1.04)
    assert not runtime._accept_frame(1.10, 1.5)
    assert not runtime._accept_frame(1.51, 1.5)
    assert runtime._accept_frame(1.49, 1.5)
    assert [c.kwargs["reason"] for c in session.diagnostics.emit.call_args_list] == [
        "before_action", "before_action", "out_of_order", "out_of_order", "expired", "invalid_time"]


def test_live_loop_propagates_wgc_time_and_drops_pre_action_capture():
    from types import SimpleNamespace
    from PIL import Image
    from time import monotonic
    from pojun.games.genshin_theater.runtime_engine import AsyncOverlayRuntime
    from pojun.core.capture import CaptureMetrics
    from pojun.core.window_stream import WindowStream
    import threading
    source = object.__new__(WindowStream)
    source._ready = threading.Event()
    source.closed = False
    # Fake the callback at the WGC boundary, without a desktop or input device.
    raw = SimpleNamespace(tobytes=lambda: bytes([40, 50, 60, 255])*16)
    source._receive(SimpleNamespace(frame_buffer=raw,width=4,height=4),None)
    frame = source.take(4,4)
    assert isinstance(frame,Image.Image)
    stamp = source.captured_at
    assert 0 <= monotonic()-stamp < .25
    session = Mock()
    session.auto.enabled = True
    session.auto.last_action = ("甲","E",round((stamp-.03)*1000))
    session.step.return_value = None
    runtime = AsyncOverlayRuntime(grabber=Mock(),session=session)
    stamps = iter([stamp-.06, stamp])
    def grab():
        ts = next(stamps)
        if ts == stamp:
            runtime._stop_event.set()
        return frame,CaptureMetrics("wgc_hwnd",4,4,"test",0,captured_at=ts)
    runtime.grabber.grab.side_effect = grab
    runtime.grabber.last_status = ""
    runtime._loop()
    session.step.assert_called_once_with(frame,now_ms=stamp*1000)
    assert runtime.frames_processed == 1
