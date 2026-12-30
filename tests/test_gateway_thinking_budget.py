"""Use the real HTTP serializer and a local simulated gateway."""
import io
import json
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from pojun.games.genshin_theater import deepseek_analyst as ds, request_time as rt


def _packet(**delta):
    return b"data: " + json.dumps({"choices": [{"delta": delta}]}).encode() + b"\n"


_REASON = _packet(reasoning_content="secret")
_TEXT = _packet(content="{}")
_DONE = b"data: [DONE]\n"


@pytest.fixture
def gateway(monkeypatch):
    analyst = object.__new__(ds.DeepSeekTheaterAnalyst)
    analyst.base_url = "https://example.invalid/v1"
    analyst.model = "auto/deepseek-v4.1-flash"
    analyst.api_key = "secret"
    analyst.total_budget_s = 55
    analyst.planning_routes = {"thinking_off": True, "split": True}
    logs, sent, replies = [], [], []
    analyst.set_transport_diagnostics(lambda _, **fields: logs.append(fields))
    clock = SimpleNamespace(now=0)
    clock.monotonic = clock.perf_counter = lambda: clock.now
    monkeypatch.setattr(ds, "time", clock)
    monkeypatch.setattr(rt, "time", clock)

    class Stream(io.BytesIO):
        def read1(self, n):
            clock.now += 1
            return self.readline(n)

    def fake(request, **kwargs):
        sent.append(json.loads(request.data))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Stream(reply)

    monkeypatch.setattr(ds.urllib.request, "urlopen", fake)

    def ask():
        return rt.RequestTime().run(lambda: rt.compact_request(
            analyst, "secret", 12, 1200, stage="rotation"))

    return analyst, ask, logs, sent, replies


def test_exhausted_reasoning_never_retries_or_uses_whole_budget(gateway):
    analyst, ask, logs, sent, replies = gateway
    replies.append((_REASON + _packet(content="  ")) * 30)
    with pytest.raises(ds.GatewayResponseError) as error:
        ask()
    assert error.value.code == "reasoning_only"
    assert len(sent) == 1 and sent[0]["model"] == analyst.model
    assert sent[0]["thinking"] == {"type": "disabled"}
    assert sent[0]["enable_thinking"] is False and sent[0]["reasoning_effort"] == "none"
    assert logs[0]["elapsed_ms"] == 44000 and logs[0]["first_text_ms"] is None
    assert logs[0]["thinking_off"] and logs[0]["router_flag"] and logs[0]["reasoning_events"]
    assert "secret" not in str(logs)


def test_real_content_can_continue_past_reasoning_budget(gateway):
    _, ask, logs, _, replies = gateway
    replies.append(_REASON * 42 + _TEXT + b": heartbeat\n" * 3 + _DONE)
    assert ask()["choices"][0]["message"]["content"] == "{}"
    assert logs[0]["reasoning_events"] == 42 and logs[0]["first_text_ms"] == 43000
    assert logs[0]["elapsed_ms"] > 44000
    assert logs[0]["status"] == "ok"


def test_allow_thinking_respects_setting_and_original_budget(gateway):
    analyst, ask, logs, sent, replies = gateway
    analyst.planning_routes["thinking_off"] = False
    replies.append(_REASON * 49 + _TEXT + _DONE)
    ask()
    assert not {"thinking", "enable_thinking", "reasoning_effort"}.intersection(sent[0])
    assert logs[0]["first_text_ms"] == 50000


def test_auto_router_extension_rejection_retries_same_stream_once(gateway):
    analyst, ask, logs, sent, replies = gateway
    replies.extend([HTTPError(analyst.base_url, 422, "", {}, None), _TEXT + _DONE, _TEXT + _DONE])
    ask()
    ask()
    assert len(sent) == 3 and sent[0]["enable_thinking"] is False
    assert all("enable_thinking" not in request for request in sent[1:])
    assert all(request["stream"] and request["thinking"]["type"] == "disabled" for request in sent)
    assert [fields["router_flag"] for fields in logs] == [True, False, False]


def test_no_router_extension_for_native_model(gateway):
    analyst, ask, _, sent, replies = gateway
    analyst.model = "deepseek-v4.1-flash"
    replies.append(_TEXT + _DONE)
    ask()
    assert sent[0]["thinking"] == {"type": "disabled"}
    assert "enable_thinking" not in sent[0]


def test_choice_empty_stream_retries_once_without_changing_model(gateway):
    analyst, _, logs, sent, replies = gateway
    replies.extend([_REASON + _DONE, _TEXT + _DONE])
    rt.RequestTime().run(lambda: rt.compact_request(analyst, "cards", 12, 1536, stage="choice"))
    assert len(sent)==2 and sent[0]["model"] == sent[1]["model"]
    assert sent[1]["max_tokens"]>sent[0]["max_tokens"]
    assert all(r["enable_thinking"] is False for r in sent)
    replies.extend([_REASON + _DONE]*2)
    with pytest.raises(ds.GatewayResponseError, match="未返回正文"):
        rt.compact_request(analyst,"cards",12,1536,stage="choice")
    assert len(sent)==4


@pytest.mark.parametrize("code", [401, 429, 503])
def test_no_retry_for_unrelated_failure(gateway, code):
    analyst, ask, _, sent, replies = gateway
    replies.append(HTTPError(analyst.base_url, code, "", {}, None))
    with pytest.raises(HTTPError):
        ask()
    assert len(sent) == 1


def test_review_empty_stream_allows_single_budgeted_retry(gateway):
    analyst, _, _, sent, replies = gateway
    replies.extend([_REASON + _DONE, _TEXT + _DONE])
    timer=rt.RequestTime("战斗复盘",budget_s=10)
    timer.run(lambda: rt.compact_request(analyst, "review", 10, 1000, stage="rotation"))
    assert len(sent)==2 and sent[1]["max_tokens"]>sent[0]["max_tokens"]


def test_router_and_stream_rejections_cannot_loop(gateway):
    analyst, ask, _, sent, replies = gateway
    replies.extend(HTTPError(analyst.base_url, 422, "", {}, None) for _ in range(3))
    with pytest.raises(HTTPError):
        ask()
    assert [p["stream"] for p in sent] == [True, True, False]
    assert [p.get("enable_thinking") for p in sent] == [False, None, None]
    assert not hasattr(analyst, "_no_thinking_flag_for")
