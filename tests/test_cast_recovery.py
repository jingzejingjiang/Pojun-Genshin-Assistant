"""Replay input acknowledgements, visual failures, camera pans and transient effects."""
from PIL import Image, ImageDraw
import numpy as np
import pytest
from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.target_locator import TargetDiscovery


def start(name, steps, icon=None):
    team = [name,"瓦雷莎","沃雅妮莎","宵宫"]
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(team, [name+" "+v for v in steps]+["瓦雷莎 E","沃雅妮莎 E","宵宫 E"])
    def cue(now, e=True, q=True, **kwargs):
        checks = {"e_cd":False, "q_cd":False, **kwargs}
        shot=HudSnapshot("test","combat",active_slot=1,skill_ready=e,burst_ready=q,extra={"checks":checks})
        return coach.update(shot,dict(enumerate(team,1)),now,remaining_s=70,skill_icon=icon)
    assert cue(0)["automation"]["action"] == steps[0]
    assert coach.acknowledge_action(1,steps[0],0)
    return coach,cue


def test_unchanged_visible_on_hit_icon_does_not_unlock_taps():
    icon=Image.new("L",(72,72),60)
    ImageDraw.Draw(icon).rectangle((20,11,36,65),fill=255)
    coach, cue = start("希诺宁", ["E","普攻x2"], icon)
    events=[]
    for ms in range(100,1201,100):
        result=cue(ms)
        events.extend(result.get("cast_events",[]))
        cmd=result.get("automation") or {}
        assert cmd.get("action") != "普攻" and not result.get("confirmed")
        if cmd.get("action") == "E":
            assert cmd["retry_ready"] and coach.acknowledge_action(1,"E",ms)
    assert [x["state"] for x in events]==["pressed","retry","pressed","unconfirmed"]
    assert cmd["slot"]==2 and not coach.cooldowns(1200)
    assert any(d.get("next_actor") == "瓦雷莎" for d in result["decisions"])


def test_delayed_icon_receipt_beats_unconfirmed_at_timeout():
    coach,cue=start("班尼特",["E","普攻@2"])
    for ms in range(100,1200,100):
        assert not cue(ms,e=False,e_cd=False).get("confirmed")
    assert not cue(1200,e=False,e_cd=True).get("confirmed")
    result=cue(1300,e=False,e_cd=True)
    assert result["confirmed"]["reason"]=="冷却反馈"
    assert result["automation"]["action"]=="普攻"


def test_no_blind_reissue_on_gap_and_continuously_lit_q():
    _,cue=start("玛薇卡",["Q","重击@4"])
    r=cue(1700)
    assert not r.get("confirmed")
    assert r["automation"]["action"]=="切人"
    assert r["cast_events"][-1]["state"]=="unconfirmed"


def test_late_cooldown_confirms_cast_not_hit():
    coach,cue=start("希诺宁",["E","普攻x2"])
    for t in (100,200,300):
        r=cue(t)
    assert r["cast_events"][-1]["state"]=="pending_effect"
    assert not r.get("confirmed")
    assert coach.acknowledge_action(1,"普攻",300)
    cue(400,e=False,e_cd=True)
    r=cue(500,e=False,e_cd=True)
    assert r["confirmed"]["action"]=="E"
    assert r["cast_events"][-1]["hit"] is None
    assert not cue(600,e=False,e_cd=True).get("confirmed")


def test_unknown_effect_expires_after_planned_taps():
    coach,cue=start("希诺宁",["E","普攻x2"])
    for t in (100,200,300,400):
        r=cue(t)
        if r.get("automation"):
            assert coach.acknowledge_action(1,"普攻",t)
    r=cue(2400)
    assert not r.get("confirmed") and not coach.cooldowns(2400)
    assert r["cast_events"][-1]["state"]=="unconfirmed"


def test_burst_retry_budget_and_dependency():
    c,cue=start("玛薇卡",["Q","重击@4"])
    events=[]
    for t in range(100,2100,100):
        r=cue(t)
        events.extend(r.get("cast_events",[]))
        cmd=r.get("automation") or {}
        if cmd.get("action")=="Q":
            assert cmd.get("retry_ready") and c.acknowledge_action(1,"Q",t)
        assert cmd.get("action")!="重击"
    assert [x["state"] for x in events]==["pressed","retry","pressed","unconfirmed"]
    assert cmd["slot"]==2 and not c.cooldowns(2000)


def test_burst_after_animation_waits_for_a_second_sample():
    _,cue=start("玛薇卡",["Q","重击@4"])
    assert not cue(2400,q=False,q_cd=True).get("confirmed")
    r=cue(2500,q=False,q_cd=True)
    assert r["cast_events"][-1]["state"]=="confirmed"
    assert r["automation"]["action"]=="重击"


def test_failed_cast_preserves_independent_same_slot_action():
    c,cue=start("班尼特",["E","Q"])
    for t in range(100,1300,100):
        r=cue(t)
    assert r["automation"]["action"]=="Q" and r["automation"]["slot"]==1
    assert not c.cooldowns(1200)


def test_single_tracked_shield_needs_empty_strip_and_health_loss(tmp_path):
    from test_enemy_shield import _scene
    from pojun.games.genshin_theater.enemy_shield import ElementBreak
    from pojun.games.genshin_theater.enemy_health import read_enemy_bars
    from pojun.games.genshin_theater.battle_orders import BattleOrders, OrderChannel
    shield = _scene(45)
    clear = _scene(0)
    row, = read_enemy_bars(shield)
    row.update(track_id=1)
    stable = dict(track=1, element="火",percent=45)
    detector = ElementBreak()
    channel = OrderChannel(tmp_path/"config.json")
    orders = BattleOrders(channel)
    orders.update(0, list("甲乙丙丁"), {}, dict(element_bar=stable,visible_count=1), {}, {})
    channel.apply(dict(session=orders.session, revision=0,op="chat",text="破盾后再开大"))
    assert detector.observe(shield, [dict(row,shield_element="火")],0,stable) is None
    for t in (100,200,300):
        assert detector.observe(clear,[row],t,None) is None
    row["percent"] -= 5
    for t in (400,500,600):
        assert detector.observe(shield,[row],t,None) is None
    for t in (700,800,900):
        track = detector.observe(clear,[row],t,None)
        checks = {}
        orders.update(t, list("甲乙丙丁"), {}, dict(visible_count=1,element_break=track), checks, {})
        assert ("hold_q" in checks) == (t<900)
    assert track == 1
    assert not detector.observe(clear,[dict(row,track_id=2)],1000,None)


def texture():
    return np.random.default_rng(52).integers(0,170,size=(270,480,3),dtype=np.uint8)


def scene(bg,dx,objects):
    im=Image.fromarray(np.roll(bg,dx,axis=1))
    for x,y in objects:
        ImageDraw.Draw(im).ellipse((x+dx-10,y-10,x+dx+10,y+10),fill=(255,239,210))
    return im


@pytest.mark.parametrize("objects", [[], [(135,124)], [(135,124),(355,135)]])
def test_scoped_discovery_with_pan(objects):
    pytest.importorskip("cv2")
    d=TargetDiscovery()
    bg=texture()
    assert not d.observe(scene(bg,0,[]),0,False)
    for i in (1,2,3):
        r=d.observe(scene(bg,i*2,objects),i*300,True)
        if i<3:
            assert not r
    if objects:
        assert r["state"]=="suspected" and r["count"]==len(objects)
        assert abs(r["candidates"][0]["x"]-(135+6)/480)<.015
    else:
        assert not r
    assert not d.observe(scene(bg,8,objects),1200,False)


def test_discovery_uses_frame_before_first_prompt(monkeypatch, tmp_path):
    pytest.importorskip("cv2")
    from pojun.games.genshin_theater import battle_meter as bm, target_locator
    meter = bm.BattleMeter(None)
    meter.track_target("机关",0)
    monkeypatch.setattr(target_locator, "TEMPLATES",tmp_path)
    monkeypatch.setattr(meter, "_read_health", lambda *a: {"boss_percent":60})
    monkeypatch.setattr(bm, "_progress", lambda *a: {})
    monkeypatch.setattr(bm, "_target_prompt", lambda *a: meter._checked==300)
    bg = texture()
    for t in range(0,1200,300):
        meter._checked = t
        meter._read(scene(bg,0,[(135,120)] if t else []),t,meter._epoch)
    assert meter.target_location("机关",900)["state"]=="suspected"
    meter.reset()
    assert meter.target_location("机关",950)["state"]=="unknown"


def test_never_promote_flash_gap_or_non_prompt():
    pytest.importorskip("cv2")
    bg=texture()
    d=TargetDiscovery()
    for i in range(4):
        assert not d.observe(scene(bg,0,[(120,150)]),i*300,False)
    assert not d.observe(Image.new("RGB",(480,270),"white"),1200,True)
    assert not d.observe(scene(bg,0,[(340,120)]),1500,True)
    assert not d.observe(scene(bg,0,[(340,120)]),1800,True)
    assert not d.observe(scene(bg,0,[(340,120)]),3000,True)
