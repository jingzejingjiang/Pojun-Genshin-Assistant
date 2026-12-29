from http.client import IncompleteRead
import io
from urllib.error import HTTPError, URLError
from unittest.mock import patch
import pytest
from pojun.games.genshin_theater import deepseek_analyst as ds


@pytest.fixture
def gateway():
    client = object.__new__(ds.DeepSeekTheaterAnalyst)
    client.base_url = "https://private.invalid/v1"
    client.api_key = "private-credentials"
    logs = []
    client.set_transport_diagnostics(lambda event, **fields: logs.append(fields))
    return client, logs


reason = b'data: {"choices":[{"delta":{"reasoning_content":"private-idea"}}]}\n'
visible = b'data: {"choices":[{"delta":{"content":"private-answer"}}]}\n'


@pytest.mark.parametrize("data,expected,reason_count,content_count", [
    (b"", "empty_response", 0, 0),
    (b"data: [DONE]\n", "empty_response", 0, 0),
    (b"unexpected private header", "invalid_event", 0, 0),
    (b"data: {private-message}\n", "invalid_json", 0, 0),
    (b'data: {"choices":{}}\n', "invalid_packet", 0, 0),
    (b'data: {"error":{"code":"private-code"}}\n', "provider_error", 0, 0),
    (reason + reason + b'data: [DONE]\n', "reasoning_only", 2, 0),
    (reason + visible, "stream_interrupted", 1, 1),
    (reason + visible + b'data: error\n', "invalid_json", 1, 1),
])
def test_stream(gateway, data, expected, reason_count, content_count):
    client, logs = gateway
    with patch.object(ds.urllib.request, "urlopen", return_value=io.BytesIO(data)), pytest.raises(ValueError) as err:
        client._stream_request({}, timeout=3, on_content=lambda txt: None)
    assert ds.gateway_error_code(err.value) == logs[0]["error_code"] == expected
    assert logs[0]["body_bytes"] == len(data)
    assert logs[0]["reasoning_events"] == reason_count
    assert logs[0]["content_events"] == content_count
    assert "private" not in str(logs) + str(err.value)


@pytest.mark.parametrize("limit,code", [("_CONTENT_LIMIT","content_limit"),("_STREAM_LIMIT","body_limit")])
def test_limits(gateway, limit, code):
    client, logs = gateway
    with patch.object(ds, limit, 3), patch.object(ds.urllib.request, "urlopen", return_value=io.BytesIO(visible)), pytest.raises(ValueError):
        client._stream_request({}, timeout=3, on_content=lambda txt: None)
    assert logs[0]["error_code"] == code
    assert logs[0]["body_bytes"] == (4 if limit == "_STREAM_LIMIT" else len(visible))


@pytest.mark.parametrize("exc,code", [
    (HTTPError("https://private.invalid", 429, "private-error", {}, None), "http_error"),
    (IncompleteRead(b"private"), "stream_interrupted"),
    (URLError(TimeoutError("private")), "timeout"),
    (ConnectionResetError("private"), "stream_interrupted"),
    (URLError("private"), "network_error"),
])
def test_transport(gateway, exc, code):
    client, logs = gateway
    with patch.object(ds.urllib.request, "urlopen", side_effect=exc), pytest.raises(type(exc)):
        client._stream_request({}, timeout=3, on_content=lambda txt: None)
    assert logs[0]["error_code"] == code
    assert "private" not in str(logs)


def test_malformed_json(gateway):
    client, logs = gateway
    data = b"private-json"
    with patch.object(ds.urllib.request, "urlopen", return_value=io.BytesIO(data)), pytest.raises(ValueError):
        client._request({}, timeout=3)
    assert logs[0]["error_code"] == "invalid_json"
    assert "private" not in str(logs)
