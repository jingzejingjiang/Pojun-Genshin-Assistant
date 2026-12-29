"""Offline gateway timing and privacy checks. Never open a network connection."""
import io
import json
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import pytest

from pojun.games.genshin_theater import deepseek_analyst as ds


@pytest.fixture
def gateway(monkeypatch):
    client = object.__new__(ds.DeepSeekTheaterAnalyst)
    client.api_key = "private-key"
    client.base_url = "https://private.invalid/v1"
    records = []
    client.set_transport_diagnostics(lambda event, **fields: records.append((event, fields)))
    # Use a separate deterministic clock for transport measurements only.
    ticks = iter(range(100))
    monkeypatch.setattr(ds.time, "perf_counter", lambda: next(ticks) / 100)
    return client, records


class Chunks(io.BytesIO):
    def read1(self, n):
        return self.readline(n)


def test_logical_request_metrics_ignore_blank_preview():
    from pojun.games.genshin_theater.request_time import compact_request

    class Stub:
        base_url = "https://example.invalid"
        model = "mock"

        def _stream_request(self, body, *, timeout, on_content):
            on_content("  ")
            assert "first_text_ms" not in metrics
            on_content("  next")
            assert "first_text_ms" in metrics
            return {}

    metrics = {}
    assert compact_request(Stub(), "", 2, 32, metrics) == {}


def test_heartbeat_and_hidden_deltas_do_not_count_as_visible_text(gateway):
    client, logs = gateway
    body = b':heartbeat\n' + b''.join(
        b'data: ' + json.dumps({"choices": [dict(index=index, delta=delta)]}).encode() + b'\n'
        for index, delta in [(0, {"reasoning_content": "private-thinking"}),
                             (0, {"content": "  "}), (1, {"content": "private-alt"}),
                             (0, {"content": "private-text"})]) + b'data: [DONE]\n'
    seen = []
    with patch.object(ds.urllib.request, "urlopen", return_value=Chunks(body)):
        client._stream_request({"model": "private-model"}, timeout=2,
                               on_content=lambda text: seen.append((text, ds.time.perf_counter())))
    assert seen == [("  ", .03), ("  private-text", .05)]
    assert logs == [("gateway_timing", dict(transport="sse", status="ok", headers_ms=10,
                                           first_body_ms=20, first_text_ms=40, elapsed_ms=60))]


@pytest.mark.parametrize("stream", [True, False])
def test_json_buffered_and_stream_fallback(gateway, stream):
    client, logs = gateway
    packet = {"choices": [{"message": {"content": "private-reply"}}]}
    data = json.dumps(packet, indent=2).encode()
    with patch.object(ds.urllib.request, "urlopen", return_value=Chunks(data)):
        result = (client._stream_request({}, timeout=2, on_content=lambda _: None) if stream
                  else client._request({}, timeout=2))
    assert result == packet
    assert logs == [("gateway_timing", dict(transport="stream_json" if stream else "json",
                                           status="ok", headers_ms=10, first_body_ms=20,
                                           first_text_ms=30, elapsed_ms=40))]


@pytest.mark.parametrize("exc,status", [
    (HTTPError("https://private.invalid", 429, "private-error", {}, None), "http_error"),
    (URLError(TimeoutError("private-error")), "timeout"),
    (URLError("private-error"), "network_error")])
def test_unobserved_stages_null_and_error_not_logged(gateway, exc, status):
    client, logs = gateway
    with patch.object(ds.urllib.request, "urlopen", side_effect=exc), pytest.raises(type(exc)):
        client._request({}, timeout=2)
    fields = logs[0][1]
    assert fields["status"] == status
    assert fields["headers_ms"] is fields["first_body_ms"] is fields["first_text_ms"] is None
    assert "private" not in str(logs)


def test_failure_after_first_body_and_writer_failure(gateway):
    client, logs = gateway
    with patch.object(ds.urllib.request, "urlopen", return_value=Chunks(b"data: invalid\n")), pytest.raises(ValueError):
        client._stream_request({}, timeout=2, on_content=lambda _: None)
    assert logs[0][1]["status"] == "response_error"
    assert logs[0][1]["first_body_ms"] == 20
    assert logs[0][1]["first_text_ms"] is None
    client.set_transport_diagnostics(lambda *args, **kwargs: 1 / 0)
    with patch.object(ds.urllib.request, "urlopen", return_value=io.BytesIO(b'{}')) as http:
        assert client._request({}, timeout=2) == {}
    http.assert_called_once()
