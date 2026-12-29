"""On-demand, use-and-exit read-only strategy Sidecar agent for Pojun-Genshin-Assistant.

Design goals:
- Zero third-party dependencies (Python 3.11+ standard library only).
- Zero hardcoded game data: no demo characters, no fallback team comps, no fake answers.
- Process-isolated "run once and exit" lifecycle so resident overlay memory stays 0 MB.
- Hard guardrails: max_steps, wall-clock timeout budget, duplicate tool-call loop breaker,
  strict read-only tool whitelist, path-traversal guard, SQLite read-only URI + SELECT-only
  filter, and SSRF-safe public wiki GET allowlist.
- Structured output: concise `short_advice` for the HUD foreground card + optional expandable
  `details` + execution `trace` telemetry. Real LLM/network errors surface directly.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import datetime as dt
import email.utils
import html
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
import time
from typing import Any, Callable, Protocol
import urllib.error
import urllib.parse
import urllib.request

try:
    import resource  # POSIX only; used for peak RSS telemetry
except ImportError:  # pragma: no cover - Windows fallback
    resource = None  # type: ignore[assignment]


DEFAULT_MAX_STEPS = 4
DEFAULT_TIMEOUT_SECONDS = 25.0
DEFAULT_MAX_TOOL_CALLS = 6
DEFAULT_MAX_WIKI_BYTES = 128 * 1024
DEFAULT_MAX_DB_ROWS = 50
DEFAULT_MAX_JSON_CHARS = 16000
DEFAULT_LLM_MAX_RETRIES = 2
DEFAULT_LLM_RETRY_BASE_SECONDS = 0.5
_RETRYABLE_HTTP_STATUSES = frozenset({429, 503})
DEFAULT_ALLOWED_WIKI_HOSTS = (
    "wiki.biligame.com",
    "genshin-impact.fandom.com",
    "baike.baidu.com",
)
DEFAULT_USER_AGENT = "Pojun-Genshin-Assistant-sidecar/0.1 (read-only)"

ALLOWED_TOOL_NAMES = frozenset(
    {
        "read_season_json",
        "query_accounts_db",
        "fetch_wiki_summary",
    }
)

_FORBIDDEN_SQL_RE = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|REPLACE|DROP|ALTER|CREATE|TRUNCATE|VACUUM|"
    r"ATTACH|DETACH|REINDEX|PRAGMA|EXPLAIN|SAVEPOINT|RELEASE|BEGIN|COMMIT|ROLLBACK"
    r")\b",
    re.IGNORECASE,
)

_ALLOWED_SQL_START_RE = re.compile(r"^\s*(SELECT|WITH)\b", re.IGNORECASE)
_SCRIPT_STYLE_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


class SidecarError(RuntimeError):
    """Base error for sidecar runtime or configuration failures."""


class LLMClient(Protocol):
    """Protocol for OpenAI-compatible chat completion clients (real or mock)."""

    def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """Return an OpenAI-compatible chat completion JSON dict."""


@dataclass(frozen=True)
class SidecarConfig:
    """Runtime configuration passed per on-demand invocation."""

    season_json_path: str | None = None
    accounts_db_path: str | None = None
    allowed_data_roots: tuple[str, ...] = ()
    allowed_wiki_hosts: tuple[str, ...] = DEFAULT_ALLOWED_WIKI_HOSTS
    max_steps: int = DEFAULT_MAX_STEPS
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_db_rows: int = DEFAULT_MAX_DB_ROWS
    max_json_chars: int = DEFAULT_MAX_JSON_CHARS
    max_wiki_bytes: int = DEFAULT_MAX_WIKI_BYTES
    allow_network: bool = True

    def resolved_roots(self) -> tuple[Path, ...]:
        roots: list[Path] = []
        for raw in self.allowed_data_roots:
            if raw:
                roots.append(Path(raw).expanduser().resolve())
        for candidate in (self.season_json_path, self.accounts_db_path):
            if candidate:
                parent = Path(candidate).expanduser().resolve().parent
                if parent not in roots:
                    roots.append(parent)
        return tuple(roots)


@dataclass
class SidecarRequest:
    """Single-act/current-screen strategy request from the floating overlay."""

    query: str
    act: int | None = None
    screen_state: str = ""
    context: dict[str, Any] = field(default_factory=dict)


def get_tool_schemas() -> list[dict[str, Any]]:
    """Return OpenAI-compatible function-calling schemas for the read-only whitelist."""
    return [
        {
            "type": "function",
            "function": {
                "name": "read_season_json",
                "description": (
                    "Read the current season JSON file (read-only). "
                    "Optionally filter by top-level key."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Optional explicit path within allowed data roots; defaults to configured season JSON.",
                        },
                        "key": {
                            "type": "string",
                            "description": "Optional top-level JSON key to return.",
                        },
                    },
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "query_accounts_db",
                "description": (
                    "Inspect accounts.db strictly in read-only mode. "
                    "Use action='tables' to list tables, action='schema' for column definitions, "
                    "or action='query' with a single SELECT/WITH statement."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["tables", "schema", "query"],
                        },
                        "table": {
                            "type": "string",
                            "description": "Table name (required for action='schema').",
                        },
                        "sql": {
                            "type": "string",
                            "description": "Single read-only SELECT/WITH SQL statement (required for action='query').",
                        },
                    },
                    "required": ["action"],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "fetch_wiki_summary",
                "description": (
                    "Fetch a read-only plain-text summary from an allowlisted public wiki URL."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": "HTTPS URL on an allowlisted wiki host.",
                        },
                        "max_chars": {
                            "type": "integer",
                            "description": "Maximum summary characters to return (100-4000).",
                        },
                    },
                    "required": ["url"],
                    "additionalProperties": False,
                },
            },
        },
    ]


def _parse_retry_after_seconds(headers: Any, *, now_wall: float | None = None) -> float | None:
    """Parse HTTP Retry-After header (delta-seconds or HTTP-date) into non-negative seconds."""
    if headers is None:
        return None
    raw_val: str | None = None
    if hasattr(headers, "items"):
        for key, val in headers.items():
            if str(key).lower() == "retry-after":
                raw_val = str(val).strip()
                break
    elif hasattr(headers, "get"):
        candidate = headers.get("Retry-After")
        if candidate is None:
            candidate = headers.get("retry-after")
        if candidate is not None:
            raw_val = str(candidate).strip()
    if not raw_val:
        return None
    try:
        secs = float(raw_val)
        return max(0.0, secs) if secs == secs else None
    except ValueError:
        pass
    try:
        parsed = email.utils.parsedate_to_datetime(raw_val)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        now_ts = time.time() if now_wall is None else now_wall
        return max(0.0, parsed.timestamp() - now_ts)
    except (TypeError, ValueError, OverflowError):
        return None


class OpenAICompatClient:
    """Minimal stdlib-only OpenAI-compatible Chat Completions HTTP client."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.2,
        max_retries: int = DEFAULT_LLM_MAX_RETRIES,
        retry_base_seconds: float = DEFAULT_LLM_RETRY_BASE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if not base_url:
            raise SidecarError("Missing LLM base_url.")
        if not model:
            raise SidecarError("Missing LLM model.")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.max_retries = max(0, min(DEFAULT_LLM_MAX_RETRIES, int(max_retries)))
        self.retry_base_seconds = max(0.0, float(retry_base_seconds))
        self._clock = clock
        self._sleep_fn = sleep_fn

    def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        timeout_seconds: float,
    ) -> dict[str, Any]:
        endpoint = (
            self.base_url
            if self.base_url.endswith("/chat/completions")
            else f"{self.base_url}/chat/completions"
        )
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": self.temperature,
        }
        headers = {
            "Content-Type": "application/json",
            "User-Agent": DEFAULT_USER_AGENT,
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        encoded_payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        deadline = self._clock() + max(0.1, float(timeout_seconds))
        raw = ""
        for attempt in range(self.max_retries + 1):
            remaining = deadline - self._clock()
            if remaining <= 0.0:
                raise SidecarError(f"LLM request timed out before attempt {attempt + 1}.")

            req = urllib.request.Request(
                endpoint,
                data=encoded_payload,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=max(0.1, remaining)) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                break
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", errors="replace")[:500]
                except OSError:
                    pass
                retry_after = _parse_retry_after_seconds(exc.headers)
                remaining_after = deadline - self._clock()
                if (
                    exc.code in _RETRYABLE_HTTP_STATUSES
                    and attempt < self.max_retries
                    and remaining_after > 0.1
                ):
                    backoff = self.retry_base_seconds * (2**attempt)
                    delay = retry_after if retry_after is not None else backoff
                    if delay < remaining_after - 0.05:
                        if delay > 0.0:
                            self._sleep_fn(delay)
                        continue
                raise SidecarError(f"LLM HTTP {exc.code}: {body or exc.reason}") from exc
            except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
                raise SidecarError(f"LLM network error: {exc}") from exc

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SidecarError(f"LLM returned invalid JSON: {exc}") from exc
        if not isinstance(data, dict) or "choices" not in data:
            raise SidecarError("LLM response missing 'choices' field.")
        return data


def _is_within_roots(path: Path, roots: tuple[Path, ...]) -> bool:
    for root in roots:
        try:
            if path.is_relative_to(root):
                return True
        except ValueError:
            continue
    return False


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _strip_html_to_summary(raw_html: str, max_chars: int) -> str:
    cleaned = _SCRIPT_STYLE_RE.sub(" ", raw_html)
    cleaned = _TAG_RE.sub(" ", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    return cleaned[:max_chars]


def _validate_public_wiki_url(url: str, allowed_hosts: tuple[str, ...]) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise SidecarError("Only HTTPS URLs are allowed for fetch_wiki_summary.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise SidecarError("Wiki URL is missing a hostname.")
    if host in {"localhost", "127.0.0.1", "::1"}:
        raise SidecarError(f"Blocked local host: {host}")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved):
        raise SidecarError(f"Blocked non-public IP: {host}")

    allowed_norm = {h.lower() for h in allowed_hosts}
    if host not in allowed_norm:
        raise SidecarError(f"Wiki host '{host}' is not in allowlist: {sorted(allowed_norm)}")
    return url


def _validate_readonly_sql(sql: str) -> str:
    stripped = sql.strip()
    if not stripped:
        raise SidecarError("SQL query must not be empty.")
    # Allow a single optional trailing semicolon, reject multi-statement payloads.
    if stripped.endswith(";"):
        stripped = stripped[:-1].strip()
    if ";" in stripped:
        raise SidecarError("Multiple SQL statements are forbidden.")
    if not _ALLOWED_SQL_START_RE.match(stripped):
        raise SidecarError("Only single SELECT or WITH read-only SQL queries are allowed.")
    if _FORBIDDEN_SQL_RE.search(stripped):
        raise SidecarError("Forbidden SQL keyword detected; only read-only queries are allowed.")
    return stripped


def _default_wiki_fetcher(url: str, timeout_seconds: float, max_bytes: int) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": DEFAULT_USER_AGENT},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=max(0.1, timeout_seconds)) as resp:
        data = resp.read(max_bytes)
        return data.decode("utf-8", errors="replace")


class ReadOnlyToolExecutor:
    """Strictly read-only whitelisted tool dispatcher."""

    def __init__(
        self,
        config: SidecarConfig,
        *,
        wiki_fetcher: Callable[[str, float, int], str] | None = None,
    ) -> None:
        self.config = config
        self._roots = config.resolved_roots()
        self._wiki_fetcher = wiki_fetcher or _default_wiki_fetcher

    def execute(self, name: str, args: dict[str, Any], remaining_seconds: float) -> dict[str, Any]:
        if name not in ALLOWED_TOOL_NAMES:
            raise SidecarError(f"Tool '{name}' is not in the read-only whitelist.")
        if not isinstance(args, dict):
            raise SidecarError(f"Tool '{name}' arguments must be a JSON object.")

        if name == "read_season_json":
            return self._read_season_json(args)
        if name == "query_accounts_db":
            return self._query_accounts_db(args)
        if name == "fetch_wiki_summary":
            return self._fetch_wiki_summary(args, remaining_seconds)
        raise SidecarError(f"Unhandled tool: {name}")  # pragma: no cover

    def _read_season_json(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_path = args.get("path") or self.config.season_json_path
        if not raw_path:
            raise SidecarError("No season_json_path configured.")
        resolved = Path(str(raw_path)).expanduser().resolve()
        if not self._roots or not _is_within_roots(resolved, self._roots):
            raise SidecarError("Access denied: season JSON path is outside allowed data roots.")
        if not resolved.is_file():
            raise SidecarError(f"Season JSON file not found: {resolved.name}")

        raw_text = resolved.read_text(encoding="utf-8")
        data = json.loads(raw_text)
        key = args.get("key")
        if key is not None:
            if not isinstance(data, dict) or key not in data:
                return {"file": resolved.name, "key": key, "found": False, "value": None}
            value: Any = data[key]
        else:
            value = data

        serialized = json.dumps(value, ensure_ascii=False)
        truncated = len(serialized) > self.config.max_json_chars
        if truncated:
            return {
                "file": resolved.name,
                "key": key,
                "found": True,
                "truncated": True,
                "preview": serialized[: self.config.max_json_chars],
            }
        return {"file": resolved.name, "key": key, "found": True, "truncated": False, "value": value}

    def _query_accounts_db(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self.config.accounts_db_path:
            raise SidecarError("No accounts_db_path configured.")
        resolved = Path(self.config.accounts_db_path).expanduser().resolve()
        if not self._roots or not _is_within_roots(resolved, self._roots):
            raise SidecarError("Access denied: accounts.db path is outside allowed data roots.")
        if not resolved.is_file():
            raise SidecarError(f"accounts.db not found: {resolved.name}")

        action = str(args.get("action", "")).strip()
        uri = f"{resolved.as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA query_only = ON")
            if action == "tables":
                cur = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                )
                return {
                    "action": "tables",
                    "tables": [str(row["name"]) for row in cur.fetchall()],
                }
            if action == "schema":
                table = str(args.get("table", "")).strip()
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
                    raise SidecarError("Invalid table name for schema inspection.")
                cur = conn.execute(f"PRAGMA table_info({table})")
                cols = [
                    {
                        "name": row["name"],
                        "type": row["type"],
                        "notnull": bool(row["notnull"]),
                        "pk": bool(row["pk"]),
                    }
                    for row in cur.fetchall()
                ]
                return {"action": "schema", "table": table, "columns": cols}
            if action == "query":
                sql = _validate_readonly_sql(str(args.get("sql", "")))
                cur = conn.execute(sql)
                rows = cur.fetchmany(self.config.max_db_rows + 1)
                truncated = len(rows) > self.config.max_db_rows
                rows = rows[: self.config.max_db_rows]
                return {
                    "action": "query",
                    "rows": [dict(row) for row in rows],
                    "row_count": len(rows),
                    "truncated": truncated,
                }
            raise SidecarError(f"Unsupported query_accounts_db action: {action}")
        finally:
            conn.close()

    def _fetch_wiki_summary(self, args: dict[str, Any], remaining_seconds: float) -> dict[str, Any]:
        if not self.config.allow_network and self._wiki_fetcher is _default_wiki_fetcher:
            raise SidecarError("Network access is disabled for fetch_wiki_summary.")
        raw_url = str(args.get("url", "")).strip()
        url = _validate_public_wiki_url(raw_url, self.config.allowed_wiki_hosts)
        max_chars = int(args.get("max_chars", 1600))
        max_chars = max(100, min(4000, max_chars))
        timeout = max(0.1, min(10.0, remaining_seconds))
        body = self._wiki_fetcher(url, timeout, self.config.max_wiki_bytes)
        summary = _strip_html_to_summary(body, max_chars=max_chars)
        return {"url": url, "summary": summary, "chars": len(summary)}


def _build_system_prompt(request: SidecarRequest) -> str:
    act_hint = f"当前幕次：第 {request.act} 幕。" if request.act is not None else "仅聚焦当前界面。"
    return (
        "你是 Pojun-Genshin-Assistant 的按需只读攻略与配队分析 Sidecar。"
        "严格遵循以下规则：\n"
        "1. 只能基于工具返回的真实赛季 JSON、accounts.db 数据或公开百科摘要作答，严禁编造角色、数据或默认回退阵容。\n"
        f"2. 前台作用域：{act_hint} 只输出当前屏幕/当前幕次的短建议。\n"
        "3. 信息足够时立即结束，只输出单个合法 JSON 对象，严禁 Markdown 代码块或任何额外说明。格式为：\n"
        '{"short_advice":{"headline":"...","recommended_team":["..."],"card_priority":["..."],"key_reason":"..."},'
        '"details":{"reasoning_summary":"...","warnings":["..."],"sources_used":["..."]}}'
    )


def _extract_json_object(content: str) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise SidecarError("Final LLM answer is not valid JSON.")
        parsed = json.loads(match.group(0))
    if not isinstance(parsed, dict):
        raise SidecarError("Final LLM JSON must be an object.")
    return parsed


def _normalize_structured_answer(parsed: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    short_raw = parsed.get("short_advice")
    details_raw = parsed.get("details")
    if not isinstance(short_raw, dict):
        raise SidecarError("Final LLM JSON missing 'short_advice' object.")
    short_advice = {
        "headline": str(short_raw.get("headline", "")).strip(),
        "recommended_team": [str(x) for x in (short_raw.get("recommended_team") or [])],
        "card_priority": [str(x) for x in (short_raw.get("card_priority") or [])],
        "key_reason": str(short_raw.get("key_reason", "")).strip(),
    }
    if not isinstance(details_raw, dict):
        details_raw = {}
    details = {
        "reasoning_summary": str(details_raw.get("reasoning_summary", "")).strip(),
        "warnings": [str(x) for x in (details_raw.get("warnings") or [])],
        "sources_used": [str(x) for x in (details_raw.get("sources_used") or [])],
    }
    return short_advice, details


def _peak_rss_kb() -> int | None:
    if resource is None:
        return None
    val = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    # On Linux ru_maxrss is in KB; on macOS it is bytes.
    if sys.platform == "darwin":
        return val // 1024
    return val


def run_sidecar_once(
    request: SidecarRequest,
    config: SidecarConfig,
    llm_client: LLMClient,
    *,
    wiki_fetcher: Callable[[str, float, int], str] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Execute one bounded sidecar session and return a structured result dict."""
    started = clock()
    deadline = started + max(0.05, config.timeout_seconds)
    tools_schema = get_tool_schemas()
    executor = ReadOnlyToolExecutor(config, wiki_fetcher=wiki_fetcher)

    user_payload = {
        "query": request.query,
        "act": request.act,
        "screen_state": request.screen_state,
        "context": request.context,
    }
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _build_system_prompt(request)},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]

    tool_trace: list[dict[str, Any]] = []
    seen_calls: set[tuple[str, str]] = set()
    total_tool_calls = 0
    steps_used = 0

    def _result(
        status: str,
        *,
        short_advice: dict[str, Any] | None = None,
        details: dict[str, Any] | None = None,
        error: str | None = None,
        exit_code: int = 0,
    ) -> dict[str, Any]:
        return {
            "status": status,
            "short_advice": short_advice,
            "details": details,
            "error": error,
            "trace": {
                "steps_used": steps_used,
                "tool_calls": tool_trace,
                "elapsed_ms": round((clock() - started) * 1000.0, 2),
                "peak_rss_kb": _peak_rss_kb(),
                "exit_code": exit_code,
            },
        }

    while steps_used < max(1, config.max_steps):
        remaining = deadline - clock()
        if remaining <= 0:
            return _result("timeout", error=f"Exceeded timeout budget ({config.timeout_seconds}s).", exit_code=124)

        steps_used += 1
        try:
            response = llm_client.complete(
                messages=messages,
                tools=tools_schema,
                timeout_seconds=remaining,
            )
        except Exception as exc:
            return _result("error", error=str(exc), exit_code=1)

        choices = response.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return _result("error", error="LLM response contained no choices.", exit_code=1)
        message = choices[0].get("message") or {}
        if not isinstance(message, dict):
            return _result("error", error="LLM response message is malformed.", exit_code=1)

        tool_calls = message.get("tool_calls") or []
        if not tool_calls:
            content = message.get("content")
            if not isinstance(content, str) or not content.strip():
                return _result("error", error="LLM returned empty final answer.", exit_code=1)
            try:
                parsed = _extract_json_object(content)
                short_advice, details = _normalize_structured_answer(parsed)
            except (SidecarError, json.JSONDecodeError) as exc:
                return _result("error", error=f"Structured output error: {exc}", exit_code=1)
            return _result("ok", short_advice=short_advice, details=details, exit_code=0)

        messages.append(
            {
                "role": "assistant",
                "content": message.get("content") or "",
                "tool_calls": tool_calls,
            }
        )

        for tc in tool_calls:
            remaining = deadline - clock()
            if remaining <= 0:
                return _result(
                    "timeout",
                    error=f"Exceeded timeout budget ({config.timeout_seconds}s) during tool execution.",
                    exit_code=124,
                )

            total_tool_calls += 1
            if total_tool_calls > max(1, config.max_tool_calls):
                return _result(
                    "max_steps_reached",
                    error=f"Exceeded max_tool_calls ({config.max_tool_calls}).",
                    exit_code=2,
                )

            tc_id = str(tc.get("id", f"call_{total_tool_calls}"))
            fn = tc.get("function") or {}
            fn_name = str(fn.get("name", ""))
            raw_args = fn.get("arguments", "{}")
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                tool_output = {"error": f"Invalid tool arguments JSON: {exc}"}
                tool_trace.append({"tool": fn_name, "ok": False, "error": tool_output["error"]})
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": fn_name,
                        "content": _canonical_json(tool_output),
                    }
                )
                continue

            fingerprint = (fn_name, _canonical_json(parsed_args))
            if fingerprint in seen_calls:
                tool_trace.append({"tool": fn_name, "ok": False, "error": "duplicate_tool_call"})
                return _result(
                    "loop_detected",
                    error=f"Duplicate tool call blocked to prevent infinite loop: {fn_name}",
                    exit_code=3,
                )
            seen_calls.add(fingerprint)

            try:
                output = executor.execute(fn_name, parsed_args, remaining_seconds=remaining)
                tool_trace.append({"tool": fn_name, "ok": True})
                content_str = _canonical_json(output)
            except Exception as exc:
                tool_trace.append({"tool": fn_name, "ok": False, "error": str(exc)})
                content_str = _canonical_json({"error": str(exc)})

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "name": fn_name,
                    "content": content_str,
                }
            )

    return _result(
        "max_steps_reached",
        error=f"Exceeded max_steps ({config.max_steps}) without a final answer.",
        exit_code=2,
    )


def _parse_cli_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="On-demand read-only sidecar agent for Pojun-Genshin-Assistant (runs once and exits)."
    )
    parser.add_argument("--query", required=True, help="User strategy/team-comp query.")
    parser.add_argument("--act", type=int, default=None, help="Current Imaginarium Theater act.")
    parser.add_argument("--screen-state", default="", help="Optional current screen state label.")
    parser.add_argument("--season-json", default=None, help="Path to current season JSON file.")
    parser.add_argument("--accounts-db", default=None, help="Path to accounts.db SQLite file.")
    parser.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--base-url", default=os.environ.get("SIDECAR_LLM_BASE_URL", ""))
    parser.add_argument("--model", default=os.environ.get("SIDECAR_LLM_MODEL", ""))
    parser.add_argument("--no-network", action="store_true", help="Disable live public wiki HTTP GETs.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_cli_args(argv)
    config = SidecarConfig(
        season_json_path=args.season_json,
        accounts_db_path=args.accounts_db,
        max_steps=args.max_steps,
        timeout_seconds=args.timeout,
        allow_network=not args.no_network,
    )
    request = SidecarRequest(
        query=args.query,
        act=args.act,
        screen_state=args.screen_state,
    )
    api_key = os.environ.get("SIDECAR_LLM_API_KEY", "")
    try:
        client = OpenAICompatClient(
            base_url=args.base_url,
            api_key=api_key,
            model=args.model,
        )
    except SidecarError as exc:
        output = {
            "status": "error",
            "short_advice": None,
            "details": None,
            "error": str(exc),
            "trace": {"steps_used": 0, "tool_calls": [], "elapsed_ms": 0.0, "peak_rss_kb": _peak_rss_kb(), "exit_code": 1},
        }
        print(json.dumps(output, ensure_ascii=False))
        return 1

    result = run_sidecar_once(request, config, client)
    print(json.dumps(result, ensure_ascii=False))
    return int(result["trace"]["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
