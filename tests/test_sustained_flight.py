"""Sustained actions belong to one skill window. Exits are conditional runtime actions."""
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import mechanic_review as review, online_choice as online

TEAM = ["恰斯卡", "甲", "乙", "丙"]


def test_flight_exits_require_explicit_mechanic_and_keep_alias():
    assert review.flight_exit_actions(["恰斯卡", "Chasca", "兹白", "宵宫", "未知"]) == {
        "恰斯卡": "E", "Chasca": "E"}
    assert "恰斯卡" not in review.field_skill_followups(TEAM)
    assert "重击@" in review.field_requirements(TEAM)["恰斯卡"]


@pytest.mark.parametrize("actions", [
    ["E"], ["EQ"], ["E", "普攻x6"], ["E", "普攻@3"], ["E", "长按E@3"],
    ["E", "重击"], ["E", "E", "重击@3"], ["E", "重击@3", "E"], ["重击@4"],
])
def test_no_tap_only_or_blind_exit(actions):
    keys = ["恰斯卡 " + action for action in actions] + ["甲 E"]
    assert review.review_rotation(TEAM, keys)["risks"]


def test_charge_after_switch_does_not_restore_previous_flight():
    keys = ["恰斯卡 E", "甲 E", "恰斯卡 重击@3"]
    assert review.review_rotation(TEAM, keys)["risks"]
    assert online._intent_risks(["恰斯卡 Q", "甲 E"], {"team_plan":{"primary":"恰斯卡"}})
    assert not online._intent_risks(["恰斯卡 Q", "甲 E"], {"team_plan":{"primary":"甲"}})


def test_any_sustained_duration_may_be_planned_and_checked_inline():
    for duration in ("2.7", "6", "8.5"):
        reply = dict(primary=TEAM[0], blocks=[["甲", "E"], ["乙", "E"], ["丙", "待命"],
                                                ["恰斯卡", "E", "重击@" + duration]])
        keys, status = online._checked_blocks(reply, TEAM, {})
        assert status == "accepted" and keys[-1] == "恰斯卡 重击@" + duration
        reply["blocks"][-1] = ["恰斯卡", "E", "普攻x4"]
        assert online._checked_blocks(reply, TEAM, {}) == ([], "mechanic_conflict")


def test_team_and_fast_rotation_both_include_sustained_requirement(monkeypatch):
    ask = Mock(return_value=dict(team=TEAM, primary=TEAM[0]))
    monkeypatch.setattr(online, "_ask_json", ask)
    online.ask_team(None, dict(available=dict.fromkeys(TEAM)))
    assert "重击@" in ask.call_args.args[2]["field"][TEAM[0]]
    compact = Mock()
    monkeypatch.setattr(online, "compact_request", compact)
    online._stream_rotation(None, dict(team=TEAM, context={}), 10)
    assert "恰斯卡强制前置条件" in compact.call_args.args[1]
    assert "持续蓄力" in compact.call_args.args[1]
