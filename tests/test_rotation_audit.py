"""Recoverable omissions in online hands should not trigger a second gateway call."""
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import online_choice as planner, rotation_audit
from pojun.games.genshin_theater.rotation_memory import RotationMemory, signature

TEAM = ["恰斯卡", "阿蕾奇诺", "伊安珊", "叶洛亚"]
PLAN = dict(primary=TEAM[0], strategy="伊安珊增攻，阿蕾奇诺供火，恰斯卡蓄力输出")
CTX = dict(team_plan=PLAN, act=5, enemies=["浊水喷吐幻灵", "浊水粉碎幻灵"])
REPLAY = [["阿蕾奇诺", "E"], ["伊安珊", "E", "Q"], ["叶洛亚", "E"],
          ["阿蕾奇诺", "重击@1.0", "普攻x4"], ["恰斯卡", "E", "重击@5.5"]]
DIRECT = [["阿蕾奇诺", "E"], ["叶洛亚", "待命"], ["伊安珊", "E", "Q"], ["恰斯卡", "E", "重击@7.8"]]


def test_replay_explains_interleaved_carry_without_rewriting_or_retrying(monkeypatch):
    gateway = Mock(return_value=dict(blocks=REPLAY))
    monkeypatch.setattr(planner, "_ask_json", gateway)
    keys = planner.ask_rotation(None, TEAM, CTX)
    assert gateway.call_count == 1
    _, prompt, data = gateway.call_args.args
    assert prompt.count("q_hold") == 1
    assert "恰斯卡" in data["burst_focus"]["伊安珊"] and "12秒" in data["burst_focus"]["伊安珊"]
    assert list(keys) == [group[0]+" "+action for group in REPLAY for action in group[1:]]
    warnings = planner.rotation_warnings(keys, CTX)
    assert any("阿蕾奇诺回场" in x for x in warnings)
    assert any("5.5秒" in x for x in warnings)
    assert any("未说明留Q原因" in x and "恰斯卡" in x for x in warnings)


def test_selective_q_with_reasons_and_support_standby():
    holds = {"阿蕾奇诺": "避免清空契约", "恰斯卡":"留给下一波"}
    keys = planner._rotation_keys(dict(blocks=DIRECT, q_hold=holds), TEAM)
    assert keys.q_hold == holds and not planner.rotation_warnings(keys, CTX)
    assert "伊安珊 Q" in keys and "恰斯卡 Q" not in keys


@pytest.mark.parametrize("bad", ["暂时未亮", "充能不足", "https://example.test", "123456789","保留", [], None])
def test_unsupported_holds_cannot_disable_later_review(bad):
    raw = dict(恰斯卡=bad, 伊安珊="避免浪费", 队外="无收益")
    hand = planner._rotation_keys(dict(blocks=DIRECT,q_hold=raw), TEAM)
    assert hand.q_hold == {}


def test_split_carry_is_distinct_from_skill_setup():
    team = list("甲乙丙丁")
    plan = dict(primary="甲")
    setup = ["甲 E", "乙 EQ", "丙 待命", "丁 E", "甲 普攻x4"]
    assert not rotation_audit.warnings(team, setup, plan)
    assert "拆成2段" in rotation_audit.warnings(team, ["甲 普攻x2"] + setup, plan)[0]


def test_wrong_q_claim_is_reviewed_even_if_held():
    team = ["班尼特", "甲", "乙", "丙"]
    hand = planner._rotation_keys(dict(blocks=[["班尼特","E"], ["乙","E"], ["丙","待命"],
                                               ["甲","普攻x4"]], q_hold={"班尼特":"留给下一波"}), team)
    notes = rotation_audit.warnings(team, hand, dict(primary="甲",strategy="班尼特增攻"))
    assert any("班尼特未排Q" in x for x in notes)


@pytest.mark.parametrize("flat", [False,True])
def test_only_legacy_sustained_primary_with_unexplained_omission_expires(tmp_path, flat):
    mem = RotationMemory(tmp_path/"cache.json")
    key = signature("test", CTX, TEAM)
    hand = planner._rotation_keys(dict(blocks=DIRECT),TEAM)
    mem._write({key:list(hand) if flat else dict(keys=list(hand))})
    assert mem.lookup("test", CTX, TEAM) is None
    mem._write({key:dict(keys=list(hand), q_hold={"恰斯卡":"留给下一波","队外":"留给下一波"})})
    assert mem.lookup("test", CTX, TEAM).q_hold == {"恰斯卡":"留给下一波"}
    cast = list(hand) + ["恰斯卡 Q"]
    mem._write({key:cast if flat else dict(keys=cast)})
    assert mem.lookup("test", CTX, TEAM) == cast
    # Newly generated, otherwise legal hands are reusable even without optional explanations.
    mem.remember("test", CTX, TEAM, hand)
    assert mem.lookup("test", CTX, TEAM) == hand
    hand.q_hold = {"恰斯卡":"留给下一波","伊安珊":"假设未放"}
    mem.remember("test", CTX, TEAM, hand)
    assert mem.lookup("test", CTX, TEAM).q_hold == {"恰斯卡":"留给下一波"}
    alternate = dict(CTX,team_plan=dict(primary="阿蕾奇诺"))
    mem._write({signature("test", alternate, TEAM):list(hand)})
    assert mem.lookup("test", alternate, TEAM) == hand
