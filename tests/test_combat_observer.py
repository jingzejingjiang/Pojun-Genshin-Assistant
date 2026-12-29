from pathlib import Path
from PIL import Image, ImageDraw
import pytest
from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.combat_observer import CombatObserver

PARTY = dict(enumerate("甲乙丙丁", 1))


def coach(*steps):
    c = CombatCoach(online_only=True)
    assert c.set_online_rotation(list(PARTY.values()), list(steps))
    return c


def tick(c, ms, e=True, q=True, **checks):
    s = HudSnapshot("test","combat",active_slot=1,skill_ready=e,burst_ready=q,
                    extra={"checks":dict(e_cd=False,q_cd=False) | checks})
    return c.update(s,PARTY,ms,remaining_s=75)


@pytest.mark.parametrize("signal", ["settling","buttons_dim","dodging","switch_cd","hp_drop"])
def test_do_not_switch_on_uncertain_frame(signal):
    c = coach("乙 E","甲 Q")
    for ms in (0,110,220):
        cue = tick(c,ms,**{signal:True})
        assert cue["blocked"] and not cue["automation"]
        assert not c.acknowledge_action(2,"切人",ms)
    assert tick(c,300)["automation"]["slot"]==2


def test_confirm_cast_then_check_switch_window():
    c = coach("甲 E","乙 E")
    tick(c,0)
    c.acknowledge_action(1,"E",0)
    assert not tick(c,100,e=False,e_cd=True)["automation"]
    cue = tick(c,200,e=False,e_cd=True)
    assert cue["confirmed"]["action"]=="E" and not cue["automation"]
    assert tick(c,400,switch_cd=True)["blocked"]=="切人冷却"
    assert tick(c,500)["automation"]["slot"]==2


def test_visual_dim_is_not_enough_to_enable_attack():
    c = coach("甲 E","甲 普攻@2","乙 E")
    tick(c,0)
    c.acknowledge_action(1,"E",0)
    for ms in (120,220,340,680):
        cue = tick(c,ms,e=False)
        assert not cue["automation"] and cue["steps"][0]["action"]=="E"
    cue = tick(c,1270,e=False)
    assert "跳过" in cue["adjustment"] and cue["automation"]["slot"]==2
    assert not c.cooldowns(1300)


def test_missing_e_blocks_followup_even_through_q():
    c = coach("甲 E","甲 Q","甲 普攻@2","乙 E")
    for ms in (0,100,200):
        cue=tick(c,ms,e=False)
    assert cue["automation"]["action"]=="Q"
    assert c.acknowledge_action(1,"Q",200)
    tick(c,300,e=False,q=False,q_cd=True)
    cue=tick(c,410,e=False,q=False,q_cd=True)
    assert cue["confirmed"]["action"]=="Q"
    assert tick(c,610)["automation"]["slot"]==2


def test_manual_cast_survives_animation_and_is_consumed_once():
    c=coach("甲 E","甲 Q","甲 E","乙 E")
    tick(c,0)
    tick(c,130,buttons_dim=True)
    tick(c,540,e=False,e_cd=True)
    cue=tick(c,650,e=False,e_cd=True)
    assert cue["confirmed"]["action"]=="E"
    tick(c,770,e=False,q=False,e_cd=True,q_cd=True)
    cue=tick(c,880,e=False,q=False,e_cd=True,q_cd=True)
    assert cue["confirmed"]["action"]=="Q"
    cue=tick(c,1100,e=False,q=False,e_cd=True,q_cd=True)
    assert not cue.get("confirmed")


def test_unseen_ready_state_and_short_timer_flash_do_not_grant_attacks():
    c=coach("甲 E","甲 普攻@2","乙 Q")
    for ms in (0,100,210):
        cue=tick(c,ms,e=False,e_cd=True)
    assert not cue.get("confirmed") and cue["automation"]["slot"]==2
    c=coach("甲 E","甲 普攻@2","乙 Q")
    tick(c,0)
    tick(c,100,e=False,e_cd=True)
    cue=tick(c,200)
    assert not cue.get("confirmed") and cue["automation"]["action"]=="E"


def test_red_bar_needs_two_samples_and_rejects_a_flash():
    obs=CombatObserver()
    s=HudSnapshot("test","combat",active_slot=1)
    img=Image.new("RGB",(2560,1440),"#223344")
    draw=ImageDraw.Draw(img)
    draw.rectangle((1077,1343,1160,1353),fill="#ff5a5a")
    obs.observe(img,s,0)
    assert not obs.observe(img,s,150)["low_hp"]
    check=obs.observe(img,s,250)
    assert check["low_hp"] and check["hp"]==21
    draw.rectangle((1077,1343,1483,1353),fill="#ff5a5a")
    assert not obs.observe(img,s,350)["low_hp"]


def test_no_bounce_back_to_unavailable_burst_and_live_signal_wins():
    c=coach("甲 Q","乙 E")
    for t in (0,100,210):
        cue=tick(c,t,q=False)
    assert cue["automation"]["slot"]==2
    assert c._unavailable_until["甲","Q"]>210
    def update(ms, ready):
        s=HudSnapshot("test","combat",active_slot=2,skill_ready=True,burst_ready_slots=ready,
                      extra={"checks":{"e_cd":False,"q_cd":False}})
        return c.update(s,PARTY,ms,remaining_s=70)
    update(350,())
    c._seek(0)
    assert update(450,())["automation"]["slot"]==2
    c._seek(0)
    assert update(550,(1,))["automation"]["slot"]==1


def test_hp_drop_scoped_to_same_character():
    obs=CombatObserver()
    s=HudSnapshot("test","combat",active_slot=1)
    img=Image.new("RGB",(2560,1440),"#223344")
    draw=ImageDraw.Draw(img)
    draw.rectangle((1077,1343,1483,1353),fill="#99d529")
    assert obs.observe(img,s,0)["settling"]
    for ms in (150,250):
        assert not obs.observe(img,s,ms)["hp_drop"]
    draw.rectangle((1430,1343,1483,1353),fill="#333333")
    assert not obs.observe(img,s,350)["hp_drop"]
    assert obs.observe(img,s,450)["hp_drop"]
    s.active_slot=2
    assert obs.observe(img,s,500)["settling"]
    assert not obs.observe(img,s,650)["hp_drop"]


@pytest.mark.parametrize("stamp,flags", [(1798484171351558400,(False,False,False)),
    (1798484171855801700,(False,False,True)),(1798484172305962500,(True,False,False)),
    (1798484175654934600,(True,True,False))])
def test_live_confirmation_tiles(stamp,flags):
    p=Path("data/field_tests/20261229")/f"game-{stamp}.jpg"
    if not p.is_file():
        pytest.skip("optional replay")
    observer=CombatObserver()
    s=HudSnapshot("test","combat",active_slot=4)
    with Image.open(p) as img:
        observer.observe(img,s,0)
        check=observer.observe(img,s,150)
    assert tuple(check[k] for k in ("e_cd","q_cd","buttons_dim"))==flags
