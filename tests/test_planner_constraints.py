"""Online team, backup and restored rotations must agree on the observed encounter."""
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import online_choice as planner, sim_target


TEAM = ["班尼特", "行秋", "香菱", "夜兰"]
ALT = TEAM[:3] + ["芙宁娜"]


def test_observed_phase_reaches_main_and_reserve_with_one_snapshot(monkeypatch):
    name = "测试敌人"
    wiki = {name: dict(base_res=dict(Pyro=10), res_states=[
        dict(state="护甲", resistances=dict(Pyro=120))])}
    monkeypatch.setattr(sim_target, "_sources", lambda: ({}, wiki))
    resolve = Mock(wraps=sim_target.resolve_target)
    monkeypatch.setattr(sim_target, "resolve_target", resolve)
    ask = Mock(side_effect=[dict(team=TEAM, primary="班尼特"),
                            dict(team=TEAM, primary="行秋", candidate=dict(team=ALT, primary="香菱"))])
    monkeypatch.setattr(planner, "_ask_json", ask)
    facts = dict(enemies=[name], enemy_state={name: "护甲"},
                 available=dict.fromkeys(TEAM + ALT), compare_teams=True)
    metrics = {}
    assert planner.ask_team(None, facts, metrics)[0] == TEAM
    assert metrics["primary"] == "行秋" and "candidate" not in metrics
    assert "高抗" in metrics["team_repair"]
    assert ask.call_args.args[2]["enemy_hazards"]["resist_pct"][name]["Pyro"] == 120
    resolve.assert_called_once()


def test_mixed_immunity_requires_both_elements_in_play(monkeypatch):
    facts = dict(enemies=["火史莱姆", "水史莱姆"], available=dict.fromkeys(TEAM))
    ask = Mock(return_value=dict(team=TEAM, primary="班尼特"))
    monkeypatch.setattr(planner, "_ask_json", ask)
    assert planner.ask_team(None, facts)[0] == TEAM
    ask.assert_called_once()
    context = dict(facts, team_plan=dict(primary="班尼特"))
    assert not planner._intent_risks([n+" E" for n in TEAM], context)
    risk = planner._intent_risks(["班尼特 E", "行秋 待命", "香菱 E", "夜兰 待命"], context)
    assert risk and "火史莱姆" in risk[0]
    assert planner._intent_risks([n+" E" for n in TEAM], dict(context, enemies=["火史莱姆"]))


def test_invalid_backup_or_conflicting_carry_does_not_break_main(monkeypatch):
    reply = dict(blocks=[[n, "E"] for n in TEAM],
                 candidate=dict(team=ALT, primary="香菱", blocks=[[n, "E"] for n in ALT]))
    ask = Mock(return_value=reply)
    monkeypatch.setattr(planner, "_ask_json", ask)
    for backup in (dict(team=ALT, primary="行秋"), dict(primary="行秋"), dict(team=ALT[:3])):
        context = dict(simulate_candidates=True, team_plan=dict(primary="行秋", candidate=backup),
                       candidate_builds={"未上场": {"等级": 90}})
        keys = planner.ask_rotation(None, TEAM, context)
        assert keys == [n+" E" for n in TEAM] and not hasattr(keys, "candidate")
        data = ask.call_args.args[2]
        assert "candidate_builds" not in data["context"]
        assert "未上场" not in data.get("candidate", {}).get("builds", {})


def test_no_request_for_incomplete_roster_and_legacy_gate(monkeypatch):
    ask = Mock(return_value=dict(team=TEAM, primary="班尼特"))
    monkeypatch.setattr(planner, "_ask_json", ask)
    cards = dict.fromkeys(TEAM)
    for missing in ("0", -1, 0):
        with pytest.raises(ValueError, match="不足四名"):
            planner.ask_team(None, dict(available={**cards, "行秋": dict(vigor=missing)}))
    ask.assert_not_called()
    with pytest.raises(ValueError, match="免疫"):
        planner.ask_choice(None, "配队", dict(available=cards, enemies=["火史莱姆"]), team=True)


def test_preload_checks_element_and_handles_missing_level_without_crashing():
    facts = dict(act=2, enemies=["火史莱姆"], available={"角色":dict(vigor=1, element="Pyro", level=80)})
    for row in (dict(vigor=1, element="Pyro"), dict(vigor=1, element="Hydro", level=80)):
        assert not planner._same_battle(facts, dict(facts, available={"角色":row}))
