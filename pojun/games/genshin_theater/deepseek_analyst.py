"""DeepSeek Real-Time Per-Event / Per-Act Numerical & Counter Analyst (v0.5.0).

Core design (Efficiency & Decision Quality First — NO token-pinching truncation):
- Every Imaginarium Theater run has unique random Mystery Caches, companion draws,
  blessing branches, and player routes — so we NEVER pre-compute a rigid static
  12-stage route.
- Instead, on every non-combat event/card/shop/squad screen, we call DeepSeek with:
  1. **Stable KV-Cacheable Prefix (`messages[0]` system)**:
     Complete, untruncated character roster for the active UID + full active season
     Boss & Blessing table. Byte-identical across acts -> hits DeepSeek's native
     KV prefix cache for fast TTFT while giving the model 100% numerical visibility.
  2. **Live Dynamic Tail (`messages[1]` user)**:
     Current act, remaining flowers, per-character remaining vigor, active random
     blessings & Mystery Caches, and the exact card/shop options just read from screen.
- Explicit offline mode plans opening teams and ranks known cards locally.
"""

from __future__ import annotations

from collections import OrderedDict
from http.client import IncompleteRead
import json
import logging
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .account_store import (
    DEFAULT_CONFIG_PATH,
    AccountStore,
    LiveTheaterProgress,
    load_local_config,
)
from ...core.logging_setup import redact_text
from .avatar_catalog import AvatarCatalog
from .offline_planner import plan_team
from .prompt_optimizer import BANNED_OUTPUT_MARKERS, compute_state_signature
from .season_db import SeasonDatabase

_LOG = logging.getLogger(__name__)
_GLOBAL_PLAN_CACHE_MAX = 128
_GLOBAL_PLAN_CACHE_TTL_S = 300.0
_STREAM_LIMIT = 2 * 1024 * 1024
_CONTENT_LIMIT = 64 * 1024


class GatewayResponseError(ValueError):
    """Wire-format error with a stable category and no upstream text."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def gateway_error_code(exc):
    """Classify a failed HTTP attempt without retaining messages or URLs."""
    if isinstance(exc, GatewayResponseError):
        return exc.code
    if isinstance(exc, urllib.error.HTTPError):
        return "http_error"
    if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
        return "timeout"
    if isinstance(exc, (IncompleteRead, ConnectionResetError, ConnectionAbortedError)):
        return "stream_interrupted"
    if isinstance(exc, OSError):
        return "network_error"
    return "response_error"


@dataclass
class _ProgressDeadline:
    until: float
    limit: float
    reasoning_limit: float | None = None

    def progress(self, *, reasoning=False):
        from .request_time import check_current
        check_current()
        # An SSE heartbeat alone does not establish model progress.
        cap = self.reasoning_limit if reasoning and self.reasoning_limit is not None else self.limit
        self.until = max(self.until, min(cap, time.monotonic() + 6))


def _time_left(deadline):
    if isinstance(deadline, _ProgressDeadline):
        deadline = deadline.until
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("在线响应超过时限")
    return remaining


@dataclass
class _GatewayTiming:
    """One HTTP attempt, all times relative to urlopen on this client.

    urllib exposes parsed headers and body chunks, not wire arrival, DNS,
    server queueing or model compute. A buffered JSON reply only exposes
    visible text once its packet has been decoded.
    """
    emit: Callable | None
    transport: str
    headers_ms: int | None = None
    first_body_ms: int | None = None
    first_text_ms: int | None = None
    body_bytes: int = 0
    reasoning_events: int = 0
    content_events: int = 0
    thinking_off: bool = False
    router_flag: bool = False

    def __enter__(self):
        self.started = time.perf_counter()
        return self

    def elapsed(self):
        return round((time.perf_counter() - self.started) * 1000)

    def text(self, value):
        if self.first_text_ms is None and isinstance(value, str) and value.strip():
            self.first_text_ms = self.elapsed()

    def __exit__(self, exc_type, exc, tb):
        # Deliberately omit URL, headers, request/response, model and error text.
        fields = dict(transport=self.transport, headers_ms=self.headers_ms,
                      first_body_ms=self.first_body_ms, first_text_ms=self.first_text_ms,
                      elapsed_ms=self.elapsed(), status="ok")
        if self.thinking_off:
            fields.update(thinking_off=True, router_flag=self.router_flag,
                          reasoning_events=self.reasoning_events, content_events=self.content_events)
        if exc_type is not None:
            # Count bytes actually returned to the client, including heartbeats.
            # KiB remains readable when the diagnostic UID filter masks large integers.
            n = self.body_bytes + (len(exc.partial) if isinstance(exc, IncompleteRead) else 0)
            fields.update(error_code=gateway_error_code(exc), body_bytes=n, body_kib=round(n / 1024, 2),
                          reasoning_events=self.reasoning_events, content_events=self.content_events)
        if isinstance(exc, urllib.error.HTTPError):
            fields.update(status="http_error", http_status=exc.code)
        elif isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
            fields.update(status="timeout")
        elif isinstance(exc, OSError):
            fields.update(status="network_error")
        elif exc_type is not None:
            fields.update(status="response_error")
        try:
            if self.emit is not None:
                from .request_time import active_trace
                self.emit("gateway_timing", **fields, **active_trace())
            else:
                _LOG.info("gateway_timing %s", fields)
        except Exception:
            # A broken diagnostic writer must never trigger a repeat request.
            pass


def _stream_lines(resp, deadline, timing=None):
    """Bound total bytes even on endless heartbeats or unterminated lines."""
    sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
    read = getattr(resp, "read1", None) or resp.readline
    remaining = _STREAM_LIMIT
    pending = bytearray()
    while True:
        timeout = _time_left(deadline)
        if sock is not None and sock.fileno() >= 0:
            sock.settimeout(timeout)
        chunk = read(min(8192, remaining + 1))
        if timing is not None and chunk:
            timing.body_bytes += len(chunk)
            if timing.first_body_ms is None:
                timing.first_body_ms = timing.elapsed()
        _time_left(deadline)
        if not chunk:
            if pending:
                yield bytes(pending)
            return
        remaining -= len(chunk)
        if remaining < 0:
            raise GatewayResponseError("body_limit", "在线响应体过大")
        parts = chunk.split(b"\n")
        pending.extend(parts[0])
        if len(parts) > 1:
            yield bytes(pending).rstrip(b"\r")
            for line in parts[1:-1]:
                yield line.rstrip(b"\r")
            pending = bytearray(parts[-1])


def _completion_packet(data):
    try:
        packet = json.loads(data)
    except (ValueError, RecursionError):
        raise GatewayResponseError("invalid_json", "在线响应格式无效") from None
    if not isinstance(packet, dict):
        raise GatewayResponseError("invalid_packet", "在线响应结构无效")
    if packet.get("error"):
        raise GatewayResponseError("provider_error", "在线模型返回异常")
    return packet


def _read_completion(resp, deadline, on_content, timing=None):
    visible = ""
    finish = None
    result = {}
    done = False
    saw_event = False
    saw_reasoning = False
    lines = _stream_lines(resp, deadline, timing)
    for i, raw in enumerate(lines):
        _time_left(deadline)
        line = raw.removeprefix(b"\xef\xbb\xbf").strip() if i == 0 else raw.strip()
        if not line or line.startswith((b":", b"id:", b"event:", b"retry:")):
            continue
        if line.startswith(b"{") and not visible and not result:
            if timing is not None:
                timing.transport = "stream_json"
            # Some gateways ignore stream=true and send ordinary, possibly
            # pretty-printed, completion JSON with a misleading content type.
            packet = _completion_packet(b"\n".join([line, *lines]))
            try:
                first = packet["choices"][0]
                content = first["message"]["content"]
            except (KeyError, TypeError, IndexError):
                raise GatewayResponseError("invalid_packet", "在线响应缺少正文") from None
            if isinstance(content, str) and len(content) > _CONTENT_LIMIT:
                raise GatewayResponseError("content_limit", "在线回复正文过长")
            if not isinstance(content, str) or not content.strip():
                raise GatewayResponseError("empty_response", "在线回复正文无效")
            first["message"] = {k: v for k, v in first["message"].items() if k in ("role", "content")}
            packet["choices"] = [first]
            _time_left(deadline)
            if timing is not None:
                timing.text(content)
            on_content(content)
            _time_left(deadline)
            return packet
        if not line.startswith(b"data:"):
            raise GatewayResponseError("invalid_event", "在线事件格式无效")
        if timing is not None:
            timing.transport = "sse"
        data = line[5:].strip()
        if not data:
            continue
        if data == b"[DONE]":
            done = True
            break
        packet = _completion_packet(data)
        saw_event = True
        for key in ("id", "created", "model", "system_fingerprint", "usage"):
            if packet.get(key) is not None:
                result[key] = packet[key]
        choices = packet.get("choices", [])
        if not isinstance(choices, list):
            raise GatewayResponseError("invalid_packet", "在线候选格式无效")
        for choice in choices:
            if not isinstance(choice, dict):
                raise GatewayResponseError("invalid_packet", "在线候选格式无效")
            if choice.get("index", 0) != 0:
                continue
            delta = choice.get("delta", {})
            if delta is None and choice.get("finish_reason") is not None:
                delta = {}
            if not isinstance(delta, dict):
                raise GatewayResponseError("invalid_packet", "在线增量格式无效")
            if delta.get("reasoning_content") or delta.get("reasoning"):
                saw_reasoning = True
                if isinstance(deadline, _ProgressDeadline):
                    deadline.progress(reasoning=True)
                if timing is not None:
                    timing.reasoning_events += 1
            text = delta.get("content")
            if text is not None and not isinstance(text, str):
                raise GatewayResponseError("invalid_packet", "在线增量正文无效")
            if text:
                if isinstance(deadline, _ProgressDeadline) and text.strip():
                    deadline.progress()
                if timing is not None:
                    timing.content_events += 1
                if finish is not None:
                    raise GatewayResponseError("invalid_event", "在线响应结束后仍有正文")
                if len(visible) + len(text) > _CONTENT_LIMIT:
                    raise GatewayResponseError("content_limit", "在线回复正文过长")
                visible += text
                if timing is not None and timing.first_text_ms is None:
                    timing.text(text)
                on_content(visible)
            if choice.get("finish_reason") is not None:
                finish = choice["finish_reason"]
    _time_left(deadline)
    if saw_event and not done and finish is None:
        raise GatewayResponseError("stream_interrupted", "在线响应流中断")
    if not visible.strip():
        if saw_reasoning:
            raise GatewayResponseError("reasoning_only", "在线模型只返回推理事件，未返回正文")
        raise GatewayResponseError("empty_response", "在线响应为空")
    result.update(object="chat.completion", choices=[{
        "index": 0, "message": {"role": "assistant", "content": visible}, "finish_reason": finish,
    }])
    return result


_REPO_ROOT = Path(__file__).resolve().parents[3]
_EN_TO_ZH_SUPPLEMENT: dict[str, str] = {
    "Noelle": "诺艾尔",
    "Amber": "安柏",
    "Thoma": "托马",
    "Yanfei": "烟绯",
    "Diluc": "迪卢克",
    "Gaming": "嘉明",
    "Chevreuse": "夏沃蕾",
    "Mona": "莫娜",
    "Kokomi": "珊瑚宫心海",
    "Kachina": "卡齐娜",
    "Yunjin": "云堇",
    "Ningguang": "凝光",
    "Gorou": "五郎",
    "Albedo": "阿贝多",
    "Chiori": "千织",
    "Dehya": "迪希雅",
    "Xinyan": "辛焱",
    "Yelan": "夜兰",
    "Heizou": "鹿野院平藏",
    "Shikanoin Heizou": "鹿野院平藏",
    "Kirara": "绮良良",
    "Alhaitham": "艾尔海森",
    "Baizhu": "白术",
    "Raiden": "雷电将军",
    "Raiden Shogun": "雷电将军",
    "Shougun": "雷电将军",
    "Lynette": "琳妮特",
    "Lyney": "林尼",
    "Xianyun": "闲云",
    "Hu Tao": "胡桃",
    "Hutao": "胡桃",
    "Yae Miko": "八重神子",
    "Kuki Shinobu": "久岐忍",
    "Kamisato Ayaka": "神里绫华",
    "Kamisato Ayato": "神里绫人",
    "Kaedehara Kazuha": "枫原万叶",
    "Sangonomiya Kokomi": "珊瑚宫心海",
    "Arataki Itto": "荒泷一斗",
    "Kujou Sara": "九条裟罗",
    "Yumemizuki Mizuki": "梦见月瑞希",
    "Ororon": "欧洛伦",
    "Lan Yan": "蓝砚",
    "Skirk": "丝柯克",
    "SkirkNew": "丝柯克",
    "Illuga": "叶洛亚",
    "Jean": "琴",
    "Xilonen": "希诺宁",
    "Zhongli": "钟离",
    "Bennett": "班尼特",
    "Arlecchino": "阿蕾奇诺",
    "Neuvillette": "那维莱特",
    "Furina": "芙宁娜",
    "Mavuika": "玛薇卡",
    "Xingqiu": "行秋",
    "Xiangling": "香菱",
    "Barbara": "芭芭拉",
    "Candace": "坎蒂丝",
    "Navia": "娜维娅",
    "Chasca": "恰斯卡",
    "Varesa": "瓦雷莎",
    "Kinich": "基尼奇",
    "Iansan": "伊安珊",
}
_EN_TO_ZH_SKIP = {
    "unknown",
    "playerboy",
    "playergirl",
    "mannequinboy",
    "mannequingirl",
}
_EN_TO_ZH_COMPILED: tuple[dict[str, str], re.Pattern[str] | None] | None = None


def _get_en_to_zh_matcher() -> tuple[dict[str, str], re.Pattern[str] | None]:
    global _EN_TO_ZH_COMPILED
    if _EN_TO_ZH_COMPILED is not None:
        return _EN_TO_ZH_COMPILED

    en_to_zh: dict[str, str] = {}

    def _register(en: str, zh: str) -> None:
        en_s = str(en or "").strip()
        zh_s = str(zh or "").strip()
        if not en_s or not zh_s:
            return
        if en_s.lower() in _EN_TO_ZH_SKIP:
            return
        if not re.fullmatch(r"[A-Za-z][A-Za-z\s\-']{1,}", en_s):
            return
        en_to_zh[en_s.lower()] = zh_s

    for path in (
        _REPO_ROOT / "assets" / "combat_avatar.json",
        _REPO_ROOT / "models" / "avatar" / "icon_to_zh.json",
    ):
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                zh = str(item.get("name") or "").strip()
                if not zh or zh == "未知角色":
                    continue
                _register(str(item.get("nameEn") or ""), zh)
                for al in item.get("alias") or []:
                    _register(str(al), zh)
        elif isinstance(data, dict):
            for k, zh in data.items():
                en = str(k).removeprefix("UI_AvatarIcon_")
                _register(en, str(zh))

    # Supplementary spellings override icon-derived shorthand if needed
    for en, zh in _EN_TO_ZH_SUPPLEMENT.items():
        _register(en, zh)

    if not en_to_zh:
        _EN_TO_ZH_COMPILED = ({}, None)
        return _EN_TO_ZH_COMPILED

    # Sort longest first so multi-word names match before substrings
    keys_sorted = sorted(en_to_zh.keys(), key=len, reverse=True)
    pattern = re.compile(
        r"(?<![A-Za-z])(" + "|".join(re.escape(k) for k in keys_sorted) + r")(?![A-Za-z])",
        re.IGNORECASE,
    )
    _EN_TO_ZH_COMPILED = (en_to_zh, pattern)
    return _EN_TO_ZH_COMPILED


def normalize_en_names_to_zh(text: str) -> str:
    """Replace English Genshin character names with standard Chinese names."""
    if not text or not re.search(r"[A-Za-z]{2,}", text):
        return text
    en_to_zh, pattern = _get_en_to_zh_matcher()
    if pattern is None:
        return text
    return pattern.sub(lambda m: en_to_zh.get(m.group(1).lower(), m.group(1)), text)


def decode_literal_escapes(text: str) -> str:
    """Decode literal backslash-escaped newlines/tabs (e.g. '\\\\n') into real whitespace."""
    if not text or "\\" not in text:
        return text
    out = text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t")
    return out
from .theater_decision import (
    RosterCharacter,
    TheaterRunState,
    advise_theater_choice,
)

DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"

SYSTEM_ROLE_HEADER = (
    "你是原神「幻想真境剧诗」最高难度（10幕主线+2场圣牌挑战）实时数值与底层机制决策分析师。"
    "你必须严格依据原神底层规则与下方动态注入的当期赛季数据（限定元素、当期固定Boss/圣牌机制、辉彩祝福）、"
    "完整账号角色练度、好友助演以及玩家此刻的实时局内状态，实时推演当下这一步的最优解（选哪张卡/买什么祝福或招人/上哪4人配队）。"
    "底层不变规则（不写死任何具体月份的Boss或角色）："
    "1) 耐力与人数红线：每名角色初始2点耐力、每上场1幕消耗1点、每幕必须满4人出战，严防后期可用角色<4人断档；"
    "2) 机制硬克制：所有破盾需求、元素免疫、生存/治疗/护盾忌讳与机制解法一律以当期动态 Boss/圣牌表与实时卡牌敌人为准，优先把具备对应破盾/解机制能力的角色留到对应高压幕；"
    "3) 低配资源分配：低配账号将最高练度主力与好友满命助演留给高压Boss/圣牌幕，普通幕用低配/试用角色凑齐4人过关，在人数与耐力安全后用辉彩祝福（反应增益）补足总伤；"
    "4) 必须调用 submit_decision 工具提交结论，不要在正文里写解释。"
    "【官方真实机制】待命池勾选编号不决定出场顺序，第 1 幕固定从 6 名开幕角色里选 4 人出战，待命角色在每场战斗后或伙伴事件中随机抽取入池。"
    "前台只给当前这一步的短结论（严禁输出【数据缺口说明】、account_synced=false 或长段散文）；"
    "• team_setup / run_confirm_modal：开幕 6 人拆 4+2（详见字段说明）+ 当前步骤要选/补什么（≤3 短行）；"
    "• 当前幕配队：本幕推荐 4 人 + 1 句要点；"
    "• card_select：👉 当前几张卡的优先顺序 + 1 句短理由（≤12字）。"
    "【输出格式与自洽红线】"
    "A) 纯中文角色名：`short_verdict`、`detailed_reasoning`、`rotation_tip` 中一律使用标准中文角色名（如希诺宁、钟离、诺艾尔、阿蕾奇诺、那维莱特），严禁混入英文角色名（Xilonen/Zhongli/Noelle 等）；"
    "B) 真实换行：`detailed_reasoning` 多行分隔请使用真实换行符，严禁输出字面量 `\\n`；"
    "C) 配队与文字自洽：本幕已部署角色（`start_4` / `recommended_squad`）必须与文字建议严格一致——文字中说「留给后续幕/第10幕」的角色严禁放进 `start_4` 或 `recommended_squad`；"
    "D) 终幕清零：当 `current_act >= max_act`（终幕，如第10幕）时没有后续幕次，`keep_2` 必须返回空数组 `[]`；"
    "E) 力竭与待机禁推：`exhausted_zero_vigor` 中耐力<=0的角色已力竭，严禁放入 `start_4`、`keep_2` 或 `recommended_squad`；若提供了 `available_positive_vigor`，推荐上场角色必须严格从中选取。"
    "【灰态禁推】具体禁止项见 recommended_squad 字段（`live_extra_context.disabled_special_guests` 中 disabled=true 或未拥有角色不可选用）。"
)

DECISION_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "submit_decision",
        "description": "提交当前剧诗画面的双层决策（前台仅展示当前步结论，后台保留全局规划）",
        "parameters": {
            "type": "object",
            "properties": {
                "short_verdict": {"type": "string", "description": "前台一行结论（≤26字），仅限当前界面/当前幕"},
                "detailed_reasoning": {"type": "string", "description": "前台精简步骤（≤3短行），严禁出现全局10幕/远期Boss路线"},
                "global_plan": {"type": "string", "description": "后台全局耐力与留人规划（仅写入本地缓存，绝不展示到前台浮窗）"},
                "start_4": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "team_setup / run_confirm_modal 时必填：6名开幕角色中先上第1幕的4人；其他界面可填当前推荐4人或空数组",
                },
                "keep_2": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "team_setup / run_confirm_modal 时必填：6名开幕角色中留待后续幕次的2人；当 current_act >= max_act（终幕）时必须填空数组 []；其他界面可填空数组",
                },
                "recommended_squad": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "最多4名当前推荐角色，尽量使用账号 roster 中的 key，严禁包含灰态/未拥有角色；必须与文字建议自洽（文字说保留的角色不要放入）",
                },
                "recommended_card_index": {
                    "type": "integer",
                    "description": "选卡界面从0开始的卡牌序号；无选卡时填 -1",
                },
                "rotation_tip": {
                    "type": "string",
                    "description": "可选：开战前/换队时的1行极简循环手法提示（如：希诺宁E → 钟离E → 班尼特Q → 阿蕾奇诺E站场）；必须使用纯中文角色名，禁止混入英文名，禁止硬编码无关角色名",
                },
            },
            "required": [
                "short_verdict",
                "detailed_reasoning",
                "start_4",
                "keep_2",
                "recommended_squad",
                "recommended_card_index",
            ],
        },
    },
}


@dataclass
class LiveDecisionResult:
    short_verdict: str
    detailed_reasoning: str
    recommended_squad: list[str] = field(default_factory=list)
    recommended_card_index: int | None = None
    source: str = ""  # "deepseek" | "error" | "offline-rules"
    error: str = ""  # non-empty when DeepSeek was attempted but failed
    latency_ms: float = 0.0
    global_plan: str = ""  # background cache only; NEVER rendered in foreground overlay
    start_4: list[str] = field(default_factory=list)
    keep_2: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    rotation_tip: str = ""  # optional L1 display-only 1-line rotation hint (no key/mouse injection)


class DeepSeekTheaterAnalyst:
    """Real-time DeepSeek decision engine with KV-cache-friendly full-roster prefix."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        config_path: str | Path = DEFAULT_CONFIG_PATH,
        timeout: int = 35,
        total_budget_s: float = 55.0,
    ) -> None:
        cfg = load_local_config(config_path)
        from ...overlay_settings import settings_path
        self._overlay_settings_path = settings_path(config_path)
        from ... import planning_routes
        self.planning_routes = planning_routes.read_routes(planning_routes.settings_path(config_path))
        self.notes_directory = Path(config_path).parent / "season_notes"
        self.provider = (
            provider if provider is not None else cfg.get("AI_PROVIDER", "")
        ).strip().lower()
        if self.provider == "offline":
            self.api_key = ""
        else:
            self.api_key = (
                api_key if api_key is not None else cfg.get("DEEPSEEK_API_KEY", "")
            ).strip()
        self.base_url = self._validate_base_url(
            (base_url or cfg.get("DEEPSEEK_BASE_URL") or DEFAULT_DEEPSEEK_BASE_URL).rstrip("/")
        )
        self.model = model or cfg.get("DEEPSEEK_MODEL") or DEFAULT_DEEPSEEK_MODEL
        self.reasoning_effort = (cfg.get("DEEPSEEK_REASONING_EFFORT") or "").strip()
        self.timeout = timeout
        self.total_budget_s = total_budget_s
        # Gateways differ: try forced tool calling first, then JSON mode, then plain text.
        self._tools_mode = True
        self._json_mode = True
        self.last_error = ""
        self._global_plan_cache: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self.last_global_plan = ""

    @staticmethod
    def _is_loopback(url: str) -> bool:
        parsed = urllib.parse.urlparse((url or "").strip())
        host = (parsed.hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")

    def _is_ollama(self) -> bool:
        if self.provider == "ollama":
            return True
        parsed = urllib.parse.urlparse((self.base_url or "").strip())
        return (parsed.port == 11434) and self._is_loopback(self.base_url)

    def _is_gemini_thinking(self) -> bool:
        if self.provider == "gemini":
            return True
        base_l = (self.base_url or "").lower()
        model_l = (self.model or "").lower()
        return ("generativelanguage.googleapis.com" in base_l) or model_l.startswith("gemini-2.5")

    def _is_compat_downgrade_provider(self) -> bool:
        return self.provider in ("openrouter", "siliconflow", "custom", "ollama", "gemini")

    def _effective_timeout(self) -> float:
        base_t = float(self.timeout)
        return max(base_t, 90.0) if self._is_ollama() else base_t

    def _effective_total_budget(self) -> float:
        base_b = float(self.total_budget_s)
        return max(base_b, 100.0) if self._is_ollama() else max(5.0, base_b)

    @staticmethod
    def _read_http_error_hint(exc: urllib.error.HTTPError) -> str:
        try:
            fp = getattr(exc, "fp", None)
            if fp is None or not hasattr(fp, "read"):
                return ""
            raw = fp.read(2048)
            if isinstance(raw, bytes):
                return redact_text(raw.decode("utf-8", errors="ignore"))
            return redact_text(str(raw))
        except Exception:
            return ""

    @staticmethod
    def _merge_system_into_user(messages: list[dict[str, str]]) -> list[dict[str, str]] | None:
        sys_parts: list[str] = []
        rest: list[dict[str, str]] = []
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "").strip().lower()
            content = str(msg.get("content") or "")
            if role == "system":
                if content:
                    sys_parts.append(content)
            else:
                rest.append(dict(msg))
        if not sys_parts:
            return None
        prefix = "\n\n".join(sys_parts)
        for msg in rest:
            if str(msg.get("role") or "").strip().lower() == "user":
                existing = str(msg.get("content") or "")
                msg["content"] = f"{prefix}\n\n{existing}" if existing else prefix
                return rest
        return [{"role": "user", "content": prefix}, *rest]

    @staticmethod
    def _extract_pool_names(raw: Any, *, skip_disabled: bool = False) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for item in raw or []:
            if isinstance(item, dict):
                if skip_disabled and item.get("disabled"):
                    continue
                nm = str(item.get("character_key") or item.get("name") or item.get("key") or "").strip()
            else:
                nm = str(item or "").strip()
            if not nm or nm.lower() == "unknown" or nm in seen:
                continue
            seen.add(nm)
            out.append(nm)
        return out

    @classmethod
    def _extract_pools(cls, ctx: dict[str, Any]) -> tuple[list[str], list[str]]:
        active = cls._extract_pool_names(ctx.get("active_pool"))
        if not active:
            active = cls._extract_pool_names(ctx.get("opening_slots_dynamic"), skip_disabled=True)
        standby = cls._extract_pool_names(ctx.get("standby_pool"))
        if not standby:
            standby = cls._extract_pool_names(ctx.get("standby_front_dynamic"))
        return active, standby

    @classmethod
    def _extract_trial_and_support(
        cls,
        ctx: dict[str, Any],
        progress: LiveTheaterProgress,
    ) -> tuple[list[str], list[str]]:
        trial_raw = (
            list(ctx.get("trial_characters") or [])
            + list(ctx.get("trial_opening_characters") or [])
        )
        trial_list = sorted({str(x).strip() for x in trial_raw if str(x).strip()})
        friend_support_val = getattr(progress, "friend_support", "") or ""
        support_raw = (
            ([friend_support_val] if friend_support_val else [])
            + list(ctx.get("support_characters") or [])
            + list(ctx.get("special_guests_and_support") or [])
        )
        support_list = sorted({str(x).strip() for x in support_raw if x and str(x).strip()})
        return trial_list, support_list

    @staticmethod
    def _load_roster_snapshot_flags(
        store: AccountStore,
        uid: str,
        sec: Any,
    ) -> tuple[set[str], set[str], set[str]]:
        """Return (owned_keys, unowned_special_guests, owned_special_guests) from read-only snapshot."""
        owned_keys: set[str] = set()
        unowned_sg: set[str] = set()
        owned_sg: set[str] = set()
        db_path = getattr(store, "db_path", None)
        if not db_path or not uid:
            return owned_keys, unowned_sg, owned_sg
        try:
            from ...importers import query_account_roster_snapshot

            snap = query_account_roster_snapshot(
                db_path=db_path,
                uid=uid,
                game_id=getattr(store, "game_id", None),
                special_guests=list(getattr(sec, "special_guests", ()) or ()),
                opening_characters=list(getattr(sec, "opening_characters", ()) or ()),
            )
            if snap.get("has_account"):
                owned_keys.update(
                    str(x).strip() for x in (snap.get("owned_keys") or []) if str(x).strip()
                )
                sg_info = snap.get("special_guests") or {}
                for nm in (sg_info.get("unowned") or []):
                    nm_s = str(nm).strip()
                    if nm_s:
                        unowned_sg.add(nm_s)
                for nm in (sg_info.get("owned") or []):
                    nm_s = str(nm).strip()
                    if nm_s:
                        owned_sg.add(nm_s)
        except Exception as exc:
            _LOG.debug("query_account_roster_snapshot skipped: %s", redact_text(str(exc)))
        return owned_keys, unowned_sg, owned_sg

    @staticmethod
    def _validate_base_url(url: str) -> str:
        clean = (url or "").strip().rstrip("/")
        parsed = urllib.parse.urlparse(clean)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower()
        is_loopback = host in ("127.0.0.1", "localhost", "::1")
        if scheme == "https" or (scheme == "http" and is_loopback):
            return clean
        raise ValueError(
            f"Insecure base_url rejected (HTTPS required for non-loopback host): {clean!r}"
        )

    def _get_cached_global_plan(self, sig: str) -> str:
        entry = self._global_plan_cache.get(sig)
        if not entry:
            return ""
        ts, plan = entry
        if (time.monotonic() - ts) > _GLOBAL_PLAN_CACHE_TTL_S:
            self._global_plan_cache.pop(sig, None)
            return ""
        self._global_plan_cache.move_to_end(sig)
        return plan

    def _set_cached_global_plan(self, sig: str, plan: str) -> None:
        if not plan:
            return
        self._global_plan_cache[sig] = (time.monotonic(), plan)
        self._global_plan_cache.move_to_end(sig)
        while len(self._global_plan_cache) > _GLOBAL_PLAN_CACHE_MAX:
            self._global_plan_cache.popitem(last=False)

    def build_messages(
        self,
        *,
        store: AccountStore,
        uid: str,
        progress: LiveTheaterProgress,
        screen_type: str = "card_select",
        card_options: list[str] | None = None,
        shop_options: list[str] | None = None,
        db: SeasonDatabase | None = None,
        extra_context: dict[str, Any] | None = None,
    ) -> list[dict[str, str]]:
        """Construct KV-prefix-cacheable messages with FULL untruncated roster + live screen delta."""
        season_db = db or SeasonDatabase()
        sec = season_db.get_active_season()

        boss_summaries = [
            {
                "act": st.act_range[0] if st.act_range else 0,
                "title": st.title_zh,
                "shield": st.shield_elements,
                "immune": st.immune_elements,
                "counter": st.counter_elements,
                "tags": st.danger_tags,
                "tip": st.quick_tip,
            }
            for st in sec.stages
            if st.is_boss
        ]
        blessing_summaries = [
            {
                "title": b.title_zh,
                "group": b.reaction_group,
                "tier": b.tier,
                "tip": b.quick_tip,
            }
            for b in sec.blessings
        ]

        try:
            full_prefix = store.build_full_prefix_context(
                uid=uid,
                season_id=sec.season_id,
                season_elements=sec.elements,
                boss_summaries=boss_summaries,
                blessing_summaries=blessing_summaries,
            )
        except KeyError:
            full_prefix = {
                "uid": uid,
                "season_id": sec.season_id,
                "season_elements": list(sec.elements),
                "boss_summaries": boss_summaries,
                "blessing_summaries": blessing_summaries,
                "account_synced": False,
                "roster": [],
            }
        # Keep full_prefix strictly stable (KV-cacheable); volatile fields go in user message.
        # Structured roster availability context via read-only importers snapshot
        ctx = extra_context or {}
        owned_keys = {
            str(r.get("key") or r.get("name") or "").strip()
            for r in (full_prefix.get("roster") or [])
            if isinstance(r, dict) and str(r.get("key") or r.get("name") or "").strip()
        }
        disabled_set = {
            str(item.get("name") or item.get("key") or "").strip()
            if isinstance(item, dict)
            else str(item).strip()
            for item in (ctx.get("disabled_special_guests") or [])
            if (isinstance(item, dict) and str(item.get("name") or item.get("key") or "").strip())
            or (not isinstance(item, dict) and str(item).strip())
        }
        unowned_set = {str(x).strip() for x in (ctx.get("unowned_characters") or []) if str(x).strip()}
        snap_owned, snap_unowned_sg, _snap_owned_sg = self._load_roster_snapshot_flags(store, uid, sec)
        if snap_owned:
            owned_keys.update(snap_owned)
        for nm_s in snap_unowned_sg:
            unowned_set.add(nm_s)
            disabled_set.add(nm_s)
        trial_list, friend_support_list = self._extract_trial_and_support(ctx, progress)
        roster_status = {
            "owned": sorted(owned_keys),
            "unowned": sorted(unowned_set),
            "disabled_special_guests": sorted(disabled_set),
            "trial": trial_list,
            "friend_support": friend_support_list,
        }
        full_prefix = {k:v for k,v in full_prefix.items() if k not in ("uid","roster_hash")}
        if isinstance(full_prefix.get("account"), dict):
            full_prefix["account"] = {k:v for k,v in full_prefix["account"].items()
                                      if k not in ("uid","roster_hash")}
        system_content = (
            SYSTEM_ROLE_HEADER
            + "\n\n【稳定账号与赛季数据（前缀缓存区）】\n"
            + json.dumps(full_prefix, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )

        vigor_map_live = self._canonicalize_vigor_map(progress.vigor_map or {}, prof=store.get_account(uid))
        available_positive_vigor = sorted(
            str(k) for k, v in vigor_map_live.items() if int(v) > 0
        )
        exhausted_zero_vigor = sorted(
            str(k) for k, v in vigor_map_live.items() if int(v) <= 0
        )
        active_pool_raw, standby_pool_raw = self._extract_pools(ctx)
        live_state: dict[str, Any] = {
            "screen_type": screen_type,
            "current_act": progress.current_act,
            "max_act": progress.max_act,
            "fantasia_flowers": progress.fantasia_flowers,
            "vigor_map": vigor_map_live,
            "available_positive_vigor": available_positive_vigor,
            "exhausted_zero_vigor": exhausted_zero_vigor,
            "active_blessings": progress.active_blessings,
            "mystery_caches": progress.mystery_caches,
            "card_options": card_options or [],
            "shop_options": shop_options or [],
            "roster_status": roster_status,
        }
        if active_pool_raw:
            live_state["active_pool"] = active_pool_raw
        if standby_pool_raw:
            live_state["standby_pool"] = standby_pool_raw
        if active_pool_raw or standby_pool_raw:
            live_state["pool_constraint"] = (
                "仅允许从 active_pool 且耐力 > 0 的角色中选人；"
                "standby_pool（尚未抽取）禁止放进 start_4 / keep_2 / recommended_squad。"
            )
        if extra_context:
            live_state["live_extra_context"] = {k:v for k,v in extra_context.items()
                                                if k != "uid" and not k.endswith("_raw_text")}
        user_content = (
            "【当前实时局内状态】\n"
            + (
                "【选人池硬约束】仅允许从 active_pool 且耐力 > 0 的角色中选人；"
                "standby_pool（尚未抽取）禁止放进 start_4 / keep_2 / recommended_squad。\n"
                if (active_pool_raw or standby_pool_raw)
                else ""
            )
            + json.dumps(live_state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
        return [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_content},
        ]

    def _http_request(self, body: dict[str, Any], *, stream=False) -> urllib.request.Request:
        try:
            safe_base = self._validate_base_url(self.base_url)
            if urllib.parse.urlparse(safe_base).username is not None:
                raise ValueError
        except ValueError:
            raise ValueError("网关地址无效") from None
        url = f"{safe_base}/chat/completions"
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream, application/json" if stream else "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )

    def fast_requests_enabled(self) -> bool:
        from ...overlay_settings import read_settings
        return read_settings(self._overlay_settings_path).get("fast_requests", True)

    def set_transport_diagnostics(self, emit: Callable | None) -> None:
        self._transport_emit = emit

    def _request(self, body: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        req = self._http_request(body)
        req_timeout = self._effective_timeout() if timeout is None else max(1.0, float(timeout))
        with _GatewayTiming(getattr(self, "_transport_emit", None), "json") as timing:
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                timing.headers_ms = timing.elapsed()
                prefix = b""
                if callable(getattr(type(resp), "read1", None)):
                    prefix = resp.read1(8192)
                    if prefix:
                        timing.first_body_ms = timing.elapsed()
                        timing.body_bytes = len(prefix)
                raw = prefix + resp.read()
                timing.body_bytes = len(raw)
                packet = _completion_packet(raw)
                try:
                    timing.text(packet["choices"][0]["message"]["content"])
                except (KeyError, TypeError, IndexError):
                    pass  # Tool calls and nonstandard gateways may have no text.
                return packet

    def _stream_planning(self, body, *, timeout, on_content, progress_budget):
        return self._stream_request(body, timeout=timeout, on_content=on_content,
                                    progress_budget=progress_budget)

    def _stream_request(self, body: dict[str, Any], *, timeout: float, progress_budget=None,
                        on_content: Callable[[str], None]) -> dict[str, Any]:
        """One HTTP attempt. Forward cumulative visible text for choice zero only."""
        if not math.isfinite(timeout) or timeout <= 0 or not callable(on_content):
            raise ValueError("流式请求参数无效")
        start = time.monotonic()
        deadline = start + timeout
        thinking_off = body.get("thinking") == {"type": "disabled"}
        if progress_budget and progress_budget > timeout:
            # A gateway may continue streaming reasoning despite the off flag.
            # Preserve initial latency tolerance, but reserve the last fifth
            # of the stage for visible output. Only content can use that time.
            reasoning_limit = start + max(timeout, .8 * progress_budget) if thinking_off else None
            deadline = _ProgressDeadline(deadline, start + progress_budget, reasoning_limit)
        request = self._http_request(dict(body, stream=True), stream=True)
        with _GatewayTiming(getattr(self, "_transport_emit", None), "stream",
                            thinking_off=thinking_off, router_flag=body.get("enable_thinking") is False) as timing:
            with urllib.request.urlopen(request, timeout=_time_left(deadline)) as resp:
                timing.headers_ms = timing.elapsed()
                try:
                    return _read_completion(resp, deadline, on_content, timing)
                except TimeoutError:
                    if thinking_off and timing.reasoning_events and timing.first_text_ms is None:
                        raise GatewayResponseError("reasoning_only", "已请求关闭思考，网关持续推理但未返回正文") from None
                    raise

    @staticmethod
    def _parse_json_content(content: str) -> dict[str, Any]:
        text = (content or "").strip()
        fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL | re.IGNORECASE)
        if fence:
            text = fence.group(1).strip()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            start, end = text.find("{"), text.rfind("}")
            if start < 0 or end <= start:
                raise ValueError("DeepSeek response is not a JSON object")
            parsed = json.loads(text[start : end + 1])
        if not isinstance(parsed, dict):
            raise ValueError("DeepSeek response JSON is not an object")
        return parsed

    @staticmethod
    def _parse_raw_response(raw: dict[str, Any]) -> dict[str, Any]:
        try:
            choice = raw["choices"][0]
            message = choice["message"]
            finish = choice.get("finish_reason", "")
        except (KeyError, IndexError, TypeError):
            raise GatewayResponseError("invalid_packet", "在线候选结构无效") from None

        if not isinstance(message, dict):
            raise GatewayResponseError("invalid_packet", "在线消息结构无效")
        tool_calls = message.get("tool_calls") or []
        if tool_calls:
            if not isinstance(tool_calls, list):
                raise GatewayResponseError("invalid_packet", "在线工具列表无效")
            tc0 = tool_calls[0]
            if not isinstance(tc0, dict):
                raise GatewayResponseError("invalid_packet", "在线工具结构无效")
            fn = tc0.get("function") or {}
            if not isinstance(fn, dict):
                raise GatewayResponseError("invalid_packet", "在线工具参数结构无效")
            fn_name = str(fn.get("name") or "").strip()
            if fn_name != "submit_decision":
                raise GatewayResponseError("invalid_packet", "在线模型返回未知工具")
            arguments = fn.get("arguments")
            if arguments:
                return DeepSeekTheaterAnalyst._parse_json_content(str(arguments))

        content = message.get("content")
        if not content:
            if finish not in ("stop", "length", "tool_calls", "content_filter", "function_call"):
                finish = "unknown"
            diagnostic = f"DeepSeek returned empty content (finish_reason={finish})"
            if message.get("reasoning_content") or message.get("reasoning"):
                raise GatewayResponseError("reasoning_only", diagnostic)
            raise GatewayResponseError("empty_response", diagnostic)
        return DeepSeekTheaterAnalyst._parse_json_content(str(content))

    def _post_chat_completions(
        self,
        messages: list[dict[str, str]],
        *,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        is_ollama = self._is_ollama()
        is_gemini = self._is_gemini_thinking()
        eff_timeout = self._effective_timeout()
        downgrade_codes = (
            (400, 404, 405, 422, 500, 501)
            if self._is_compat_downgrade_provider()
            else (400, 422)
        )
        max_tokens = 4096 if is_gemini else 2000
        active_messages = messages
        merged_system_once = False

        def _build_attempts(msgs: list[dict[str, str]]) -> list[tuple[str, dict[str, Any]]]:
            base: dict[str, Any] = {
                "model": self.planning_routes.get("choice") or self.model,
                "temperature": 0.1,
                # Gateway reasoning models burn tokens in `reasoning_content`; 2000 works
                # for DeepSeek/Baidu gateways, while Gemini thinking models need 4096.
                "max_tokens": max_tokens,
                "messages": msgs,
            }
            if self.planning_routes.get("thinking_off"):
                base["thinking"] = {"type":"disabled"}
            elif self.reasoning_effort:
                base["reasoning_effort"] = self.reasoning_effort

            out: list[tuple[str, dict[str, Any]]] = []
            # Local Ollama backends frequently reject forced object-form tool_choice;
            # skip directly to json_object -> plain fallback.
            if self._tools_mode and not is_ollama:
                out.append(
                    (
                        "tools",
                        {
                            **base,
                            "tools": [DECISION_TOOL_SCHEMA],
                            "tool_choice": {
                                "type": "function",
                                "function": {"name": "submit_decision"},
                            },
                        },
                    )
                )
            if self._json_mode:
                out.append(("json", {**base, "response_format": {"type": "json_object"}}))
            out.append(("plain", base))
            return out

        if deadline is None:
            deadline = time.monotonic() + self._effective_total_budget()
        last_exc: Exception | None = None
        for mode, body in _build_attempts(active_messages):
            # Re-sync messages in case a prior mode fell back to merged system->user.
            if body.get("messages") is not active_messages:
                body = {**body, "messages": active_messages}
            transient_retries = 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 1.0:
                    if last_exc is None:
                        last_exc = TimeoutError(
                            f"DeepSeek total budget exceeded ({self._effective_total_budget():.0f}s)"
                        )
                    break
                try:
                    return self._parse_raw_response(
                        self._request(body, timeout=min(eff_timeout, remaining))
                    )
                except urllib.error.HTTPError as exc:
                    last_exc = exc
                    if exc.code in (429, 503) and transient_retries < 1:
                        remaining_after = deadline - time.monotonic()
                        backoff_s = min(1.0, max(0.0, remaining_after - 1.5))
                        if backoff_s > 0.0:
                            transient_retries += 1
                            _LOG.warning(
                                "DeepSeek HTTP %s in mode=%s; retrying once in %.2fs",
                                exc.code,
                                mode,
                                backoff_s,
                            )
                            time.sleep(backoff_s)
                            continue
                    if (
                        exc.code in (400, 422)
                        and not merged_system_once
                        and self._is_compat_downgrade_provider()
                    ):
                        hint = self._read_http_error_hint(exc).lower()
                        if any(tok in hint for tok in ("system", "developer", "role")):
                            merged = self._merge_system_into_user(active_messages)
                            if merged is not None:
                                merged_system_once = True
                                active_messages = merged
                                body = {**body, "messages": active_messages}
                                _LOG.warning(
                                    "Provider %s rejected system role (HTTP %s); merging into user and retrying mode=%s",
                                    self.provider or "unknown",
                                    exc.code,
                                    mode,
                                )
                                continue
                    if exc.code not in downgrade_codes:
                        raise
                    _LOG.warning(
                        "DeepSeek HTTP %s in mode=%s (provider=%s); downgrading request format",
                        exc.code,
                        mode,
                        self.provider or "default",
                    )
                    if mode == "tools":
                        self._tools_mode = False
                    elif mode == "json":
                        self._json_mode = False
                    break
                except ValueError as exc:
                    last_exc = exc
                    if mode == "tools":
                        self._tools_mode = False
                    elif mode == "json":
                        self._json_mode = False
                    break
        assert last_exc is not None
        raise last_exc

    @staticmethod
    def _build_alias_map(prof: Any) -> dict[str, str]:
        """Map character keys, CN/EN names, and aliases (case-insensitive) to canonical account keys."""
        alias: dict[str, str] = {}
        if prof is not None:
            catalog = AvatarCatalog.load_default()
            for c in prof.characters:
                alias[c.key] = c.key
                alias[c.key.lower()] = c.key
                spec = catalog.resolve(c.key)
                if spec is not None:
                    for name in (spec.name, spec.name_en, *spec.aliases):
                        if name:
                            ns = str(name).strip()
                            alias[ns] = c.key
                            alias[ns.lower()] = c.key
                zh = _EN_TO_ZH_SUPPLEMENT.get(c.key)
                if zh:
                    alias[zh] = c.key
            fk = getattr(prof, "friend_support_key", "") or ""
            if fk:
                alias.setdefault(fk, fk)
                alias.setdefault(fk.lower(), fk)
                zh = _EN_TO_ZH_SUPPLEMENT.get(fk)
                if zh:
                    alias.setdefault(zh, fk)
        return alias

    @classmethod
    def _canonicalize_vigor_map(cls, vigor_map: dict[str, Any], prof: Any = None) -> dict[str, int]:
        """Normalize vigor_map keys (CN/EN/alias) to canonical keys and include prof vigor<=0 entries."""
        alias = cls._build_alias_map(prof)
        out: dict[str, int] = {}
        for raw_k, raw_v in (vigor_map or {}).items():
            ks = str(raw_k).strip()
            if not ks:
                continue
            canon = alias.get(ks) or alias.get(ks.lower()) or ks
            val = int(raw_v)
            # If the same canonical key appears twice with conflicting values, keep the stricter (lower) vigor.
            if canon in out:
                out[canon] = min(out[canon], val)
            else:
                out[canon] = val
        if prof is not None:
            for c in prof.characters:
                if c.key not in out and int(getattr(c, "vigor", 2)) <= 0:
                    out[c.key] = int(c.vigor)
        return out

    @classmethod
    def _ground_squad(cls, raw_squad: list[Any], prof: Any) -> list[str]:
        """Keep only characters the account actually owns (or its friend support)."""
        if prof is None:
            return [str(x) for x in raw_squad][:4]
        alias = cls._build_alias_map(prof)
        out: list[str] = []
        for raw_name in raw_squad:
            ns = str(raw_name).strip()
            key = alias.get(ns) or alias.get(ns.lower())
            if key and key not in out:
                out.append(key)
        return out[:4]

    def analyze_live_decision(
        self,
        *,
        store: AccountStore,
        uid: str,
        progress: LiveTheaterProgress,
        screen_type: str = "card_select",
        card_options: list[str] | None = None,
        shop_options: list[str] | None = None,
        db: SeasonDatabase | None = None,
        extra_context: dict[str, Any] | None = None,
    ) -> LiveDecisionResult:
        """Run real-time DeepSeek reasoning for the current live screen, with transparent error reporting."""
        season_db = db or SeasonDatabase()
        store.save_live_progress(progress)
        self.last_error = ""
        prof = store.get_account(uid)

        if self.provider != "offline" and (self.api_key or self._is_loopback(self.base_url)):
            started = time.perf_counter()
            outer_deadline = time.monotonic() + self._effective_total_budget()
            try:
                messages = self.build_messages(
                    store=store,
                    uid=uid,
                    progress=progress,
                    screen_type=screen_type,
                    card_options=card_options,
                    shop_options=shop_options,
                    db=season_db,
                    extra_context=extra_context,
                )
                parsed = self._post_chat_completions(messages, deadline=outer_deadline)

                ctx = extra_context or {}
                sec_active = season_db.get_active_season()
                disabled_raw = ctx.get("disabled_special_guests") or []
                unowned_raw = ctx.get("unowned_characters") or []
                disabled_names: set[str] = set()
                for item in (*disabled_raw, *unowned_raw):
                    if isinstance(item, dict):
                        nm = str(item.get("name") or item.get("key") or "").strip()
                        if nm:
                            disabled_names.add(nm)
                    else:
                        nm = str(item).strip()
                        if nm:
                            disabled_names.add(nm)

                # Reuse read-only account roster snapshot during post-processing to block unowned / disabled special guests.
                _snap_owned, snap_unowned_sg, snap_owned_sg = self._load_roster_snapshot_flags(
                    store, uid, sec_active
                )
                disabled_names.update(snap_unowned_sg)

                canon_vigor_map = self._canonicalize_vigor_map(progress.vigor_map or {}, prof=prof)
                exhausted_keys = {k for k, v in canon_vigor_map.items() if int(v) <= 0}
                exhausted_keys_lower = {k.lower() for k in exhausted_keys}
                available_positive_keys = sorted(k for k, v in canon_vigor_map.items() if int(v) > 0)
                alias_map = self._build_alias_map(prof)

                # When prof is None, build a whitelist strictly from opening/trial/support and confirmed-owned
                # special guests (NEVER unconditionally whitelist sec_active.special_guests).
                fallback_alias_map: dict[str, str] = {}
                fallback_allowed_keys: set[str] = set()
                if prof is None:
                    trial_wl, support_wl = self._extract_trial_and_support(ctx, progress)
                    raw_whitelist = (
                        list(getattr(sec_active, "opening_characters", ()) or ())
                        + sorted(snap_owned_sg)
                        + trial_wl
                        + support_wl
                    )
                    catalog = AvatarCatalog.load_default()
                    for item in raw_whitelist:
                        nm = str(item or "").strip()
                        if not nm:
                            continue
                        spec = catalog.resolve(nm)
                        canon_k = (spec.name or spec.name_en or nm) if spec is not None else nm
                        fallback_allowed_keys.add(canon_k)
                        fallback_alias_map[nm] = canon_k
                        fallback_alias_map[nm.lower()] = canon_k
                        fallback_alias_map[canon_k] = canon_k
                        fallback_alias_map[canon_k.lower()] = canon_k
                        if spec is not None:
                            for al_n in (spec.name, spec.name_en, *spec.aliases):
                                if al_n:
                                    ans = str(al_n).strip()
                                    fallback_alias_map[ans] = canon_k
                                    fallback_alias_map[ans.lower()] = canon_k
                        zh = _EN_TO_ZH_SUPPLEMENT.get(canon_k)
                        if zh:
                            fallback_alias_map[zh] = canon_k

                active_alias_map = alias_map if prof is not None else fallback_alias_map

                def _canon_key(nm: str) -> str:
                    s = str(nm or "").strip()
                    return active_alias_map.get(s) or active_alias_map.get(s.lower()) or s

                disabled_keys = {_canon_key(nm) for nm in disabled_names if str(nm).strip()}
                disabled_keys_lower = {k.lower() for k in disabled_keys}
                disabled_names_lower = {nm.lower() for nm in disabled_names}

                if prof is None and fallback_allowed_keys and disabled_names:
                    fallback_allowed_keys = {
                        k for k in fallback_allowed_keys
                        if k not in disabled_keys
                        and k.lower() not in disabled_keys_lower
                        and k not in disabled_names
                        and k.lower() not in disabled_names_lower
                    }

                active_pool_raw, standby_pool_raw = self._extract_pools(ctx)
                active_pool_keys = {_canon_key(nm) for nm in active_pool_raw if str(nm).strip()}
                active_pool_keys_lower = {k.lower() for k in active_pool_keys}
                active_pool_raw_lower = {nm.lower() for nm in active_pool_raw}

                def _as_str_list(val: Any) -> list[str]:
                    if not isinstance(val, list):
                        return []
                    return [
                        str(x).strip()
                        for x in val
                        if isinstance(x, (str, int, float))
                        and not isinstance(x, bool)
                        and str(x).strip()
                    ]

                def _scrub_fg(text: str) -> str:
                    out = (text or "").strip()
                    for marker in BANNED_OUTPUT_MARKERS:
                        out = out.replace(marker, "").strip()
                    return out

                def _filter_fallback_whitelist(raw_names: list[str], limit: int) -> list[str]:
                    if not fallback_allowed_keys:
                        return raw_names[:limit]
                    out: list[str] = []
                    for nm in raw_names:
                        ck = active_alias_map.get(nm) or active_alias_map.get(nm.lower())
                        if ck and ck in fallback_allowed_keys and nm not in out:
                            out.append(nm)
                    return out[:limit]

                def _post_process_parsed(
                    p: dict[str, Any],
                ) -> tuple[list[str], list[str], list[str], int | None, str, str, str, str, list[str], list[str], list[str], list[str]]:
                    idx_raw = p.get("recommended_card_index")
                    if isinstance(idx_raw, bool):
                        idx_raw = None
                    elif isinstance(idx_raw, str) and idx_raw.strip().isdigit():
                        idx_raw = int(idx_raw.strip())
                    idx_v = (
                        int(idx_raw)
                        if isinstance(idx_raw, (int, float)) and not isinstance(idx_raw, bool)
                        else None
                    )
                    if idx_v is not None and idx_v < 0:
                        idx_v = None
                    if idx_v is not None and card_options:
                        idx_v = max(0, min(idx_v, len(card_options) - 1))
                    raw_s4 = _as_str_list(p.get("start_4"))
                    raw_k2 = _as_str_list(p.get("keep_2"))
                    raw_sq = _as_str_list(p.get("recommended_squad"))
                    if not raw_sq and raw_s4:
                        raw_sq = list(raw_s4[:4])
                    if prof is not None:
                        s4_l = self._ground_squad(raw_s4, prof)[:4]
                        k2_l = [] if progress.current_act >= progress.max_act else self._ground_squad(raw_k2, prof)[:2]
                        sq_l = self._ground_squad(raw_sq, prof)
                    else:
                        s4_l = _filter_fallback_whitelist(raw_s4, 4)
                        k2_l = [] if progress.current_act >= progress.max_act else _filter_fallback_whitelist(raw_k2, 2)
                        sq_l = _filter_fallback_whitelist(raw_sq, 6)

                    w_l: list[str] = []
                    removed_dis: list[str] = []
                    if disabled_names:
                        def _is_disabled(nm: str) -> bool:
                            ck = _canon_key(nm)
                            return (
                                ck in disabled_keys
                                or ck.lower() in disabled_keys_lower
                                or nm in disabled_names
                                or nm.lower() in disabled_names_lower
                            )

                        removed_dis = sorted({
                            nm for nm in (s4_l + k2_l + sq_l)
                            if _is_disabled(nm)
                        })
                        if removed_dis:
                            s4_l = [nm for nm in s4_l if not _is_disabled(nm)]
                            k2_l = [nm for nm in k2_l if not _is_disabled(nm)]
                            sq_l = [nm for nm in sq_l if not _is_disabled(nm)]
                            msg = f"已剔除灰态/未拥有角色：{', '.join(removed_dis)}"
                            w_l.append(msg)
                            _LOG.warning("[WARN] %s", msg)

                    removed_ex: list[str] = []
                    if exhausted_keys:
                        def _is_exhausted(nm: str) -> bool:
                            ck = _canon_key(nm)
                            return ck in exhausted_keys or ck.lower() in exhausted_keys_lower

                        removed_ex = sorted({
                            nm for nm in (s4_l + k2_l + sq_l)
                            if _is_exhausted(nm)
                        })
                        if removed_ex:
                            s4_l = [nm for nm in s4_l if not _is_exhausted(nm)]
                            k2_l = [nm for nm in k2_l if not _is_exhausted(nm)]
                            sq_l = [nm for nm in sq_l if not _is_exhausted(nm)]
                            msg = f"已剔除耐力耗尽角色：{', '.join(removed_ex)}"
                            w_l.append(msg)
                            _LOG.warning("[WARN] %s", msg)

                    removed_out: list[str] = []
                    if active_pool_keys:
                        def _in_active_pool(nm: str) -> bool:
                            ck = _canon_key(nm)
                            return (
                                ck in active_pool_keys
                                or ck.lower() in active_pool_keys_lower
                                or nm in active_pool_raw
                                or nm.lower() in active_pool_raw_lower
                            )

                        removed_out = sorted({
                            nm for nm in (s4_l + k2_l + sq_l)
                            if not _in_active_pool(nm)
                        })
                        if removed_out:
                            s4_l = [nm for nm in s4_l if _in_active_pool(nm)]
                            k2_l = [nm for nm in k2_l if _in_active_pool(nm)]
                            sq_l = [nm for nm in sq_l if _in_active_pool(nm)]
                            msg = f"已剔除未入池角色(outside_active_pool)：{', '.join(removed_out)}"
                            w_l.append(msg)
                            _LOG.warning("[WARN] %s", msg)

                    v_txt = normalize_en_names_to_zh(
                        _scrub_fg(decode_literal_escapes(str(p.get("short_verdict", ""))))
                    ).replace("\n", " ").strip()
                    d_txt = normalize_en_names_to_zh(
                        _scrub_fg(decode_literal_escapes(str(p.get("detailed_reasoning", ""))))
                    )
                    r_txt = normalize_en_names_to_zh(
                        _scrub_fg(decode_literal_escapes(str(p.get("rotation_tip", ""))))
                    ).replace("\n", " ").strip()
                    gp_txt = str(p.get("global_plan", "")).strip()
                    return s4_l, k2_l, sq_l, idx_v, v_txt, d_txt, r_txt, gp_txt, w_l, removed_ex, removed_dis, removed_out

                (
                    start_4_list,
                    keep_2_list,
                    squad_list,
                    idx_val,
                    fg_verdict,
                    fg_detail,
                    fg_rotation_tip,
                    bg_global_plan,
                    warnings,
                    removed_exhausted,
                    removed_disabled,
                    removed_outside_pool,
                ) = _post_process_parsed(parsed)

                # If filtering exhausted, disabled/unowned, or outside_active_pool characters left a squad
                # screen below 4 units, either trigger at most 1 targeted live DeepSeek retry (sharing
                # outer_deadline) or warn cleanly without fabricating a fake 4-unit squad.
                eligible_pool_keys = (
                    sorted(
                        k for k in available_positive_keys
                        if (
                            k in active_pool_keys
                            or k.lower() in active_pool_keys_lower
                        )
                    )
                    if (active_pool_keys and canon_vigor_map)
                    else (sorted(active_pool_keys) if active_pool_keys else available_positive_keys)
                )
                target_sq = start_4_list if screen_type == "team_setup" else (squad_list or start_4_list)
                if (
                    screen_type in ("team_setup", "squad_select")
                    and len(target_sq) < 4
                    and (canon_vigor_map or removed_disabled or removed_outside_pool)
                ):
                    if (canon_vigor_map or active_pool_keys) and len(eligible_pool_keys) < 4:
                        msg = (
                            f"可用候选角色仅剩 {len(eligible_pool_keys)} 名（不足 4 人），"
                            "无法组成满编队；已剔除不可用/未入池角色，未伪造补位"
                        )
                        warnings.append(msg)
                        _LOG.warning("[WARN] %s", msg)
                    else:
                        reason_parts: list[str] = []
                        if removed_exhausted:
                            reason_parts.append(f"包含已力竭角色：{', '.join(removed_exhausted)}")
                        if removed_disabled:
                            reason_parts.append(f"包含灰态/未拥有角色：{', '.join(removed_disabled)}")
                        if removed_outside_pool:
                            reason_parts.append(
                                f"包含未入池角色(outside_active_pool)：{', '.join(removed_outside_pool)}"
                            )
                        retry_feedback = (
                            "【重试纠偏】上一轮你推荐的配队"
                            + ("，".join(reason_parts) + "，" if reason_parts else "")
                            + f"剔除后不足 4 人（仅剩 {len(target_sq)} 人）。"
                            + (
                                (
                                    "请严格只从以下本幕 active_pool ∩ (vigor > 0) 允许候选池中重新挑选满 4 人不重复配队："
                                    if active_pool_keys
                                    else "请严格只从以下正耐力可用角色中重新挑选满 4 人不重复配队："
                                )
                                + f"{json.dumps(eligible_pool_keys, ensure_ascii=False)}。"
                                if eligible_pool_keys
                                else "请重新挑选满 4 人不重复可用配队，严格避开灰态/未拥有/未入池角色。"
                            )
                            + "严格禁选任何 exhausted_zero_vigor、disabled_special_guests/unowned 或 standby_pool（尚未抽取）角色；"
                            + "short_verdict/detailed_reasoning/rotation_tip 一律用纯中文角色名，禁止字面量 \\n；"
                            + ("当前为终幕，keep_2 必须返回 []。" if progress.current_act >= progress.max_act else "")
                        )
                        try:
                            retry_messages = [*messages, {"role": "user", "content": retry_feedback}]
                            retry_parsed = self._post_chat_completions(
                                retry_messages,
                                deadline=outer_deadline,
                            )
                            (
                                r_s4,
                                r_k2,
                                r_sq,
                                r_idx,
                                r_v,
                                r_d,
                                r_r,
                                r_gp,
                                r_w,
                                _r_rem,
                                _r_dis,
                                _r_out,
                            ) = _post_process_parsed(retry_parsed)
                            r_target = r_s4 if screen_type == "team_setup" else (r_sq or r_s4)

                            def _missing_field_count(
                                v: str, d: str, r: str, k2: list[str], sq: list[str]
                            ) -> int:
                                missing = 0
                                if not v:
                                    missing += 1
                                if not d:
                                    missing += 1
                                if not r:
                                    missing += 1
                                if not sq:
                                    missing += 1
                                if (
                                    screen_type == "team_setup"
                                    and progress.current_act < progress.max_act
                                    and len(k2) < 2
                                ):
                                    missing += 1
                                return missing

                            orig_missing = _missing_field_count(
                                fg_verdict, fg_detail, fg_rotation_tip, keep_2_list, squad_list
                            )
                            retry_missing = _missing_field_count(r_v, r_d, r_r, r_k2, r_sq)
                            strictly_better = bool(r_v) and (
                                len(r_target) > len(target_sq)
                                or (len(r_target) == len(target_sq) and retry_missing < orig_missing)
                            )
                            if strictly_better:
                                start_4_list, keep_2_list, squad_list = r_s4, r_k2, r_sq
                                if r_idx is not None:
                                    idx_val = r_idx
                                fg_verdict, fg_detail, fg_rotation_tip = r_v, r_d, r_r
                                if r_gp:
                                    bg_global_plan = r_gp
                                warnings.append(
                                    f"已触发1次定向重试替换不可用角色（重试后 {len(r_target)}/4 人）"
                                )
                                warnings.extend(r_w)
                            else:
                                warnings.append(
                                    f"定向重试未严格改善结果（原 {len(target_sq)} 人 / 缺 {orig_missing} 项，重试 {len(r_target)} 人 / 缺 {retry_missing} 项），保留上一轮结论"
                                )
                        except Exception as retry_exc:
                            warnings.append(
                                f"不可用角色替换定向重试失败：{type(retry_exc).__name__}: {redact_text(str(retry_exc))}"
                            )

                if not fg_verdict:
                    return LiveDecisionResult(
                        short_verdict="DeepSeek 响应缺少 short_verdict",
                        detailed_reasoning="• 上游返回 JSON 缺少必填字段 short_verdict，已拒绝伪造兜底推荐",
                        recommended_squad=[],
                        recommended_card_index=None,
                        source="error",
                        error="missing_short_verdict",
                        latency_ms=round((time.perf_counter() - started) * 1000.0, 1),
                        warnings=warnings,
                    )
                standby_pool = standby_pool_raw
                sig = f"{uid}:{compute_state_signature({'season_id': sec_active.season_id, 'scene_state': screen_type, 'act': progress.current_act, 'opening_cast': squad_list or start_4_list, 'standby_pool': standby_pool, 'disabled_special_guests': sorted(disabled_names), 'stamina': progress.vigor_map or {}, 'candidate_cards': card_options or []})}"
                if bg_global_plan:
                    self._set_cached_global_plan(sig, bg_global_plan)
                    self.last_global_plan = bg_global_plan
                else:
                    cached_plan = self._get_cached_global_plan(sig)
                    if cached_plan:
                        bg_global_plan = cached_plan

                return LiveDecisionResult(
                    short_verdict=fg_verdict,
                    detailed_reasoning=fg_detail,
                    recommended_squad=squad_list,
                    recommended_card_index=idx_val,
                    source="deepseek",
                    latency_ms=round((time.perf_counter() - started) * 1000.0, 1),
                    global_plan=bg_global_plan,
                    start_4=start_4_list,
                    keep_2=keep_2_list,
                    warnings=warnings,
                    rotation_tip=fg_rotation_tip,
                )
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {redact_text(str(exc))}"
                _LOG.warning("Remote AI call failed: %s", self.last_error)
                return LiveDecisionResult(
                    short_verdict="DeepSeek 调用失败",
                    detailed_reasoning=f"• 远端 AI 请求失败：{self.last_error}\n• 已禁用静默离线规则兜底，请检查 API Key、网络或网关状态",
                    recommended_squad=[],
                    recommended_card_index=None,
                    source="error",
                    error=self.last_error,
                    latency_ms=round((time.perf_counter() - started) * 1000.0, 1),
                )

        if self.provider != "offline":
            self.last_error = "missing_api_key: 未配置 API Key（如需离线规则请显式切换 provider=offline）"
            return LiveDecisionResult(
                short_verdict="未配置 API Key",
                detailed_reasoning="• 当前未配置 API Key，已禁用静默离线规则兜底；请在设置中填写 Key 或显式切换为 offline 模式",
                recommended_squad=[],
                recommended_card_index=None,
                source="error",
                error=self.last_error,
            )

        # Deterministic offline rules (only when self.provider == "offline" explicitly)
        roster_live: list[RosterCharacter] = []
        if prof:
            for c in prof.characters:
                v = progress.vigor_map.get(c.key, c.vigor)
                roster_live.append(
                    RosterCharacter(
                        key=c.key,
                        level=c.level,
                        constellation=c.constellation,
                        vigor=v,
                        is_carry=c.is_carry,
                        power_score=c.power_score,
                        element=c.element,
                        tags=c.tags,
                    )
                )
            if prof.friend_support_key:
                fv = progress.vigor_map.get(prof.friend_support_key, 2)
                roster_live.append(
                    RosterCharacter(
                        key=prof.friend_support_key,
                        level=90,
                        constellation=6,
                        vigor=fv,
                        is_carry=True,
                        power_score=prof.friend_support_power,
                        is_friend_support=True,
                    )
                )

        ctx = extra_context or {}
        active, standby = self._extract_pools(ctx)
        disabled = self._extract_pool_names(ctx.get("disabled_special_guests"))
        for field in ("opening_slots_dynamic", "standby_front_dynamic", "active_pool", "standby_pool"):
            disabled.extend(self._extract_pool_names([
                s for s in ctx.get(field) or [] if isinstance(s, dict) and s.get("disabled")
            ]))
        setup = screen_type in ("team_setup", "run_confirm_modal")
        if screen_type == "run_confirm_modal":
            ctx = {**ctx, "scene_gate_state": "run_confirm_modal"}
        season = season_db.get_active_season()
        if setup or screen_type == "squad_select":
            squad, keep, short, reasons = plan_team(
                season, ctx, roster_live, progress.vigor_map, normalize_en_names_to_zh,
                setup=setup, active=active, standby=standby, disabled=disabled,
            )
            detail = "\n".join(f"• {line}" for line in reasons)
            self.last_global_plan = detail
            return LiveDecisionResult(
                short_verdict=short, detailed_reasoning=detail, recommended_squad=squad,
                start_4=squad, keep_2=keep, global_plan=detail, source="offline-rules",
            )

        if not card_options or len(card_options) < 2:
            return LiveDecisionResult(
                short_verdict="等待识别完整卡牌", detailed_reasoning="请让两张以上卡牌标题完整显示",
                source="offline-rules",
            )
        if active:
            # Owned or standby characters might not be available in this act.
            eligible = set(map(normalize_en_names_to_zh, active))
            eligible.difference_update(map(normalize_en_names_to_zh, disabled + standby))
            roster_live = [c for c in roster_live if normalize_en_names_to_zh(c.key) in eligible]
        run_state = TheaterRunState(
            current_act=progress.current_act,
            max_act=progress.max_act,
            fantasia_flowers=progress.fantasia_flowers,
            roster=roster_live,
            active_blessings=progress.active_blessings,
            investment_tier=prof.investment_tier if prof else "low",
        )
        elems = [c.element for c in roster_live if c.vigor > 0 and c.element]
        pick = season_db.rank_event_cards(
            card_options, act=progress.current_act, available_elements=elems if active else [], season=season,
        )
        best = pick.ranked[0]
        if best.match is None:
            blessings = season_db.rank_blessing_cards(card_options, season=season)
            idx, blessing, _ = blessings[0]
            if blessing is None or any(opt.match for opt in pick.ranked):
                return LiveDecisionResult(
                    short_verdict="卡牌信息不足 · 请重新识别", detailed_reasoning=pick.detailed_reasoning,
                    source="offline-rules",
                )
            return LiveDecisionResult(
                short_verdict=f"选第{idx + 1}张 · {blessing.title_zh}",
                detailed_reasoning=blessing.quick_tip or "按当期祝福表排序",
                recommended_card_index=idx, source="offline-rules",
            )
        detail = pick.detailed_reasoning
        if active:
            detail += "\n" + advise_theater_choice(run_state, card_options).detailed_reasoning
        else:
            detail += "\n当前出战池未确认，暂按本期关卡难度比较。"
        return LiveDecisionResult(
            short_verdict=pick.short_verdict, detailed_reasoning=detail,
            recommended_card_index=pick.best_index, source="offline-rules",
        )
