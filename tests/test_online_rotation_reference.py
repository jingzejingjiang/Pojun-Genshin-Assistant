"""Historical layouts are only examples. No reply means no executable hand."""
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import online_choice as online
from pojun.games.genshin_theater.rotation_memory import RotationMemory


TEAM = list("甲乙丙丁")
CONTEXT = dict(act=3, team_plan={"primary":"丁"}, enemies=["目标"], objective="击败所有敌人")
BLOCKS = [["甲","E"],["丙","待命"],["乙","E"],["丁","普攻x4","Q"]]
POLICY = {"甲":{"mode":"damage","enemy":35}}
OLD = dict(blocks=BLOCKS, q_policy=POLICY, burst_if=[45,6], guide=["历史内容"])


def template(tmp_path):
    mem = RotationMemory(tmp_path/"rotations.json", 46)
    hand = online._rotation_keys(OLD, TEAM)
    mem.remember("m", CONTEXT, TEAM, hand)
    return mem.template_reference(TEAM,dict(CONTEXT,act=4),model="m")


def test_verified_template_reaches_first_turn_but_never_replaces_reply(monkeypatch,tmp_path):
    ref = template(tmp_path)
    assert ref and ref["q_policy"] == POLICY
    gateway = Mock(return_value=dict(blocks=[["甲","待命"],["乙","E"],["丙","E"],["丁","普攻x5"]]))
    monkeypatch.setattr(online,"_ask_json",gateway)
    context = dict(CONTEXT,act=4,template_reference=ref)
    result = online.ask_rotation(None,TEAM,context)
    _, prompt, data = gateway.call_args.args
    assert "复核" in prompt and "template_reference" in data and "reference" not in data
    assert data["template_reference"]["blocks"][0] == ["甲","E","Q"]
    assert data["template_reference"]["burst_if"] == [45,6]
    assert "template_reference" not in data["context"] and "历史内容" not in str(data)
    assert gateway.call_count == 1 and result[-1] == "丁 普攻x5"
    assert not result.q_policy and result.burst_if is None
    assert context["template_reference"] == ref


def test_copying_actions_cannot_drop_conditions(monkeypatch,tmp_path):
    ref = template(tmp_path)
    gateway = Mock(return_value=dict(blocks=[["甲","E","Q"],*BLOCKS[1:]]))
    monkeypatch.setattr(online,"_ask_json",gateway)
    with pytest.raises(ValueError, match="模板"):
        online.ask_rotation(None,TEAM,dict(CONTEXT,template_reference=ref))


def test_fast_repair_does_not_resend_template(monkeypatch,tmp_path):
    ref = template(tmp_path)
    monkeypatch.setattr(online,"fast_requests",lambda _: True)
    gateway = Mock(side_effect=[dict(blocks=[]),OLD])
    monkeypatch.setattr(online,"_ask_json",gateway)
    result = online.ask_rotation(None,TEAM,dict(CONTEXT,template_reference=ref))
    assert result.q_policy == POLICY
    assert "template_reference" in gateway.call_args_list[0].args[2]
    assert "template_reference" not in gateway.call_args_list[1].args[2]


def test_reference_reaches_compact_request_without_duplicate_layout(monkeypatch,tmp_path):
    ref = template(tmp_path)
    gateway = Mock(return_value=OLD)
    monkeypatch.setattr(online,"_ask_json",gateway)
    online.ask_rotation(None,TEAM,dict(CONTEXT,template_reference=ref))
    compact = Mock()
    monkeypatch.setattr(online,"compact_request",compact)
    online._stream_rotation(None,gateway.call_args.args[2],12)
    content = compact.call_args.args[1]
    assert "复核" in content and '"template_reference"' in content
    assert '"output"' not in content and '"actions"' not in content
    assert '"burst_if":[45,6]' in content and '"enemy":35' in content


def test_invalid_or_foreign_history_uses_only_four_named_rows(monkeypatch):
    gateway = Mock(return_value=OLD)
    monkeypatch.setattr(online,"_ask_json",gateway)
    bad = dict(primary="甲",actions=["甲 E","乙 E","丙 E","丁 普攻x2"],debug="私有诊断")
    online.ask_rotation(None,TEAM,dict(CONTEXT,template_reference=bad))
    _, _, data = gateway.call_args.args
    assert "私有诊断" not in str(data) and "template_reference" not in data
    assert data["output"]["blocks"] == [[n] for n in TEAM]
    fast = Mock()
    monkeypatch.setattr(online,"compact_request",fast)
    online._stream_rotation(None,data,12)
    message = fast.call_args.args[1]
    assert '"output":{"blocks":[["甲"],["乙"],["丙"],["丁"]]}' in message
    assert "q_policy" in message and "output.blocks" in message
