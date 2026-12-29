#!/usr/bin/env python3
"""DeepSeek prompt optimizer, prefix-cache aligner, state-hash LRU/TTL cache,
single-flight deduplicator, and circuit breaker for Pojun-Genshin-Assistant.

Design rules:
1. Strict zero-hardcoding: never embed demo user characters or local-fallback plans.
   When DeepSeek fails or the circuit breaker is open, raise the real exception.
2. Two-layer output separation (foreground vs. background):
   - `display`     : ultra-short current-screen decision ONLY, scoped strictly by `scene_state`.
                     Never leak global 10-act / non-current Boss plans into `display`.
   - `global_plan` : background cache/log only (standby roles & support/boss continuity),
                     hidden from the overlay by default.
3. DeepSeek prefix-cache alignment (64-token disk KV units):
   Zone A (Stable Anchor)   : fixed system instructions + two-layer JSON schema
   Zone B (Semi-Stable Body): official season mechanics + allowed elements + bosses
   Zone C (Volatile Tail)   : live OCR state (scene_state, act, opening 1..6, standby, bans)
4. Hard post-validation:
   - Reject any character in `disabled_special_guests`
   - Reject fluff / `【数据缺口说明】` / markdown fences
   - Enforce `display` scoping rules per `scene_state`
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import json
import re
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Scene states, token budgets & forbidden markers
# ---------------------------------------------------------------------------

VALID_SCENE_STATES: Tuple[str, ...] = (
    "team_setup",
    "run_confirm_modal",
    "act_prep",
    "card_select",
)

TASK_MAX_TOKENS: Dict[str, int] = {
    "team_setup": 280,
    "run_confirm_modal": 260,
    "act_prep": 220,
    "card_select": 170,
}

BANNED_OUTPUT_MARKERS: Tuple[str, ...] = (
    "【数据缺口说明】",
    "数据缺口说明",
    "数据缺口",
    "local-fallback",
    "以下是分析",
    "希望这对你有帮助",
    "作为AI",
)

# Phrases that indicate global 10-act / multi-boss planning leaked into foreground `display`
LEAKED_GLOBAL_DISPLAY_PATTERNS: Tuple[str, ...] = (
    r"10\s*幕",
    r"十幕",
    r"第\s*(?:3|6|8|10)\s*幕",
    r"第[三六八十]幕",
    r"实验性场力发生装置",
    r"历经百战的算力增幅器",
    r"蕴光月守宫",
    r"贪食匿叶龙山王",
    r"圣牌挑战",
    r"全局规划",
)


# ---------------------------------------------------------------------------
# Stable Anchor (Zone A): zero dynamic variables -> maximizes DeepSeek KV hits
# ---------------------------------------------------------------------------

SYSTEM_PROMPT_SLIM = (
    "你是原神幻想真境剧诗战术规划器。"
    "严格只输出单个合法JSON对象，禁止Markdown、寒暄或【数据缺口说明】。"
    "输出必须分两层：display(仅前台浮窗极短展示，严禁堆砌全局10幕或非当前幕Boss规划)"
    "与global_plan(仅后台缓存，默认不展示)。"
    "按scene_state严格限定display："
    "team_setup/run_confirm_modal只给opening_deploy(4名)/opening_reserve(2名)与next_action(<=18字)；"
    "act_prep只给lineup(本幕4名)与tip(1句<=20字)；"
    "card_select只给card(首选卡名)与reason(1句<=18字)。"
    "硬约束："
    "1)开幕6人拆为deploy(4)+reserve(2)互不重复；"
    "2)严禁推荐disabled_special_guests中的角色；"
    "3)仅用输入角色或官方助演，禁占位符。"
    'JSON:{"display":{},"global_plan":{"standby_roles":[{"name":"","role":"主C|副C|奶盾|破盾|凑数"}],'
    '"support_boss":{"support":"","acts":[{"act":0,"key":"","note":""}]}}}'
)


def estimate_tokens(text: str) -> int:
    """Deterministic lightweight token estimator (CJK ~0.72 tok/char, ASCII ~0.28 tok/char)."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(round(cjk * 0.72 + other * 0.28)))


# ---------------------------------------------------------------------------
# Canonicalization & stable state signature
# ---------------------------------------------------------------------------

def _norm_str(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def resolve_scene_state(state: Dict[str, Any]) -> str:
    raw = _norm_str(state.get("scene_state") or state.get("task") or "team_setup")
    if raw == "card_pick":
        return "card_select"
    if raw in VALID_SCENE_STATES:
        return raw
    return "team_setup"


def canonicalize_state(state: Dict[str, Any]) -> Dict[str, Any]:
    """Produce a deterministic, cache-key-safe snapshot of live OCR run state.

    - opening_cast preserves exact slot order (1..6) as required by Theater rules.
    - standby_pool / disabled_special_guests / candidate_cards are sorted sets
      to avoid cache misses from OCR box jitter.
    """
    scene = resolve_scene_state(state)
    opening = [_norm_str(x) for x in state.get("opening_cast", []) if _norm_str(x)]
    standby = sorted({_norm_str(x) for x in state.get("standby_pool", []) if _norm_str(x)})
    disabled = sorted(
        {_norm_str(x) for x in state.get("disabled_special_guests", []) if _norm_str(x)}
    )
    used_stamina_raw = state.get("stamina", {})
    stamina = {
        _norm_str(k): int(v)
        for k, v in sorted(used_stamina_raw.items(), key=lambda kv: _norm_str(kv[0]))
        if _norm_str(k)
    }
    cards = sorted({_norm_str(x) for x in state.get("candidate_cards", []) if _norm_str(x)})
    boss_acts = sorted(
        int(a) for a in state.get("upcoming_boss_acts", []) if str(a).isdigit()
    )

    return {
        "season_id": _norm_str(state.get("season_id", "")),
        "scene_state": scene,
        "act": int(state.get("act", 1)),
        "opening_cast": opening,
        "standby_pool": standby,
        "disabled_special_guests": disabled,
        "stamina": stamina,
        "candidate_cards": cards,
        "upcoming_boss_acts": boss_acts,
        "support_picked": _norm_str(state.get("support_picked", "")),
    }


def compute_state_signature(state: Dict[str, Any]) -> str:
    """Return a 24-hex SHA-256 signature of the canonicalized run state."""
    canonical = canonicalize_state(state)
    payload = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


# ---------------------------------------------------------------------------
# Compact Season Block (Zone B) & Live Tail (Zone C)
# ---------------------------------------------------------------------------

def compact_season_context(season: Dict[str, Any]) -> str:
    """Serialize only publicly fixed season mechanics in minimal token form."""
    elements = "/".join(season.get("elements_zh") or season.get("elements") or [])
    guests = ",".join(
        g.get("name_zh") or g.get("name_en", "")
        for g in season.get("official_special_guests", [])
    )
    boss_lines = [
        f"A{b['act']}:{b['name_zh']}({'/'.join(b.get('counter_tags', []))})"
        for b in season.get("bosses", [])
    ]
    lunar = season.get("modes", {}).get("lunar", {})
    payload = {
        "s": season.get("season_id", ""),
        "el": elements,
        "sg": guests,
        "m": f"{lunar.get('regular_acts', 10)}+{lunar.get('arcana_challenges', 2)}",
        "boss": boss_lines,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def compact_state_tail(state: Dict[str, Any]) -> str:
    """Serialize volatile OCR state concisely (Zone C)."""
    c = canonicalize_state(state)
    tail: Dict[str, Any] = {
        "sc": c["scene_state"],
        "a": c["act"],
        "op": c["opening_cast"],
        "sb": c["standby_pool"],
    }
    if c["disabled_special_guests"]:
        tail["ban"] = c["disabled_special_guests"]
    if c["stamina"]:
        tail["st"] = c["stamina"]
    if c["candidate_cards"]:
        tail["cd"] = c["candidate_cards"]
    if c["upcoming_boss_acts"]:
        tail["ub"] = c["upcoming_boss_acts"]
    if c["support_picked"]:
        tail["sp"] = c["support_picked"]
    return json.dumps(tail, ensure_ascii=False, separators=(",", ":"))


def build_prompt_messages(
    season: Dict[str, Any],
    state: Dict[str, Any],
) -> List[Dict[str, str]]:
    """Build DeepSeek prefix-cache-friendly messages.

    Zone A (system) stays byte-identical across every call.
    Zone B (season prefix) stays byte-identical for the entire month.
    Zone C (live tail) changes only when canonical game state changes.
    """
    season_block = compact_season_context(season)
    state_block = compact_state_tail(state)
    return [
        {"role": "system", "content": SYSTEM_PROMPT_SLIM},
        {"role": "user", "content": f"S={season_block}\nU={state_block}"},
    ]


def build_deepseek_payload(
    season: Dict[str, Any],
    state: Dict[str, Any],
    model: str = "deepseek-chat",
    stream: bool = True,
    temperature: float = 0.0,
) -> Dict[str, Any]:
    """Build low-latency DeepSeek API request payload."""
    scene = resolve_scene_state(state)
    max_tokens = TASK_MAX_TOKENS.get(scene, 240)
    payload: Dict[str, Any] = {
        "model": model,
        "messages": build_prompt_messages(season, state),
        "temperature": temperature,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        "stream": stream,
    }
    if stream:
        payload["stream_options"] = {"include_usage": True}
    return payload


# ---------------------------------------------------------------------------
# Strict post-generation two-layer JSON validator
# ---------------------------------------------------------------------------

class DecisionValidationError(ValueError):
    """Raised when LLM output violates structural, ban, scoping, or zero-fluff rules."""


def _collect_strings(obj: Any) -> Iterable[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _collect_strings(v)
    elif isinstance(obj, list):
        for item in obj:
            yield from _collect_strings(item)


def validate_decision_payload(
    raw_text: str,
    state: Dict[str, Any],
) -> Dict[str, Any]:
    """Parse and strictly validate two-layer (`display` + `global_plan`) DeepSeek output."""
    if not raw_text or not raw_text.strip():
        raise DecisionValidationError("Empty DeepSeek response")

    for marker in BANNED_OUTPUT_MARKERS:
        if marker in raw_text:
            raise DecisionValidationError(f"Output contains banned marker: {marker}")

    stripped = raw_text.strip()
    if stripped.startswith("```"):
        raise DecisionValidationError("Markdown code fence forbidden in JSON-only mode")

    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise DecisionValidationError(f"Invalid JSON from DeepSeek: {exc}") from exc

    if not isinstance(data, dict):
        raise DecisionValidationError("Top-level JSON must be an object")

    display = data.get("display")
    global_plan = data.get("global_plan")
    if not isinstance(display, dict):
        raise DecisionValidationError("Missing required foreground 'display' object")
    if not isinstance(global_plan, dict):
        raise DecisionValidationError("Missing required background 'global_plan' object")

    # Enforce disabled_special_guests ban across BOTH display and global_plan
    disabled = {_norm_str(x) for x in state.get("disabled_special_guests", []) if _norm_str(x)}
    if disabled:
        for text in _collect_strings(data):
            for banned in disabled:
                if banned and banned in text:
                    raise DecisionValidationError(
                        f"Recommended disabled special guest: {banned}"
                    )

    scene = resolve_scene_state(state)
    act = int(state.get("act", 1))
    is_boss_or_arcana_act = act in set(state.get("upcoming_boss_acts", [3, 6, 8, 10])) or bool(
        state.get("is_arcana_act", False)
    )

    # Hard guard: forbid global 10-act / non-current Boss leakage in foreground `display`
    if scene in ("team_setup", "run_confirm_modal", "card_select") or (
        scene == "act_prep" and not is_boss_or_arcana_act
    ):
        display_blob = json.dumps(display, ensure_ascii=False)
        for pat in LEAKED_GLOBAL_DISPLAY_PATTERNS:
            if re.search(pat, display_blob):
                raise DecisionValidationError(
                    f"Global/Boss plan leaked into foreground display (matched {pat!r})"
                )

    # Scene-specific foreground `display` contract
    if scene in ("team_setup", "run_confirm_modal"):
        deploy = display.get("opening_deploy")
        reserve = display.get("opening_reserve")
        next_action = display.get("next_action")
        if not isinstance(deploy, list) or len(deploy) != 4:
            raise DecisionValidationError(
                f"{scene} display requires 'opening_deploy' with exactly 4 characters"
            )
        if not isinstance(reserve, list) or len(reserve) != 2:
            raise DecisionValidationError(
                f"{scene} display requires 'opening_reserve' with exactly 2 characters"
            )
        deploy_norm = [_norm_str(x) for x in deploy]
        reserve_norm = [_norm_str(x) for x in reserve]
        if len(set(deploy_norm)) != 4 or len(set(reserve_norm)) != 2:
            raise DecisionValidationError("Duplicate characters inside opening_deploy/reserve")
        if set(deploy_norm) & set(reserve_norm):
            raise DecisionValidationError("Character appears in both opening_deploy and reserve")

        opening = [_norm_str(x) for x in state.get("opening_cast", []) if _norm_str(x)]
        if len(opening) == 6 and set(deploy_norm + reserve_norm) != set(opening):
            raise DecisionValidationError(
                "opening_deploy+opening_reserve must exactly partition opening_cast(6)"
            )
        if not isinstance(next_action, str) or not next_action.strip():
            raise DecisionValidationError(f"{scene} display requires concise 'next_action' string")
        if "boss" in display or "support_boss" in display or "standby_roles" in display:
            raise DecisionValidationError(
                f"{scene} display must not include global boss/standby fields"
            )

    elif scene == "act_prep":
        lineup = display.get("lineup")
        tip = display.get("tip")
        if not isinstance(lineup, list) or len(lineup) != 4:
            raise DecisionValidationError("act_prep display requires 'lineup' with exactly 4 characters")
        if not isinstance(tip, str) or not tip.strip():
            raise DecisionValidationError("act_prep display requires 1-sentence 'tip'")
        if "opening_reserve" in display or "support_boss" in display:
            raise DecisionValidationError("act_prep display must stay scoped to current act")

    elif scene == "card_select":
        card = display.get("card")
        reason = display.get("reason")
        if not isinstance(card, str) or not card.strip():
            raise DecisionValidationError("card_select display requires 'card'")
        if not isinstance(reason, str) or not reason.strip():
            raise DecisionValidationError("card_select display requires concise 'reason'")
        if "lineup" in display or "opening_deploy" in display or "support_boss" in display:
            raise DecisionValidationError("card_select display must stay scoped to current card pick")

    # Background `global_plan` structural check
    if "standby_roles" not in global_plan or not isinstance(global_plan["standby_roles"], list):
        raise DecisionValidationError("global_plan requires 'standby_roles' list")
    if "support_boss" not in global_plan or not isinstance(global_plan["support_boss"], dict):
        raise DecisionValidationError("global_plan requires 'support_boss' object")

    return data


def format_overlay_display(validated_payload: Dict[str, Any]) -> Dict[str, Any]:
    """Return ONLY the foreground `display` payload for the overlay window."""
    return dict(validated_payload["display"])


# ---------------------------------------------------------------------------
# Thread-safe LRU + TTL Cache & Single-Flight Deduplicator
# ---------------------------------------------------------------------------

@dataclass
class CacheEntry:
    value: Any
    created_at: float
    expires_at: float


class DecisionLRUTTLCache:
    """Thread-safe LRU + TTL cache keyed by state signature."""

    def __init__(
        self,
        max_size: int = 128,
        ttl_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_size <= 0:
            raise ValueError("max_size must be positive")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self.max_size = max_size
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._store: OrderedDict[str, CacheEntry] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.evictions = 0
        self.expirations = 0

    def get(self, key: str) -> Optional[Any]:
        now = self._clock()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self.misses += 1
                return None
            if now >= entry.expires_at:
                del self._store[key]
                self.expirations += 1
                self.misses += 1
                return None
            self._store.move_to_end(key)
            self.hits += 1
            return entry.value

    def set(self, key: str, value: Any, ttl_seconds: Optional[float] = None) -> None:
        now = self._clock()
        ttl = self.ttl_seconds if ttl_seconds is None else ttl_seconds
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = CacheEntry(value=value, created_at=now, expires_at=now + ttl)
            while len(self._store) > self.max_size:
                self._store.popitem(last=False)
                self.evictions += 1

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            total = self.hits + self.misses
            return {
                "size": len(self._store),
                "hits": self.hits,
                "misses": self.misses,
                "evictions": self.evictions,
                "expirations": self.expirations,
                "hit_rate": (self.hits / total) if total else 0.0,
            }


# ---------------------------------------------------------------------------
# Circuit Breaker & Timeout/Backoff (NO fake local-fallback)
# ---------------------------------------------------------------------------

class CircuitOpenError(RuntimeError):
    """Raised when the circuit breaker is open to prevent cascading slow calls."""


@dataclass
class TimeoutBackoffConfig:
    single_call_timeout_sec: float = 2.0
    max_retries: int = 1
    base_backoff_sec: float = 0.25
    max_backoff_sec: float = 1.5

    def backoff_delay(self, attempt: int) -> float:
        return min(self.max_backoff_sec, self.base_backoff_sec * (2 ** attempt))


class CircuitBreaker:
    """Three-state circuit breaker (closed -> open -> half_open)."""

    def __init__(
        self,
        failure_threshold: int = 3,
        recovery_timeout_sec: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_timeout_sec = recovery_timeout_sec
        self._clock = clock
        self._lock = threading.Lock()
        self.state = "closed"
        self.failure_count = 0
        self.opened_at: Optional[float] = None

    def allow_request(self) -> bool:
        now = self._clock()
        with self._lock:
            if self.state == "closed":
                return True
            if self.state == "open":
                assert self.opened_at is not None
                if (now - self.opened_at) >= self.recovery_timeout_sec:
                    self.state = "half_open"
                    return True
                return False
            return True

    def record_success(self) -> None:
        with self._lock:
            self.state = "closed"
            self.failure_count = 0
            self.opened_at = None

    def record_failure(self) -> None:
        now = self._clock()
        with self._lock:
            self.failure_count += 1
            if self.state == "half_open" or self.failure_count >= self.failure_threshold:
                self.state = "open"
                self.opened_at = now


# ---------------------------------------------------------------------------
# High-level Orchestrator with single-flight dedup & TTFT tracking
# ---------------------------------------------------------------------------

@dataclass
class CallTelemetry:
    signature: str
    scene_state: str
    cache_hit: bool
    deduplicated: bool
    latency_ms: float
    ttft_ms: Optional[float] = None
    prompt_tokens_est: int = 0
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int = 0
    error: Optional[str] = None


class OptimizedDecisionClient:
    """Wraps any DeepSeek transport callable with caching, dedup, and circuit breaking.

    On real errors (network/timeout/schema), surfaces the exact error — never fabricates
    a fake local-fallback recommendation.
    """

    def __init__(
        self,
        cache: Optional[DecisionLRUTTLCache] = None,
        breaker: Optional[CircuitBreaker] = None,
        timeout_cfg: Optional[TimeoutBackoffConfig] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cache = cache or DecisionLRUTTLCache()
        self.breaker = breaker or CircuitBreaker()
        self.timeout_cfg = timeout_cfg or TimeoutBackoffConfig()
        self._sleep = sleep_fn
        self._inflight_lock = threading.Lock()
        self._inflight: Dict[str, threading.Event] = {}
        self._inflight_errors: Dict[str, Exception] = {}

    def decide(
        self,
        season: Dict[str, Any],
        state: Dict[str, Any],
        transport: Callable[[Dict[str, Any], float], Tuple[str, Dict[str, Any]]],
    ) -> Tuple[Dict[str, Any], CallTelemetry]:
        """Execute or reuse a validated two-layer decision call."""
        t0 = time.monotonic()
        scene = resolve_scene_state(state)
        sig = compute_state_signature(state)
        cached = self.cache.get(sig)
        if cached is not None:
            return cached, CallTelemetry(
                signature=sig,
                scene_state=scene,
                cache_hit=True,
                deduplicated=False,
                latency_ms=(time.monotonic() - t0) * 1000.0,
                ttft_ms=0.0,
            )

        is_leader = False
        with self._inflight_lock:
            event = self._inflight.get(sig)
            if event is None:
                event = threading.Event()
                self._inflight[sig] = event
                self._inflight_errors.pop(sig, None)
                is_leader = True

        if not is_leader:
            event.wait(timeout=self.timeout_cfg.single_call_timeout_sec * 2.0)
            cached = self.cache.get(sig)
            if cached is not None:
                return cached, CallTelemetry(
                    signature=sig,
                    scene_state=scene,
                    cache_hit=True,
                    deduplicated=True,
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                    ttft_ms=0.0,
                )
            with self._inflight_lock:
                err = self._inflight_errors.get(sig)
            if err is not None:
                raise err
            raise TimeoutError(f"In-flight decision wait timed out for signature={sig}")

        try:
            if not self.breaker.allow_request():
                raise CircuitOpenError(
                    "DeepSeek circuit breaker is OPEN; refusing call (no local fallback)"
                )

            payload = build_deepseek_payload(season, state)
            prompt_est = sum(estimate_tokens(m["content"]) for m in payload["messages"])

            last_exc: Optional[Exception] = None
            raw_text = ""
            meta: Dict[str, Any] = {}
            for attempt in range(self.timeout_cfg.max_retries + 1):
                try:
                    raw_text, meta = transport(payload, self.timeout_cfg.single_call_timeout_sec)
                    parsed = validate_decision_payload(raw_text, state)
                    self.breaker.record_success()
                    self.cache.set(sig, parsed)
                    return parsed, CallTelemetry(
                        signature=sig,
                        scene_state=scene,
                        cache_hit=False,
                        deduplicated=False,
                        latency_ms=(time.monotonic() - t0) * 1000.0,
                        ttft_ms=meta.get("ttft_ms"),
                        prompt_tokens_est=prompt_est,
                        prompt_cache_hit_tokens=int(meta.get("prompt_cache_hit_tokens", 0)),
                        prompt_cache_miss_tokens=int(meta.get("prompt_cache_miss_tokens", 0)),
                    )
                except Exception as exc:
                    last_exc = exc
                    if isinstance(exc, DecisionValidationError) or attempt >= self.timeout_cfg.max_retries:
                        break
                    self._sleep(self.timeout_cfg.backoff_delay(attempt))

            self.breaker.record_failure()
            assert last_exc is not None
            with self._inflight_lock:
                self._inflight_errors[sig] = last_exc
            raise last_exc
        finally:
            with self._inflight_lock:
                ev = self._inflight.pop(sig, None)
                if ev is not None:
                    ev.set()
