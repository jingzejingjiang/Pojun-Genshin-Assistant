"""A single complete team reply can prime the hand without a second online call."""
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import online_choice as planner


TEAM = list("甲乙丙丁")
RESERVE = list("甲乙丙戊")
FACTS = dict(available={n: {"vigor": 2} for n in TEAM + RESERVE}, compare_teams=True)


def response(team=TEAM, **fields):
    return dict(team=team, primary=team[-1], strategy="先增益，再打伤害",
                guide=["起手", "输出", "复核"], blocks=[[n, "E"] for n in team]) | fields


class Gateway:
    model = "test"
    provider = "custom"
    api_key = "example"
    base_url = "https://example.invalid/v1"
    _parse_json_content = staticmethod(json.loads)

    def __init__(self, reply):
        self.reply = reply
        self.requests = []

    def _stream_request(self, body, *, timeout, on_content):
        self.requests.append(body)
        assert timeout <= 12
        content = json.dumps(self.reply, ensure_ascii=False)
        on_content(content)
        return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}


def test_combined_reply_single_request_preserves_two_validated_hands():
    gateway = Gateway(response(candidate=response(RESERVE)))
    metrics = {}
    team, _, keys = planner.ask_team(gateway, FACTS, metrics, inline=True)
    assert team == TEAM and keys == [n + " E" for n in TEAM]
    assert keys.guide == ("起手", "输出", "复核")
    assert keys.candidate == dict(team=RESERVE, primary="戊", keys=[n + " E" for n in RESERVE])
    assert "blocks" not in metrics["candidate"]
    assert len(gateway.requests) == 1 and "blocks" in gateway.requests[0]["messages"][0]["content"]
    assert metrics["inline_rotation"] == "accepted"


@pytest.mark.parametrize("invalid, status", [
    (dict(team=TEAM, primary="丁"), "missing"),
    (response(primary=None), "missing_primary"),
    (response(blocks=[["甲", "E"]]), "invalid"),
    (response(blocks=[[n, "E"] for n in RESERVE]), "invalid"),
    (response(blocks=[[n, "E@10"] for n in TEAM]), "invalid"),
    (response(blocks=[[n, "待命" if n == "丁" else "E"] for n in TEAM]), "intent_conflict"),
    (response(blocks=[[n, "待命 " if n == "丁" else "E"] for n in TEAM]), "intent_conflict"),
])
def test_optional_hand_failure_keeps_team_without_repair(invalid, status):
    gateway = Gateway(invalid)
    metrics = {}
    team, _, keys = planner.ask_team(gateway, FACTS, metrics, inline=True)
    assert team == TEAM and not keys
    assert len(gateway.requests) == 1 and metrics["inline_rotation"] == status


def test_unsafe_reserve_does_not_remove_verified_hand(monkeypatch):
    def review(names, keys):
        return {"risks": ["触发冲突"]} if names == RESERVE else {}
    monkeypatch.setattr(planner, "_review_rotation", review)
    gateway = Gateway(response(candidate=response(RESERVE)))
    _, _, keys = planner.ask_team(gateway, FACTS, inline=True)
    assert keys == [n + " E" for n in TEAM] and not hasattr(keys, "candidate")
    gateway = Gateway(response(RESERVE))
    metrics = {}
    assert not planner.ask_team(gateway, FACTS, metrics, inline=True)[2]
    assert len(gateway.requests) == 1 and metrics["inline_rotation"] == "mechanic_conflict"


@pytest.mark.parametrize("valid, accepted", [(True, True), (False, False), (True, False)])
def test_publish_routes_through_session_with_fallback(valid, accepted):
    gateway = Gateway(response() if valid else response(blocks=[]))
    log = Mock()
    done = threading.Event()
    log.emit.side_effect = lambda key, **kw: done.set() if key in ("decision", "error") else None
    session = SimpleNamespace(
        analyst=gateway, _lock=threading.Lock(), _pending=None, _coach=Mock(),
        _accept_team_plan=Mock(), _prepare_team_rotation=Mock(),
        _prepare_inline_rotation=Mock(return_value=accepted))
    choices = planner.OnlineChoice(session, log)
    choices.submit("配队", FACTS, TEAM, "", {})
    assert done.wait(3)
    assert session._pending.squad == TEAM
    session._accept_team_plan.assert_called_once()
    assert session._accept_team_plan.call_args.args[1]["primary"] == "丁"
    assert session._prepare_inline_rotation.called == valid
    assert session._prepare_team_rotation.called == (not (valid and accepted))
    session._coach.set_online_rotation.assert_not_called()
    assert len(gateway.requests) == 1
