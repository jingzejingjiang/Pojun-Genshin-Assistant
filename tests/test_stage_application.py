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
