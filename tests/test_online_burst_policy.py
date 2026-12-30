"""An explicit grant is necessary to add an optional Q to a materialized hand."""
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import burst_policy as policy, online_choice as online


TEAM = list("甲乙丙丁")
BLOCKS = [["甲","E"],["乙","E","Q"],["丙","重击@3"],["丁","待命"]]
GRANTS = {"甲":{"mode":"heal","hp":40}, "乙":{"mode":"buff"},
          "丙":{"mode":"finish","enemy":25,"left":6}}


def parse(raw, blocks=BLOCKS, **fields):
    return online._rotation_keys(dict(blocks=blocks,q_policy=raw,**fields), TEAM)


def test_optional_grants_expand_once_without_reordering_other_visits():
    keys = parse(GRANTS)
    assert list(keys) == ["甲 E","甲 Q","乙 E","乙 Q","丙 重击@3","丙 Q","丁 待命"]
    assert online._valid_rotation(TEAM, keys)
    assert keys.q_policy == GRANTS
    assert keys.q_policy["甲"] is not GRANTS["甲"]
    assert policy.validate(TEAM, keys, GRANTS) == GRANTS
    assert policy.compile_actions(TEAM, keys, GRANTS) == (list(keys), GRANTS)
    assert not parse(GRANTS, q_hold={"甲":"保留自疗"})
    original = online._rotation_keys(dict(blocks=BLOCKS), TEAM)
    assert original.q_policy == {}
    assert original == ["甲 E","乙 E","乙 Q","丙 重击@3","丁 待命"]
    with pytest.raises(ValueError):
        policy.validate(TEAM, original, GRANTS)


@pytest.mark.parametrize("raw", [
    None, [], False, {"甲":None}, {"甲":"damage"}, {"甲":{"mode":[]}}, {"甲":{}},
    {"戊":{"mode":"damage"}}, {"丁":{"mode":"damage"}}, {"甲":{"mode":"buff"}},
    {"甲":{"mode":"must"}}, {"甲":{"mode":"resource","hp":40}},
    {"甲":{"mode":"heal","left":10}}, {"甲":{"mode":"finish","hp":10}},
    {"乙":{"mode":"must","hp":30}}, {"乙":{"mode":"buff","hp":None}},
    {"乙":{"mode":"heal","hp":1.0}}, {"乙":{"mode":"heal","hp":False}},
    {"乙":{"mode":"damage","hp":0}}, {"乙":{"mode":"damage","enemy":101}},
    {"乙":{"mode":"finish","left":31}}, {"乙":{"mode":"resource","enemy":10}},
    {"乙":{"mode":"buff","unknown":0}}, {"乙":{"mode":"unknown"}},
])
def test_bad_grants_never_fall_back_to_unconditional_explicit_q(raw):
    assert not parse(raw)


def test_reject_multi_visit_unsafe_position_and_duplicated_casts():
    raw = {"甲":{"mode":"damage"}}
    assert not parse(raw, BLOCKS + [["甲","重击@3"]])
    for block in (["甲","Q"], ["甲","QE"], ["甲","Q","E"], ["甲","EQ","Q"],
                  ["甲","E","Q","普攻x1"], ["甲","普攻@0.4~1"]):
        assert not parse(raw,[block,*BLOCKS[1:]])
    assert parse(raw,[["甲","EQ"],*BLOCKS[1:]])
    assert parse({"甲":{"mode":"must"}},[["甲","QE"],*BLOCKS[1:]])
    assert parse({"乙":{"mode":"resource","left":7}})
    assert not parse(raw,[["甲"]+["E"]*12,*BLOCKS[1:]])


def test_no_optional_shape_or_reset_action_except_explicit_safe_resource():
    for n in ("阿蕾奇诺","赛诺","玛薇卡","丝柯克"):
        with pytest.raises(ValueError):
            policy.compile_actions([n,*TEAM[1:]], [f"{n} E",f"{n} 普攻x3","乙 E","丙 E","丁 待命"],
                                   {n:{"mode":"damage"}})
    team = ["阿蕾奇诺",*TEAM[1:]]
    resource = {team[0]:{"mode":"resource","hp":40,"left":6}}
    keys = ["阿蕾奇诺 E","乙 E","丙 E","丁 待命","阿蕾奇诺 重击@1","阿蕾奇诺 普攻x6","阿蕾奇诺 Q"]
    assert policy.validate(team,keys,resource) == resource
    with pytest.raises(ValueError):
        policy.validate(team,["阿蕾奇诺 EQ",*keys[1:4]],resource)
    with pytest.raises(ValueError):
        policy.validate(team,keys,{team[0]:{"mode":"damage"}})


def test_no_double_authorization_for_terminal_legacy_burst():
    blocks = [*BLOCKS[:2],["丙","重击@3","Q"],BLOCKS[-1]]
    assert not parse(GRANTS,blocks,burst_if=[50,7])
    assert online._valid_rotation(TEAM,parse({"甲":{"mode":"damage"}},blocks,burst_if=[50,7]))


def test_invalid_policy_is_not_retried_as_plain_actions(monkeypatch):
    gateway = Mock(return_value=dict(blocks=BLOCKS,q_policy={"乙":{"mode":"heal"}}))
    monkeypatch.setattr(online,"_ask_json",gateway)
    with pytest.raises(ValueError,match="授权"):
        online.ask_rotation(None,TEAM,{})
    assert gateway.call_count == 1


@pytest.mark.parametrize("grant", [{"mode":"heal","hp":40}, None, {"mode":"must"}])
def test_fast_repair_requires_revalidated_explicit_q(monkeypatch, grant):
    invalid = dict(blocks=BLOCKS,q_policy={"乙":{"mode":"heal"}})
    reply = dict(blocks=BLOCKS)
    if grant:
        reply["q_policy"] = {"乙":grant}
    gateway = Mock(side_effect=[invalid, reply])
    monkeypatch.setattr(online, "_ask_json", gateway)
    monkeypatch.setattr(online, "fast_requests", lambda _: True)
    if grant and grant["mode"] == "heal":
        hand = online.ask_rotation(None,TEAM,{})
        assert hand.q_policy == reply["q_policy"]
    else:
        with pytest.raises(ValueError, match="复核后Q授权"):
            online.ask_rotation(None,TEAM,{})
    assert gateway.call_count == 2
    assert "条件" in gateway.call_args.args[2]["risks"][0]


def test_battle_patch_preserves_policy_and_does_not_grant_extra_cast(monkeypatch):
    hand = parse({"乙":{"mode":"buff"}})
    gateway = Mock(return_value={"moves":{"甲":"EQ"}})
    monkeypatch.setattr(online,"_ask_json",gateway)
    facts = dict(combat_feedback=dict(unplanned_ready_ms={"甲 Q":1500}))
    patched = online.review_bursts(None,TEAM,facts,hand)
    assert patched.q_policy == hand.q_policy and patched.q_policy["乙"] is not hand.q_policy["乙"]
    assert gateway.call_args.args[2]["q_policy"] == hand.q_policy


def test_approved_alternative_keeps_grants():
    hand = parse({})
    other = dict(blocks=BLOCKS,q_policy=GRANTS)
    online._attach_comparison(hand,dict(alternative=other),TEAM,{"simulate_candidates":True},None)
    assert hand.alternative.q_policy == GRANTS
