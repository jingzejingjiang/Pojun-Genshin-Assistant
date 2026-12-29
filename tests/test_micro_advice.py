"""No network or game input. The analyst is a local spy."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater.micro_advice import ask_micro


@pytest.fixture
def analyst():
    return SimpleNamespace(base_url="https://gateway.example.com", model="auto/deepseek-flash",
                           provider="custom", api_key="dummy", _request=Mock())


@pytest.mark.parametrize("answer,valid", [
    ('{"advice":"KEEP"}',True), ('{"advice":"AIM"}',True), ('{"advice":"REVIEW"}',True),
    ('{"advice":"REVIEW","keys":["Q"]}',False), ('{"advice":"E"}',False),
    ('{"advice":"AIM"',False), ('KEEP',False)])
def test_structured_review_parses_only_one_completed_enum(analyst,answer,valid):
    class Stream(SimpleNamespace):
        def _stream_request(self,body,*,timeout,on_content):
            assert body["stream"] and len(body["messages"])==1
            assert body["response_format"]=={"type":"json_object"}
            assert body["messages"][0]["role"]=="user"
            assert "private" not in str(body)
            on_content('{"advice":"AIM"}')
            return _reply(answer)
    api = Stream(**vars(analyst))
    payload = dict(observed_s=4,uid="private")
    if valid:
        assert ask_micro(api,payload)==json.loads(answer)["advice"]
    else:
        with pytest.raises(ValueError):
            ask_micro(api,payload)
    api._request.assert_not_called()


def _reply(text, finish="stop"):
    return {"choices": [{"message": {"content": text}, "finish_reason": finish}]}


@pytest.mark.parametrize("answer", ["KEEP", "REVIEW", "AIM"])
def test_one_short_request(analyst, answer):
    analyst._request.return_value = _reply(" " + answer + "\n")
    payload = dict(observed_s=8.22, issued={"E": 3, "普攻": 2}, confirmed={"甲 E": 2},
                   adjustments=2, comparable_samples=5, samples_with_hp_loss=3,
                   remaining_s=40, team=tuple("甲乙丙丁"), enemies=["熔岩游像·流燃体"],
                   uid="private", screenshot=object(), raw="do not send")
    assert ask_micro(analyst, payload) == answer
    analyst._request.assert_called_once()
    body, = analyst._request.call_args.args
    assert analyst._request.call_args.kwargs == {"timeout": 2}
    assert body["thinking"] == {"type": "disabled"}
    assert not body["stream"] and body["max_tokens"] <= 8
    assert "private" not in str(body) and "do not send" not in str(body)
    data = json.loads(body["messages"][1]["content"])
    assert data["issued"] == 5 and data["confirmed"] == 2
    assert data["team"] == list("甲乙丙丁") and data["remaining_s"] == 40
    assert data["enemies"] == payload["enemies"]
    assert "screenshot" not in data and isinstance(payload["issued"], dict)


@pytest.mark.parametrize("response", [
    _reply("KEEP", "length"), _reply("KEEP AIM"), _reply("review"), _reply("1 E"),
    _reply('{"advice":"KEEP"}'), _reply(None), None, {"choices": []}, {},
])
def test_reject_invalid_never_default(analyst, response):
    analyst._request.return_value = response
    with pytest.raises(ValueError):
        ask_micro(analyst, {"observed_s": 1})
    analyst._request.assert_called_once()


@pytest.mark.parametrize("bad", [
    {}, {"issued": {"E": -1}}, {"lowest_hp": float("nan")},
    {"remaining_s": 21, "team": ["UID 123456789"]}, {"observed_s": "data:image/png"},
])
def test_invalid_never_sent(analyst, bad):
    with pytest.raises(ValueError):
        ask_micro(analyst, bad)
    analyst._request.assert_not_called()


def test_reject_local(analyst):
    analyst.base_url = "http://localhost:8080"
    with pytest.raises(ValueError):
        ask_micro(analyst, {"observed_s": 1})
    analyst._request.assert_not_called()


def test_timeout_no_retry(analyst):
    analyst._request.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        ask_micro(analyst, {"observed_s": 21})
    analyst._request.assert_called_once()
