from unittest.mock import Mock
import pytest
from PIL import Image, ImageDraw
from pojun.games.genshin_theater import event_reader as reader, online_choice as oc, partner_choice as pc


def test_counted_on_hit_only_after_issued_setup():
    from pojun.core.plugin import HudSnapshot
    from pojun.games.genshin_theater.combat_coach import CombatCoach
    names = ["希诺宁","瓦雷莎","沃雅妮莎","宵宫"]
    party = dict(enumerate(names,1))
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(names, ["希诺宁 E","希诺宁 普攻x2","瓦雷莎 E","沃雅妮莎 E","宵宫 E","宵宫 普攻@9.5"])
    def cue(t):
        snap = HudSnapshot("test","combat",active_slot=1,skill_ready=True,extra={"checks":{"e_cd":False}})
        return coach.update(snap,party,t)["automation"]
    assert cue(0)["action"]=="E"
    assert coach.acknowledge_action(1,"E",0)
    for ms in (100,200):
        assert not cue(ms)
    for ms in (300,400):
        assert cue(ms)["action"]=="普攻"
        assert coach.acknowledge_action(1,"普攻",ms)
    assert not cue(600)
    assert cue(950)["slot"]==2
    coach._evaluate_step = coach._strict_update
    assert not cue(1100)
    assert coach._transition_depth==0


def test_event_bound_to_enemy_team_and_recent_prompt(monkeypatch):
    from pojun.games.genshin_theater import battle_meter as bm, roster_scan, element_response as er
    names = ["希诺宁","瓦雷莎","沃雅妮莎","宵宫","钟离"]
    enemies = ["贪食匿叶龙山王"]
    ev = er.target_event(enemies,names)
    assert ev["label"]=="火榴果" and "宵宫" in ev["actors"]
    assert not er.target_event(enemies+["未知"],names)
    hazards = oc._enemy_facts(dict(enemies=enemies))["enemy_hazards"]
    assert "火榴果" in oc._team_counter_conflict(names[:3]+names[-1:], names, oc._skill_facts(names), {}, hazards)
    meter = bm.BattleMeter(None)
    assert not meter.track_target(ev["label"],0)
    monkeypatch.setattr(roster_scan,"_recognize",lambda o,s:{s[0]:"点燃火 榴果"})
    assert bm._target_prompt(Image.new("RGB",(1280,720)),ev["label"])
    meter._target_seen=100
    assert meter.track_target(ev["label"],200)
    assert not meter.track_target(ev["label"],2200)
    assert not meter.track_target("其他",300)


def test_terminal_route_and_conditional_challenges(monkeypatch):
    season=Mock(season_id="x",boss_schedule=[],elements=[],arcana_challenges=[{"id":"A"}],
                economy_rules=dict(blessing_groups=["甲","乙"]))
    session=Mock(_boss_preview=[],_last_result=None,_planning_roster=[],_last_confirm=None)
    session.season_db.get_active_season.return_value=season
    facts=oc._run_facts(session,dict(options=["战斗","祝福"],flowers=100,costs=[90,-60],act=5,
                                     planned_final_act=5,blessing_levels=[0,2]))
    assert facts["blessing_by_group"]=={"甲":0,"乙":2}
    assert oc._event_budget(facts)["slots_if_all_arcana_pending"]==8
    ask=Mock(return_value=dict(pick=1,compare=2,reason="终幕战斗赚花"))
    monkeypatch.setattr(oc,"_ask_json",ask)
    with pytest.raises(ValueError,match="终幕"):
        oc.ask_choice(None,"选卡",facts)
    ask.return_value=dict(pick=1,compare=2,reason="进战",skip_upgrades={"2":"无法触发"})
    assert "战前100花" in oc.ask_choice(None,"选卡",facts)[1]
    ask.return_value=dict(pick=2,compare=1,reason="提升输出")
    assert "40花" in oc.ask_choice(None,"选卡",facts)[1]


def test_empty_slot_needs_evidence_and_rechecks_when_filled():
    frame=Image.new("RGB",(2560,1440),(55,55,55))
    layout=pc.ResolutionAdapter(*frame.size)
    xs=[1012,1204]
    assert pc._slot_count(frame,layout,xs)==0
    draw=ImageDraw.Draw(frame)
    draw.rectangle((1396,779,1560,981),fill=(35,35,35))
    assert pc._slot_count(frame,layout,xs)==3
    saved=pc.choice_samples(frame,3)
    draw.rectangle((1396,779,1560,981),fill="orange")
    assert not pc.same_choice(saved,frame,3)
    assert pc._slot_count(frame,layout,xs)==0


def test_purchase_requires_matching_price_and_level_change():
    before=dict(act=3,flowers=180,blessing_levels=[0,0,1],options=["甲·原态","伙伴·随机"],costs=[-60,-80])
    after=dict(before,flowers=120,options=["甲·分支","伙伴·随机"])
    assert not reader.blessing_changes(before,after)
    after["blessing_levels"]=[1,0,1]
    assert reader.blessing_changes(before,after)==dict(branch=1,level=1,card="甲·原态")
    assert not reader.blessing_changes(before,dict(after,act=4))
    assert not reader.blessing_changes(before,dict(after,flowers=100))


def test_balance_and_vigor_are_part_of_online_choice(monkeypatch):
    ask=Mock(return_value=dict(pick=2,compare=1,reason="补足后续出场"))
    monkeypatch.setattr(oc,"_ask_json",ask)
    facts=dict(options=["战斗","伙伴","祝福"],act=4,planned_final_act=5,flowers=100,costs=[90,-80,-120],
               blessing_levels=[0,1,1],run=dict(last_seen_roster=[dict(name="甲",vigor=1),dict(name="乙",vigor=2)]))
    index,reason=oc.ask_choice(None,"选卡",facts)
    assert index==1 and "20花" in reason
    data=ask.call_args.args[2]
    assert data["blessing_levels"]==[0,1,1]
    assert data["budget"]["uncovered_slots_before_recruits"]==5
    assert data["budget"]["affordable_upgrades"]==[2]
    for pick in (1,3):
        ask.return_value=dict(pick=pick,reason="赚花")
        with pytest.raises(ValueError):
            oc.ask_choice(None,"选卡",facts)
