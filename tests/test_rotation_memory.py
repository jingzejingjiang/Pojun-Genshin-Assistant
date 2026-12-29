from types import SimpleNamespace
from unittest.mock import Mock

from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.rotation_memory import RotationMemory
from pojun.games.genshin_theater.live_session import LiveTheaterSession


def test_defense_observation_and_retry_scope(tmp_path):
    store = RotationMemory(tmp_path/"rotations.json", 7)
    team = list("甲乙丙丁")
    scene = dict(act=4,title="守护",enemies=["目标",""],star_challenge="守护要求")
    session = SimpleNamespace(_battle_context={}, _coach=Mock(),rotation_memory=store)
    LiveTheaterSession._update_encounter(session,scene)
    assert session._battle_context["enemies"]==scene["enemies"]
    session._coach.reset_mock()
    report = Mock()
    report.summary.return_value = {"slot_changes":5}
    sample = dict(monolith_percent=32,monolith_target=35,defense_remaining_s=125,monolith_age_ms=0)
    assert not store.observe_defense(scene,team,sample,1000,report)
    assert not store.observe_defense(scene,team,dict(sample,monolith_age_ms=90),1090,report)
    assert not store.observe_defense(scene,team,dict(sample,monolith_percent=56),1300,report)
    assert not store.observe_defense(scene,team,sample,1700,report)
    assert store.feedback(scene) is None
    miss = store.observe_defense(scene,team,sample,2100,report)
    assert miss["teams_below_goal"]==[team]
    assert not store.feedback(dict(scene,enemies=["另一目标"]))
    assert not store.feedback(dict(scene,act=5))
    assert not store.observe_defense(scene,team,sample,2500,report)
    restart = dict(sample,monolith_percent=100,defense_remaining_s=190)
    assert not store.observe_defense(scene,team,restart,2900,report)
    assert not store.observe_defense(scene,team,sample,3300,report)
    assert store.observe_defense(scene,team,sample,3700,report)
    LiveTheaterSession._update_encounter(session,scene)
    LiveTheaterSession._update_encounter(session,scene)
    assert session._battle_context["missed_challenge"]==miss
    session._coach.set_online_rotation.assert_called_once_with([],[])
    store.reset_attempt()
    assert not store.observe_defense(scene,team,sample,2600,report)
    store.clear()
    assert not store.feedback(scene)


def test_online_retry_uses_objective_and_alternate_roster():
    from unittest.mock import patch
    from pojun.games.genshin_theater import online_choice as planner
    names = ["娜维娅","兹白","叶洛亚","行秋","哥伦比娅"]
    facts = dict(available={n:{"vigor":1} for n in names},enemies=["熔岩游像·流燃体",""],
                 objective="保护目标", missed_challenge=dict(kind="defense_below_goal",team=names[:4]))
    with patch.object(planner,"_ask_json",side_effect=[dict(team=names[:4][::-1]),dict(team=names[1:])]) as gateway:
        assert planner.ask_team(None,facts)[0]==names[1:]
        assert gateway.call_count==2
        data=gateway.call_args.args[2]
        assert "70%" in data["enemy_mechanics"][facts["enemies"][0]]
        assert data["mechanics"]["兹白"] and data["correction"]
    facts["available"].pop(names[-1])
    with patch.object(planner,"_ask_json",return_value=dict(team=names[:4])) as gateway:
        assert planner.ask_team(None,facts)[0]==names[:4]
        gateway.assert_called_once()


def test_scoped_rotation_cache(tmp_path):
    path = tmp_path / "rotations.json"
    store = RotationMemory(path, 143)
    context = {"act":2, "enemies":["怪物甲","怪物乙"], "star_seconds":75}
    team = list("甲乙丙丁")
    actions = ["甲 E", "甲 Q", "乙 E", "丙 普攻@2.5", "丁 重击@1.2"]
    store.remember("online", context, team, actions)
    assert store.lookup("online", context, team[::-1]) == actions
    assert store.lookup("other", context, team) is None
    assert store.lookup("online", dict(context, act=3), team) is None
    assert store.lookup("online", dict(context, enemies=["怪物丙"]), team) is None
    assert store.lookup("online", context, list("甲乙丙戊")) is None
    assert RotationMemory(path, 144).lookup("online", context, team) is None
    store.remember("online", context, team, ["甲 E", "乙 E", "丙 Q", "丁 其他"])
    assert store.lookup("online", context, team) == actions
    context["star_seconds"] = 75
    store.record_miss(context, team, 1, 4, "1 E → 2 Q")
    assert store.feedback(context)["defeated"] == 1
    assert store.feedback(context)["teams_below_goal"] == [team]
    team2 = list("甲乙丙戊")
    store.record_miss(context, team2, 2, 4, "1 E → 3 Q")
    assert store.feedback(context)["teams_below_goal"] == [team, team2]
    assert not store.feedback(dict(context,act=3))
    assert not store.feedback(dict(context,enemies=["怪物甲"]))
    assert not RotationMemory(path, 144).feedback(context)
    assert not store.lookup("online",dict(context,missed_challenge=store.feedback(context)),team)
    coach = CombatCoach(online_only=True)
    coach.set_online_rotation(team, actions)
    assert coach.preview(team[::-1]) == "4 E Q → 3 E → 2 普攻2.5秒 → 1 重击1.2秒"
    assert not coach.preview(list("甲乙丙戊"))
    store.clear()
    assert not store.lookup("online", context, team)


def test_old_plan_with_missing_output_is_not_revived(tmp_path):
    from pojun.games.genshin_theater.rotation_memory import signature
    store = RotationMemory(tmp_path/"old.json", 143)
    context = {"act":2, "enemies":["目标"]}
    team = ["兹白","叶洛亚","希诺宁","娜维娅"]
    keys = [n+" EQ" for n in team]
    store._write({signature("model",context,team): keys})
    assert not store.lookup("model",context,team)
    good = [keys[0],"兹白 普攻@3","兹白 E", *keys[1:]]
    store.remember("model",context,team,good)
    assert store.lookup("model",context,team)==good


def test_encounter_invalidation_and_tabs():
    old = dict(act=1, enemies=["甲"], star_seconds=90)
    s = SimpleNamespace(_battle_context=old, _rotation_for=tuple("甲乙丙丁"), _coach=Mock())
    LiveTheaterSession._update_encounter(s, dict(act=1))
    s._coach.set_online_rotation.assert_not_called()
    LiveTheaterSession._update_encounter(s, dict(act=1, stage_effect="效果"))
    assert s._battle_context == dict(old, stage_effect="效果")
    LiveTheaterSession._update_encounter(s, dict(act=2, enemies=["乙"]))
    assert s._battle_context == dict(act=2, enemies=["乙"]) and not s._rotation_for
    s._coach.set_online_rotation.assert_called_with([], [])


def test_transition_preserves_inflight_plan():
    team = tuple("甲乙丙丁")
    session = SimpleNamespace(_selected=team, _rotation_for=team, diagnostics=Mock())
    LiveTheaterSession._track_selected(session, [])
    assert session._rotation_for is team and not session._selected
    LiveTheaterSession._track_selected(session, list("丁乙丙甲"))
    assert session._rotation_for is team
    LiveTheaterSession._track_selected(session, list("甲乙丙戊"))
    assert not session._rotation_for


def test_fading_team_screen_and_failed_star_do_not_wipe_rotation():
    team=tuple("甲乙丙丁")
    original=dict(act=3,title="战斗·强敌对决",objective="在一定时间内击败强敌",
                  enemies=["敌人"],star_seconds=75)
    s=SimpleNamespace(_battle_context=original, _rotation_for=team, _coach=Mock(),rotation_memory=Mock())
    s.rotation_memory.feedback.return_value={"defeated":0,"feedback":{"slot_changes":12}}
    LiveTheaterSession._update_encounter(s,original)
    LiveTheaterSession._update_encounter(s,dict(original,title="战斗·强敌对",objective="在一定时间内",enemies=[""]))
    assert s._battle_context["enemies"]==original["enemies"]
    assert s._battle_context["objective"]==original["objective"]
    assert s._battle_context["combat_feedback"]["slot_changes"]==12
    s._coach.set_online_rotation.assert_not_called()
    assert s._rotation_for is team
    LiveTheaterSession._update_encounter(s,dict(original,enemies=["新敌人"]))
    s._coach.set_online_rotation.assert_called_once_with([],[])


def test_pause_recovery_skips_guide_clear_and_one_faded_frame(tmp_path):
    import time,json
    from datetime import datetime
    team=list("甲乙丙丁")
    context=dict(act=3,enemies=["目标"],objective="在一定时间内击败强敌",star_seconds=75)
    memory=RotationMemory(tmp_path/"cache.json",142)
    keys=[n+" E" for n in team]
    memory.remember("online",context,team,keys)
    now=time.time()
    events=[{},dict(event="battle_ocr",facts=context),dict(event="battle_ocr",
        facts=dict(context,enemies=[""],objective="在一定时间内")),
        dict(event="publish",squad=team,scene="等待画面",message="演出菜单"),
        dict(event="manual_guide",scene="等待画面")]
    lines=[json.dumps(dict(e,ts_ms=int(now*1000)-500+i*100,pid=1)) for i,e in enumerate(events)]
    date=datetime.fromtimestamp((int(now*1000)-100)/1000).date()
    lines[3:3] = [json.dumps(dict(event="combat_frame", pid=1, payload="x"*1024))]*2100
    (tmp_path/(str(date)+".jsonl")).write_text("\n".join(lines),encoding="utf8")
    (tmp_path/"latest.json").write_text(lines[-1],encoding="utf8")
    assert memory.paused_plan(tmp_path,"online")== (context,team,keys)
    ref = dict(parent=142,scope=context,team=team)
    assert memory.reload_candidate(ref,"online") == (context,team,keys)
    assert not memory.reload_candidate(dict(ref,parent=141),"online")
    assert not memory.reload_candidate(dict(ref,scope=dict(context,act=4)),"online")
    assert not memory.reload_candidate(ref,"other")
    assert not memory.reload_candidate(dict(ref,team=team[:3]),"online")
    for scene in ("待命", "", "配队"):
        lines.append(json.dumps(dict(event="publish", source="gate", scene=scene, pid=1,
                                     ts_ms=int(now*1000)-20)))
        (tmp_path/(str(date)+".jsonl")).write_text("\n".join(lines),encoding="utf8")
        (tmp_path/"latest.json").write_text(lines[-1],encoding="utf8")
        assert bool(memory.paused_plan(tmp_path,"online")) == (scene != "配队")


def test_remember_other_act_preserves_recorded_miss(tmp_path):
    store = RotationMemory(tmp_path / "rotations.json", 7)
    act4 = {"act": 4, "title": "守护", "enemies": ["熔岩游像·流燃体", ""], "star_seconds": 120}
    act5 = {"act": 5, "title": "战斗", "enemies": ["丘丘王"], "star_seconds": 90}
    team_a = list("甲乙丙丁")
    team_b = list("甲乙丙戊")
    actions = ["甲 E", "甲 Q", "乙 E", "丙 普攻@2.5", "戊 重击@1.2"]
    store.record_miss(act4, team_a, 1, 4, "1 E → 2 Q")
    store.remember("model-a", act5, team_b, actions)
    assert store.lookup("model-a", act5, team_b) == actions
    assert store.feedback(act5) is None
    assert store.feedback(act4)["teams_below_goal"] == [team_a]
    store.clear()
    assert store.feedback(act4) is None
    assert store.lookup("model-a", act5, team_b) is None


def test_record_miss_empty_enemies_and_legacy_defense_carryover(tmp_path):
    store = RotationMemory(tmp_path / "rotations.json", 7)
    team1 = list("甲乙丙丁")
    team2 = list("甲乙丙戊")
    blank = {"act": 4, "enemies": [""], "star_seconds": 120}
    store.record_miss(blank, team1, 0, 4, "1 E")
    assert store.feedback(blank) is None

    scene = {"act": 4, "title": "守护", "enemies": ["目标", ""], "star_challenge": "守护要求"}
    store._write({}, {"act": 4, "title": "守护", "enemies": ["目标", ""], "seconds": None, "team": team1})
    report = Mock()
    report.summary.return_value = {"slot_changes": 3}
    sample = dict(monolith_percent=30, monolith_target=35, defense_remaining_s=120, monolith_age_ms=0)
    assert not store.observe_defense(scene, team2, sample, 1000, report)
    miss = store.observe_defense(scene, team2, sample, 1400, report)
    assert miss["teams_below_goal"] == [team1, team2]


def test_multi_try_teams_below_goal_dedup_and_cap(tmp_path):
    store = RotationMemory(tmp_path / "rotations.json", 9)
    ctx = {"act": 4, "enemies": ["目标"], "star_seconds": 90}
    teams = [
        list("甲乙丙丁"),
        list("甲乙丙戊"),
        list("甲乙丙己"),
        list("甲乙丙庚"),
        list("甲乙丙辛"),
    ]
    for i, t in enumerate(teams):
        store.record_miss(ctx, t, i, 5, "1 E")
    # Re-failing the same team in a different slot order moves it to the end without duplicating.
    store.record_miss(ctx, teams[3][::-1], 2, 5, "1 E")
    history = store.feedback(ctx)["teams_below_goal"]
    assert len(history) == 4
    assert [set(t) for t in history] == [
        set(teams[1]), set(teams[2]), set(teams[4]), set(teams[3])
    ]


def test_signature_sensitivity_for_state_changes():
    from pojun.games.genshin_theater.rotation_memory import signature
    base_ctx = {"act": 4, "enemies": ["熔岩游像·流燃体"], "star_seconds": 120, "vigor": {"甲": 2}}
    team = list("甲乙丙丁")
    base = signature("model-a", base_ctx, team)
    assert signature("model-a", base_ctx, team[::-1]) == base
    assert signature("model-b", base_ctx, team) != base
    assert signature("model-a", {**base_ctx, "act": 5}, team) != base
    assert signature("model-a", {**base_ctx, "enemies": ["丘丘王"]}, team) != base
    assert signature("model-a", {**base_ctx, "star_seconds": 90}, team) != base
    assert signature("model-a", {**base_ctx, "vigor": {"甲": 1}}, team) != base


def test_manual_swap_request_alternate_entry_point():
    import threading
    team = list("甲乙丙丁")
    session = SimpleNamespace(
        _last_step=SimpleNamespace(in_combat=False, stage_label="配队", squad=team),
        _last_screen_type="battle_team",
        _battle_context={"act": 4, "title": "守护", "enemies": ["熔岩游像·流燃体"]},
        _alternate=None,
        _retry_hand=threading.Event(),
        diagnostics=Mock(),
    )
    assert LiveTheaterSession.request_alternate(session) is True
    assert session._alternate == ((4, "守护", ("熔岩游像·流燃体",)), tuple(team))
    assert session._retry_hand.is_set()
    session.diagnostics.emit.assert_called_once_with("alternate_requested", team=team, act=4)

    session._retry_hand.clear()
    session._alternate = None
    # Rejected in combat, wrong screen, wrong stage label, or incomplete/duplicate squad.
    for overrides in (
        dict(_last_step=SimpleNamespace(in_combat=True, stage_label="配队", squad=team)),
        dict(_last_screen_type="battle_detail"),
        dict(_last_step=SimpleNamespace(in_combat=False, stage_label="待命", squad=team)),
        dict(_last_step=SimpleNamespace(in_combat=False, stage_label="配队", squad=["甲", "甲", "乙", "丙"])),
    ):
        bad = SimpleNamespace(**{**session.__dict__, **overrides})
        assert LiveTheaterSession.request_alternate(bad) is False
    assert not session._retry_hand.is_set()
    assert session._alternate is None


def test_missed_goal_permits_explained_same_team_but_manual_replacement_does_not(monkeypatch):
    from pojun.games.genshin_theater import online_choice as planner
    names = list("甲乙丙丁戊")
    facts = dict(available={n:dict(vigor=1) for n in names},
                 missed_challenge=dict(team=names[:4], feedback=dict(adjustments=6)))
    same = dict(team=names[:4][::-1], primary="甲", reason="上轮技能中断", strategy="增益紧接主输出")
    ask = Mock(return_value=same)
    monkeypatch.setattr(planner, "_ask_json", ask)
    metrics = {}
    assert planner.ask_team(None, facts, metrics)[0] == same["team"]
    assert metrics["strategy"] == same["strategy"] and metrics["primary"] == "甲"
    assert ask.call_count == 1
    ask.side_effect = [same, dict(team=names[1:], primary="乙")]
    assert planner.ask_team(None, dict(facts, replace_team=names[:4]))[0] == names[1:]
    assert ask.call_count == 3
