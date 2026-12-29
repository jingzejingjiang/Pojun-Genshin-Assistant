"""Offline unit tests for sidecar_agent.py using mock LLM clients and temp fixtures."""

from __future__ import annotations

import json
from email.message import Message
import io
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.sidecar import sidecar_agent as sa


class MockLLMClient:
    """Deterministic scripted OpenAI-compatible mock client."""

    def __init__(self, responses: list[dict | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def complete(self, *, messages, tools, timeout_seconds):
        self.calls.append(
            {
                "messages_len": len(messages),
                "tool_names": [t["function"]["name"] for t in tools],
                "timeout_seconds": timeout_seconds,
            }
        )
        if not self._responses:
            raise AssertionError("MockLLMClient ran out of scripted responses")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _tool_call_msg(call_id: str, name: str, args: dict) -> dict:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(args, ensure_ascii=False),
                            },
                        }
                    ],
                }
            }
        ]
    }


def _final_json_msg(payload: dict) -> dict:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": json.dumps(payload, ensure_ascii=False),
                }
            }
        ]
    }


class TestSidecarAgent(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

        self.season_path = self.root / "season_test.json"
        self.season_path.write_text(
            json.dumps(
                {
                    "season_id": "test-season-001",
                    "elements": ["火", "雷", "风"],
                    "acts": {
                        "1": {"boss": "test_boss_alpha", "recommended_tag": "overload"}
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        self.db_path = self.root / "accounts.db"
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "CREATE TABLE roster (char_name TEXT PRIMARY KEY, element TEXT, level INTEGER)"
        )
        conn.executemany(
            "INSERT INTO roster (char_name, element, level) VALUES (?, ?, ?)",
            [
                ("Unit_A", "火", 90),
                ("Unit_B", "雷", 90),
                ("Unit_C", "风", 80),
            ],
        )
        conn.commit()
        conn.close()

        self.config = sa.SidecarConfig(
            season_json_path=str(self.season_path),
            accounts_db_path=str(self.db_path),
            allowed_data_roots=(str(self.root),),
            max_steps=4,
            timeout_seconds=10.0,
            allow_network=False,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_happy_path_reads_all_three_whitelisted_tools(self) -> None:
        def fake_wiki(url: str, timeout: float, max_bytes: int) -> str:
            return "<html><style>.x{}</style><body><p>Overload reaction note for Act 1.</p></body></html>"

        mock = MockLLMClient(
            [
                _tool_call_msg("c1", "read_season_json", {"key": "acts"}),
                _tool_call_msg(
                    "c2",
                    "query_accounts_db",
                    {"action": "query", "sql": "SELECT char_name, element FROM roster ORDER BY char_name"},
                ),
                _tool_call_msg(
                    "c3",
                    "fetch_wiki_summary",
                    {"url": "https://wiki.biligame.com/ys/test", "max_chars": 200},
                ),
                _final_json_msg(
                    {
                        "short_advice": {
                            "headline": "第1幕优先触发超载",
                            "recommended_team": ["Unit_A", "Unit_B", "Unit_C"],
                            "card_priority": ["反应增益"],
                            "key_reason": "匹配当前赛季 JSON 与本地 roster",
                        },
                        "details": {
                            "reasoning_summary": "已核对赛季配置、数据库名册与百科摘要。",
                            "warnings": [],
                            "sources_used": ["season_test.json", "accounts.db", "wiki.biligame.com"],
                        },
                    }
                ),
            ]
        )
        req = sa.SidecarRequest(query="第一幕怎么配队？", act=1, screen_state="act_select")
        res = sa.run_sidecar_once(req, self.config, mock, wiki_fetcher=fake_wiki)

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["trace"]["exit_code"], 0)
        self.assertEqual(res["trace"]["steps_used"], 4)
        self.assertEqual(len(res["trace"]["tool_calls"]), 3)
        self.assertTrue(all(c["ok"] for c in res["trace"]["tool_calls"]))
        self.assertEqual(res["short_advice"]["recommended_team"], ["Unit_A", "Unit_B", "Unit_C"])
        self.assertIn("accounts.db", res["details"]["sources_used"])

    def test_max_steps_stops_runaway_agent(self) -> None:
        mock = MockLLMClient(
            [
                _tool_call_msg("c1", "read_season_json", {"key": "season_id"}),
                _tool_call_msg("c2", "read_season_json", {"key": "elements"}),
                _tool_call_msg("c3", "read_season_json", {"key": "acts"}),
                _tool_call_msg("c4", "query_accounts_db", {"action": "tables"}),
            ]
        )
        req = sa.SidecarRequest(query="无限循环测试")
        res = sa.run_sidecar_once(req, self.config, mock)
        self.assertEqual(res["status"], "max_steps_reached")
        self.assertEqual(res["trace"]["steps_used"], 4)
        self.assertEqual(res["trace"]["exit_code"], 2)

    def test_duplicate_tool_call_triggers_loop_breaker(self) -> None:
        mock = MockLLMClient(
            [
                _tool_call_msg("c1", "read_season_json", {"key": "acts"}),
                _tool_call_msg("c2", "read_season_json", {"key": "acts"}),
            ]
        )
        req = sa.SidecarRequest(query="重复调用测试")
        res = sa.run_sidecar_once(req, self.config, mock)
        self.assertEqual(res["status"], "loop_detected")
        self.assertEqual(res["trace"]["exit_code"], 3)

    def test_timeout_budget_stops_execution(self) -> None:
        times = iter([0.0, 0.2, 12.0, 12.1])
        mock = MockLLMClient([_tool_call_msg("c1", "read_season_json", {"key": "acts"})])
        req = sa.SidecarRequest(query="超时测试")
        res = sa.run_sidecar_once(req, self.config, mock, clock=lambda: next(times))
        self.assertEqual(res["status"], "timeout")
        self.assertEqual(res["trace"]["exit_code"], 124)

    def test_blocks_non_whitelisted_tool(self) -> None:
        mock = MockLLMClient(
            [
                _tool_call_msg("c1", "write_game_file", {"path": "C:/game/config.ini"}),
                _final_json_msg(
                    {
                        "short_advice": {
                            "headline": "拒绝写操作",
                            "recommended_team": [],
                            "card_priority": [],
                            "key_reason": "仅允许只读工具",
                        },
                        "details": {"reasoning_summary": "", "warnings": ["write_game_file rejected"], "sources_used": []},
                    }
                ),
            ]
        )
        res = sa.run_sidecar_once(sa.SidecarRequest(query="改游戏文件"), self.config, mock)
        self.assertEqual(res["status"], "ok")
        self.assertFalse(res["trace"]["tool_calls"][0]["ok"])
        self.assertIn("not in the read-only whitelist", res["trace"]["tool_calls"][0]["error"])

    def test_blocks_sql_writes_and_multi_statements(self) -> None:
        executor = sa.ReadOnlyToolExecutor(self.config)
        for bad_sql in (
            "DELETE FROM roster",
            "DROP TABLE roster",
            "INSERT INTO roster VALUES ('X', '冰', 1)",
            "SELECT * FROM roster; DROP TABLE roster",
            "PRAGMA table_info(roster)",
            "ATTACH DATABASE 'evil.db' AS evil",
        ):
            with self.assertRaises(sa.SidecarError):
                executor.execute("query_accounts_db", {"action": "query", "sql": bad_sql}, 5.0)

        # Confirm database remained untouched.
        res = executor.execute(
            "query_accounts_db",
            {"action": "query", "sql": "SELECT COUNT(*) AS cnt FROM roster"},
            5.0,
        )
        self.assertEqual(res["rows"][0]["cnt"], 3)

    def test_blocks_path_traversal_outside_allowed_roots(self) -> None:
        executor = sa.ReadOnlyToolExecutor(self.config)
        with self.assertRaises(sa.SidecarError):
            executor.execute("read_season_json", {"path": "/etc/passwd"}, 5.0)

    def test_blocks_ssrf_and_non_allowlisted_wiki_hosts(self) -> None:
        executor = sa.ReadOnlyToolExecutor(self.config)
        for bad_url in (
            "http://wiki.biligame.com/ys/test",
            "https://127.0.0.1/secret",
            "https://localhost/admin",
            "https://evil.example.com/payload",
        ):
            with self.assertRaises(sa.SidecarError):
                executor.execute("fetch_wiki_summary", {"url": bad_url}, 5.0)

    def test_surfaces_real_llm_errors_without_fake_fallback(self) -> None:
        mock = MockLLMClient([sa.SidecarError("LLM HTTP 401: invalid api key")])
        res = sa.run_sidecar_once(sa.SidecarRequest(query="查攻略"), self.config, mock)
        self.assertEqual(res["status"], "error")
        self.assertIsNone(res["short_advice"])
        self.assertIn("401", res["error"])
        self.assertEqual(res["trace"]["exit_code"], 1)

    def test_cli_subprocess_exits_cleanly_on_missing_config(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parent.parent / "pojun" / "sidecar" / "sidecar_agent.py"),
                "--query",
                "test",
                "--no-network",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout.strip())
        self.assertEqual(payload["status"], "error")
        self.assertIsNone(payload["short_advice"])
        self.assertIn("Missing LLM base_url", payload["error"])

    def test_llm_client_retries_429_respecting_retry_after(self) -> None:
        sleeps: list[float] = []
        now = [0.0]

        def fake_sleep(sec: float) -> None:
            sleeps.append(sec)
            now[0] += sec

        hdrs = Message()
        hdrs["retry-after"] = "1.2"
        err_429 = urllib.error.HTTPError(
            "https://example.invalid/v1/chat/completions",
            429,
            "Too Many Requests",
            hdrs,
            io.BytesIO(b"rate limited"),
        )
        ok_body = json.dumps({"choices": [{"message": {"role": "assistant", "content": "{}"}}]}).encode("utf-8")

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return ok_body

        client = sa.OpenAICompatClient(
            base_url="https://example.invalid/v1",
            api_key="test-key",
            model="test-model",
            clock=lambda: now[0],
            sleep_fn=fake_sleep,
        )
        with mock.patch("urllib.request.urlopen", side_effect=[err_429, _FakeResp()]) as m_open:
            data = client.complete(messages=[], tools=[], timeout_seconds=10.0)

        self.assertIn("choices", data)
        self.assertEqual(m_open.call_count, 2)
        self.assertEqual(sleeps, [1.2])

    def test_llm_client_retries_503_exponential_backoff_capped_at_2(self) -> None:
        sleeps: list[float] = []
        now = [0.0]

        def fake_sleep(sec: float) -> None:
            sleeps.append(sec)
            now[0] += sec

        def _make_503():
            return urllib.error.HTTPError(
                "https://example.invalid/v1/chat/completions",
                503,
                "Service Unavailable",
                Message(),
                io.BytesIO(b"busy"),
            )

        client = sa.OpenAICompatClient(
            base_url="https://example.invalid/v1",
            api_key="test-key",
            model="test-model",
            retry_base_seconds=0.5,
            clock=lambda: now[0],
            sleep_fn=fake_sleep,
        )
        with mock.patch("urllib.request.urlopen", side_effect=[_make_503(), _make_503(), _make_503()]) as m_open:
            with self.assertRaises(sa.SidecarError) as ctx:
                client.complete(messages=[], tools=[], timeout_seconds=10.0)

        self.assertIn("LLM HTTP 503", str(ctx.exception))
        self.assertEqual(m_open.call_count, 3)
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_llm_client_skips_retry_when_retry_after_exceeds_timeout(self) -> None:
        sleeps: list[float] = []
        hdrs = Message()
        hdrs["Retry-After"] = "30"
        err_429 = urllib.error.HTTPError(
            "https://example.invalid/v1/chat/completions",
            429,
            "Too Many Requests",
            hdrs,
            io.BytesIO(b"rate limited"),
        )
        client = sa.OpenAICompatClient(
            base_url="https://example.invalid/v1",
            api_key="test-key",
            model="test-model",
            clock=lambda: 0.0,
            sleep_fn=sleeps.append,
        )
        with mock.patch("urllib.request.urlopen", side_effect=[err_429]) as m_open:
            with self.assertRaises(sa.SidecarError) as ctx:
                client.complete(messages=[], tools=[], timeout_seconds=5.0)

        self.assertIn("LLM HTTP 429", str(ctx.exception))
        self.assertEqual(m_open.call_count, 1)
        self.assertEqual(sleeps, [])


if __name__ == "__main__":
    unittest.main()
