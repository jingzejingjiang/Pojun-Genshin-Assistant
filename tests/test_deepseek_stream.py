import io
import json
from unittest.mock import patch

import pytest

from pojun.games.genshin_theater import deepseek_analyst as ds


@pytest.fixture
def client():
    client = object.__new__(ds.DeepSeekTheaterAnalyst)
    client.api_key = "test-only"
    client.base_url = "https://gateway.example.org/v1"
    return client


def event(delta, reason=None, index=0):
    data = {"model": "mock", "choices": [{"index": index, "finish_reason": reason, "delta": delta}]}
    return ("data: " + json.dumps(data, ensure_ascii=False) + "\r\n\r\n").encode()


class Split(io.BytesIO):
    def read1(self, n):
        return super().read(min(5, n))


def test_visible_cumulative_across_split_utf8_and_usage(client):
    events = (b"\xef\xbb\xbf:heartbeat\r\n\r\n" + event({"role": "assistant", "content": None})
              + event({"reasoning_content": "internal"}) + event({"content": "other"}, index=1)
              + event({"content": "甲"}) + event({"content": "乙"}, "stop")
              + b'data: {"choices":[],"usage":{"completion_tokens":4}}\n\ndata: [DONE]\n\n')
    body, seen = {"model": "mock", "stream": False}, []
    stream = Split(events)
    with patch.object(ds.urllib.request, "urlopen", return_value=stream) as http:
        result = client._stream_request(body, timeout=1, on_content=seen.append)
    http.assert_called_once()
    request = http.call_args.args[0]
    assert request.full_url == "https://gateway.example.org/v1/chat/completions"
    assert json.loads(request.data)["stream"] is True and not body["stream"]
    assert "text/event-stream" in request.get_header("Accept")
    assert request.has_header("Authorization")
    assert stream.closed and seen == ["甲", "甲乙"]
    assert result["choices"][0]["message"] == {"role": "assistant", "content": "甲乙"}
    assert result["choices"][0]["finish_reason"] == "stop"
    assert result["usage"]["completion_tokens"] == 4
    assert "internal" not in str(result)


def test_plain_json_and_regular_request_share_protocol(client):
    seen = []
    packet = {"choices": [{"message": {"content": "ok", "role": "assistant"}, "finish_reason": "stop"}]}
    data = json.dumps(packet, indent=2).encode()
    with patch.object(ds.urllib.request, "urlopen", side_effect=[Split(data), io.BytesIO(data)]) as http:
        result = client._stream_request({}, timeout=1, on_content=seen.append)
        assert client._request({}, timeout=2) == packet == result
    assert http.call_args.args[0].get_header("Accept") == "application/json"
    assert seen == ["ok"]


@pytest.mark.parametrize("data", [
    b"", b"data: [DONE]\n", b"data: malformed\n", b'data: {"error":{"message":"private"}}\n',
    b"not-sse", b'{"choices":[]}', event({"content": "incomplete"}), event({"content": [12]}),
    event({"reasoning_content": "private"}, "stop"),
])
def test_reject_empty_malformed_and_incomplete(client, data):
    with patch.object(ds.urllib.request, "urlopen", return_value=Split(data)):
        with pytest.raises(ValueError) as exc:
            client._stream_request({}, timeout=1, on_content=lambda _: None)
    assert "private" not in str(exc.value) and client.api_key not in str(exc.value)


def test_length_and_done_markers(client):
    with patch.object(ds.urllib.request, "urlopen", return_value=Split(event({"content": "x"}, "length"))):
        response = client._stream_request({}, timeout=1, on_content=lambda _: None)
    assert response["choices"][0]["finish_reason"] == "length"


def test_terminal_null_delta_and_hidden_fields(client):
    stream = Split(event({"content": "ready"}) + event(None, "stop"))
    seen = []
    with patch.object(ds.urllib.request, "urlopen", return_value=stream):
        response = client._stream_request({}, timeout=1, on_content=seen.append)
    assert seen == ["ready"] and response["choices"][0]["finish_reason"] == "stop"
    raw = {"choices": [{"message": {"content": "ready", "reasoning_content": "private"}}]}
    with patch.object(ds.urllib.request, "urlopen", return_value=Split(json.dumps(raw).encode())):
        plain = client._stream_request({}, timeout=1, on_content=seen.append)
    assert plain == {"choices": [{"message": {"content": "ready"}}]}
    assert seen == ["ready", "ready"]


def test_reject_credential_in_url_before_request(client):
    client.base_url = "https://user:private@demo.example.com/v1"
    with patch.object(ds.urllib.request, "urlopen") as http, pytest.raises(ValueError) as exc:
        client._stream_request({}, timeout=1, on_content=lambda _: None)
    http.assert_not_called()
    assert "private" not in str(exc.value)


def test_stream_deadline_and_size(client):
    with patch.object(ds.urllib.request, "urlopen", return_value=Split(b":keepalive\n" * 10)), \
         patch.object(ds.time, "monotonic", side_effect=[0, 0.1, 0.3, 1.1]):
        with pytest.raises(TimeoutError):
            client._stream_request({}, timeout=1, on_content=lambda _: None)
    with patch.object(ds.urllib.request, "urlopen", return_value=Split(b" " * 40)), \
         patch.object(ds, "_STREAM_LIMIT", 30):
        with pytest.raises(ValueError):
            client._stream_request({}, timeout=1, on_content=lambda _: None)
    with patch.object(ds.urllib.request, "urlopen", return_value=Split(event({"content":"long"}, "stop"))), \
         patch.object(ds, "_CONTENT_LIMIT", 2):
        with pytest.raises(ValueError):
            client._stream_request({}, timeout=1, on_content=lambda _: None)
