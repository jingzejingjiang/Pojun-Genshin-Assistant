"""A separate optional shield visit must never become part of a repeated hand."""
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import online_choice as planner
from pojun.games.genshin_theater.manual_guide import GuidedRotation


TEAM = list("甲乙丙丁")
BLOCKS = [["甲","E"], ["乙","E"], ["丙","E"], ["丁","重击@2"]]
EXPECTED = ["甲 E","乙 E","丙 E","丁 重击@2"]
SHIELD = ["乙", "下落攻击", "普攻@0.25", "重击@2"]
CTX = {"enemy_hazards":{"shield":{"unknown":["目标"]}}}


def test_manual_and_missing_branches_default_to_empty():
    assert GuidedRotation(EXPECTED, ()).shield_block == ()
    assert planner._rotation_keys(dict(blocks=BLOCKS),TEAM).shield_block == ()
    hand = planner._rotation_keys(dict(blocks=BLOCKS, shield_block=SHIELD), TEAM)
    assert hand == EXPECTED and hand.shield_block == tuple(SHIELD)
    assert planner._valid_rotation(TEAM, hand)
    assert not planner._valid_rotation(TEAM, [*EXPECTED,"丁 下落攻击"])


@pytest.mark.parametrize("raw", [
    ["戊","下落攻击"], ["甲"], [["甲","下落攻击"]], ["甲","E"], ["甲","跳跃"],
    ["甲","普攻x1"], ["甲","重击@0.19"], ["甲","普攻@10.01"], ["甲","重击@1.105"],
    ["甲","重击@2~4"], ["甲","普攻@2秒"], ["甲","下落攻击","乙","重击@1"],
    ["甲","下落攻击","下落攻击","下落攻击","下落攻击"], ["甲",1], "甲 下落攻击", None
])
def test_invalid_branch_never_changes_main_rotation(raw):
    hand, status = planner._checked_blocks(dict(blocks=BLOCKS, shield_block=raw), TEAM, CTX)
    assert status == "accepted" and hand == EXPECTED and hand.shield_block == ()


def test_advice_and_acceptance_require_shield_evidence(monkeypatch):
    ask = Mock(return_value=dict(blocks=BLOCKS, shield_block=SHIELD))
    compact = Mock()
    monkeypatch.setattr(planner, "_ask_json", ask)
    monkeypatch.setattr(planner, "compact_request", compact)
    observed = dict(combat_feedback={"recent":{"shield_last_percent":37}})
    for ctx in (CTX, observed, {}, dict(combat_feedback={"recent":{"shield_last_percent":False}})):
        hand = planner.ask_rotation(None, TEAM, ctx)
        _, prompt, data = ask.call_args.args
        planner._stream_rotation(None,data,8)
        fast = compact.call_args.args[1]
        if ctx in (CTX,observed):
            assert hand.shield_block == tuple(SHIELD)
            for text in (prompt, fast):
                assert text.count("shield_block") == 1 and "手动" in text and "下落攻击" in text
        else:
            assert hand.shield_block == () and "shield_block" not in prompt+fast


def test_inline_hand_separates_shield_and_normal_moves(monkeypatch):
    gateway = Mock(return_value=dict(team=TEAM,primary="丁",blocks=BLOCKS,shield_block=SHIELD))
    monkeypatch.setattr(planner, "_ask_json", gateway)
    team, _, hand = planner.ask_team(None,dict(CTX,available=dict.fromkeys(TEAM)),inline=True)
    assert team == TEAM and hand == EXPECTED and hand.shield_block == tuple(SHIELD)
    assert "shield_block" in gateway.call_args.args[1]


@pytest.mark.parametrize("repair, expected", [
    ({}, tuple(SHIELD)),
    ({"shield_block":["丁","下落攻击"]}, ("丁","下落攻击")),
    ({"shield_block":["甲","Q"]}, ()),
])
@pytest.mark.parametrize("malformed", [False,True])
def test_repair_keeps_only_valid_final_branch(monkeypatch, repair, expected, malformed):
    first = dict(blocks=[] if malformed else BLOCKS, shield_block=SHIELD)
    ask = Mock(side_effect=[first, dict(blocks=BLOCKS,**repair)])
    monkeypatch.setattr(planner,"fast_requests",lambda _:True)
    monkeypatch.setattr(planner,"_ask_json",ask)
    if not malformed:
        monkeypatch.setattr(planner,"_review_rotation",Mock(side_effect=[dict(risks=["需复核"]),{}]))
    hand = planner.ask_rotation(None,TEAM,CTX)
    assert ask.call_count == 2 and hand == EXPECTED and hand.shield_block == expected
    assert "shield_block" in ask.call_args.args[1]


def test_q_only_review_cannot_replace_a_shield_visit(monkeypatch):
    initial = planner._rotation_keys(dict(blocks=BLOCKS,shield_block=SHIELD),TEAM)
    context = dict(CTX, combat_feedback=dict(unplanned_ready_ms={"甲 Q":1400}))
    ask = Mock(return_value=dict(moves={"甲":"EQ"},shield_block=["丁","下落攻击"]))
    monkeypatch.setattr(planner,"_ask_json",ask)
    hand = planner.review_bursts(None,TEAM,context,initial)
    assert hand.shield_block == initial.shield_block and hand[:2] == ["甲 E","甲 Q"]
