"""Keep on-screen advantages distinct from confirmed elemental shields."""
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import online_choice as planner


TEAM = list("甲乙丙丁")
BLOCKS = [[n, "E"] for n in TEAM]
STAGE = dict(advantage="雷元素角色优势、护盾优势元素附着有利", enemies=[""])


@pytest.mark.parametrize("route", ["compact", "standard", "inline"])
def test_team_receives_all_badges_and_unknown_enemy(monkeypatch, route):
    ask = Mock(return_value=dict(team=TEAM, primary=TEAM[-1], blocks=BLOCKS))
    monkeypatch.setattr(planner, "_ask_json", ask)
    monkeypatch.setattr(planner, "split_team", lambda _: route == "compact")
    monkeypatch.setattr(planner, "fast_requests", lambda _: route == "compact")
    monkeypatch.setattr(planner, "route_model", lambda *_: "deepseek")
    facts = dict(STAGE, available=dict.fromkeys(TEAM))
    planner.ask_team(None, facts, inline=route == "inline")
    _, prompt, data, *_ = ask.call_args.args
    assert data["advantage"] == STAGE["advantage"] and data["enemies"] == [""]
    signals = data["stage_signals"]
    assert signals["advantages"] == ["雷元素角色优势", "护盾优势", "元素附着有利"]
    assert signals["preferred_elements"] == ["Electro"]
    assert signals["unknown_enemy_slots"] == [1] and signals["enemy_status"] == "未知"
    assert signals["check_application"] and not data.get("enemy_hazards", {}).get("shield")
    assert "盾色" in prompt and "补附着" in prompt
    assert "stage_signals" not in facts


def test_rotation_requires_application_coverage_without_assuming_shield(monkeypatch):
    ask = Mock(return_value=dict(blocks=BLOCKS, shield_block=["乙", "下落攻击"]))
    stream = Mock()
    monkeypatch.setattr(planner, "_ask_json", ask)
    monkeypatch.setattr(planner, "compact_request", stream)
    hand = planner.ask_rotation(None, TEAM, dict(advantage="水元素角色优势、护盾优势",
                                                enemies=["未知", "敌人"]))
    _, slow, data = ask.call_args.args
    planner._stream_rotation(None, data, 8)
    assert data["context"]["stage_signals"]["enemy_status"] == "部分未知"
    assert hand.shield_block == ()
    for prompt in (slow, stream.call_args.args[1]):
        assert "一次E" in prompt and "回场补附着" in prompt
        assert "确认破盾" in prompt and "不能当黄盾" in prompt
        assert "shield_block" not in prompt and "无需回场连击" not in prompt


@pytest.mark.parametrize("ctx", [dict(enemy_hazards={"shield":{"Pyro":["目标"]}}), STAGE])
def test_elemental_or_untyped_application_shield_rejects_plunge_including_repair(monkeypatch, ctx):
    ctx = dict(ctx, combat_feedback={"recent":{"shield_last_percent":70}})
    response = dict(blocks=BLOCKS, shield_block=["甲", "下落攻击"])
    ask = Mock(return_value=response)
    monkeypatch.setattr(planner, "_ask_json", ask)
    hand = planner.ask_rotation(None, TEAM, ctx)
    assert hand.shield_block == () and list(hand) == [n+" E" for n in TEAM]
    with pytest.raises(ValueError, match="破盾动作"):
        planner.review_shield(None, TEAM, ctx, hand)
    assert "禁用下落攻击" in ask.call_args.args[1]
    response["shield_block"] = ["乙","重击@1"]
    assert planner.review_shield(None, TEAM, ctx, hand).shield_block == ("乙", "重击@1")


def test_confirmed_geo_mechanic_takes_priority_over_badges():
    ctx = dict(STAGE, enemy_hazards={"shield":{"Geo":["目标"]}})
    assert planner._shield_branch({"shield_block":["甲","下落攻击"]}, TEAM, ctx) == ("甲","下落攻击")


ENEMY = "深渊咏者·渊火"
POOL = ["希格雯", "迪卢克", "钟离", "诺艾尔", "恰斯卡"]


def test_real_pool_only_live_hydro_is_required_in_main_and_backup(monkeypatch):
    missing = dict(team=POOL[1:], primary="迪卢克")
    ask = Mock(side_effect=[missing, dict(team=POOL[:4], primary="迪卢克", candidate=missing)])
    monkeypatch.setattr(planner, "_ask_json", ask)
    metrics = {}
    team, _, _ = planner.ask_team(None, dict(available=dict.fromkeys(POOL), enemies=[ENEMY],
                                            compare_teams=True), metrics)
    assert team == POOL[:4] and "candidate" not in metrics
    assert ask.call_count == 2
    _, prompt, data, *_ = ask.call_args.args
    assert "希格雯" in data["correction"] and "shield_counters" in prompt
    assert data["enemy_hazards"]["shield_counters"] == {ENEMY: ["Hydro"]}
    assert data["shield_sources"] == {"希格雯": dict(element="Hydro", weapon="弓", elemental_hits=["E", "Q"])}
    ask = Mock(return_value=missing)
    monkeypatch.setattr(planner, "_ask_json", ask)
    available = dict.fromkeys(POOL)
    available["希格雯"] = {"vigor":0}
    assert planner.ask_team(None, dict(available=available, enemies=[ENEMY]))[0] == POOL[1:]
    assert ask.call_count == 1


def test_unusable_bow_attacks_repaired_and_no_blind_aim(monkeypatch):
    basic = [["迪卢克","E"], ["钟离","E"], ["诺艾尔","待命"]]
    ask = Mock(side_effect=[dict(blocks=[["希格雯","普攻x2"], *basic]),
                            dict(blocks=[["希格雯","E"], *basic], shield_block=["希格雯","重击@2"])])
    monkeypatch.setattr(planner, "_ask_json", ask)
    hand = planner.ask_rotation(None, POOL[:4], dict(enemies=[ENEMY]))
    assert ask.call_count == 2 and hand[0] == "希格雯 E" and not hand.shield_block
    _, prompt, data, *_ = ask.call_args.args
    assert "手动瞄准满蓄力" in prompt and "弓普攻" in data["risks"][0]
    assert data["context"]["shield_sources"]["希格雯"]["weapon"] == "弓"
    for action in ("待命", "重击@2", "普攻x2"):
        assert planner._intent_risks(["希格雯 "+action, *hand[1:]], dict(enemies=[ENEMY]))


def test_catalyst_attack_counts_but_non_elemental_heal_does_not():
    ctx = planner._feedback_facts(dict(enemies=[ENEMY]))
    hand = ["迪卢克 E", "诺艾尔 待命", "钟离 E"]
    assert planner._intent_risks(["芭芭拉 Q", *hand], ctx)
    assert not planner._intent_risks(["芭芭拉 普攻x2", *hand], ctx)
    branch = ["芭芭拉","普攻@2"]
    assert planner._shield_branch(dict(shield_block=branch), ["芭芭拉", *POOL[1:4]], ctx) == tuple(branch)


def test_counter_lists_are_alternatives_per_enemy():
    limits = {"shield_counters":{"目标":["Electro","Cryo"], "其他目标":["Anemo"]}}
    pool = dict(zip("甲乙丙丁戊", [dict(element=e) for e in ("Cryo","Pyro","Geo","Anemo","Hydro")]))
    assert not planner._team_counter_conflict(TEAM, pool, pool, {}, limits)
    assert "甲" in planner._team_counter_conflict(list("乙丙丁戊"), pool, pool, {}, limits)
    assert "丁" in planner._team_counter_conflict(list("甲乙丙戊"), pool, pool, {}, limits)
