"""MaaFramework-inspired declarative pipeline validator and runner for ``Pojun-Genshin-Assistant``.

Design guarantees:
- Pure declarative JSON topology (``theater_pipeline_v2.json``): zero hardcoded personal characters.
- Validates every node, recognizer list, timeout, debounce, transition target, and ``llm_gate``.
- Strictly blocks invalid node jumps and enforces ``requires_boss_or_arcana`` before entering ``boss_act``.
- Strictly strips ``global_route`` / ``boss_hint`` fields from foreground payloads whenever the
  current node disallows them (non-Boss acts never leak global route planning).
- Enforces slow-layer DeepSeek ``llm_gate`` throttling (enabled flag, stability frames,
  ``min_interval_s``, and ``max_calls_per_act``).
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

# Forbidden keys that would indicate hardcoded user roster leakage inside a pipeline JSON
FORBIDDEN_PIPELINE_KEYS: FrozenSet[str] = frozenset(
    {
        "opening_cast_names",
        "user_roster",
        "locked_uid",
        "supporting_cast_picks",
        "local_fallback",
    }
)


class PipelineValidationError(ValueError):
    """Raised when a declarative pipeline JSON fails schema or safety validation."""


@dataclass(frozen=True)
class DisplayScope:
    mode: str
    max_lines: int
    allow_global_route: bool
    allow_boss_hint: bool


@dataclass(frozen=True)
class LLMGateConfig:
    enabled: bool
    min_interval_s: float
    max_calls_per_act: int
    require_stable_frames: int
    prompt_layer: str
    on_error: str


@dataclass(frozen=True)
class PipelineNode:
    node_id: str
    title: str
    description: str
    allowed_non_combat_scene: str
    recognizers: Tuple[str, ...]
    timeout_s: float
    debounce_frames: int
    debounce_s: float
    next_nodes: Tuple[str, ...]
    display_scope: DisplayScope
    requires_boss_or_arcana: bool
    llm_gate: LLMGateConfig


@dataclass(frozen=True)
class PipelineSpec:
    schema_version: str
    pipeline_name: str
    entry_node: str
    nodes: Dict[str, PipelineNode]


@dataclass(frozen=True)
class TransitionResult:
    ok: bool
    status: str  # "TRANSITIONED" | "STAYED" | "DEBOUNCING" | "BLOCKED_INVALID_NODE" | "BLOCKED_INVALID_JUMP" | "BLOCKED_NOT_BOSS_OR_ARCANA" | "TIMED_OUT"
    current_node: str
    reason: str


@dataclass(frozen=True)
class LLMGateDecision:
    allowed: bool
    reason: str
    node_id: str
    prompt_layer: str
    cooldown_remaining_s: float = 0.0
    calls_used_in_act: int = 0


# ---------------------------------------------------------------------------
# Loading & Validation
# ---------------------------------------------------------------------------

def _scan_forbidden_keys(obj: Any, path: str = "$") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in FORBIDDEN_PIPELINE_KEYS:
                raise PipelineValidationError(
                    f"Pipeline contains forbidden hardcoded key '{k}' at {path}"
                )
            _scan_forbidden_keys(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _scan_forbidden_keys(item, f"{path}[{idx}]")


def parse_pipeline(data: Dict[str, Any]) -> PipelineSpec:
    """Validate raw pipeline dictionary and return an immutable ``PipelineSpec``."""
    if not isinstance(data, dict):
        raise PipelineValidationError("Pipeline root must be a JSON object")
    _scan_forbidden_keys(data)

    for req in ("schema_version", "pipeline_name", "entry_node", "nodes"):
        if req not in data:
            raise PipelineValidationError(f"Missing required root field: {req}")

    raw_nodes = data["nodes"]
    if not isinstance(raw_nodes, dict) or not raw_nodes:
        raise PipelineValidationError("'nodes' must be a non-empty object")

    parsed_nodes: Dict[str, PipelineNode] = {}
    for node_id, cfg in raw_nodes.items():
        if not isinstance(cfg, dict):
            raise PipelineValidationError(f"Node '{node_id}' must be an object")

        recognizers = cfg.get("recognizers")
        if not isinstance(recognizers, list) or not recognizers:
            raise PipelineValidationError(f"Node '{node_id}' must declare non-empty 'recognizers'")

        timeout_s = float(cfg.get("timeout_s", 0.0))
        if timeout_s <= 0:
            raise PipelineValidationError(f"Node '{node_id}' timeout_s must be > 0")

        debounce_frames = int(cfg.get("debounce_frames", 1))
        debounce_s = float(cfg.get("debounce_s", 0.0))
        if debounce_frames < 1 or debounce_s < 0:
            raise PipelineValidationError(f"Node '{node_id}' has invalid debounce settings")

        next_list = cfg.get("next")
        if not isinstance(next_list, list):
            raise PipelineValidationError(f"Node '{node_id}' must declare 'next' as a list")

        ds_raw = cfg.get("display_scope")
        if not isinstance(ds_raw, dict):
            raise PipelineValidationError(f"Node '{node_id}' missing 'display_scope' object")
        display_scope = DisplayScope(
            mode=str(ds_raw.get("mode", "current_screen_only")),
            max_lines=max(1, int(ds_raw.get("max_lines", 5))),
            allow_global_route=bool(ds_raw.get("allow_global_route", False)),
            allow_boss_hint=bool(ds_raw.get("allow_boss_hint", False)),
        )

        lg_raw = cfg.get("llm_gate")
        if not isinstance(lg_raw, dict):
            raise PipelineValidationError(f"Node '{node_id}' missing 'llm_gate' object")
        llm_gate = LLMGateConfig(
            enabled=bool(lg_raw.get("enabled", False)),
            min_interval_s=max(0.0, float(lg_raw.get("min_interval_s", 0.0))),
            max_calls_per_act=max(0, int(lg_raw.get("max_calls_per_act", 0))),
            require_stable_frames=max(1, int(lg_raw.get("require_stable_frames", 1))),
            prompt_layer=str(lg_raw.get("prompt_layer", "none")),
            on_error=str(lg_raw.get("on_error", "surface_real_error")),
        )

        requires_boss = bool(cfg.get("requires_boss_or_arcana", False))
        # Safety invariant: non-boss/non-arcana nodes must NEVER enable boss_hint or global_route
        if not requires_boss and display_scope.allow_boss_hint:
            raise PipelineValidationError(
                f"Node '{node_id}' sets allow_boss_hint=true without requires_boss_or_arcana=true"
            )
        if display_scope.allow_global_route:
            raise PipelineValidationError(
                f"Node '{node_id}' sets allow_global_route=true; foreground must never leak global route"
            )

        parsed_nodes[node_id] = PipelineNode(
            node_id=node_id,
            title=str(cfg.get("title", node_id)),
            description=str(cfg.get("description", "")),
            allowed_non_combat_scene=str(cfg.get("allowed_non_combat_scene", "")),
            recognizers=tuple(str(r) for r in recognizers),
            timeout_s=timeout_s,
            debounce_frames=debounce_frames,
            debounce_s=debounce_s,
            next_nodes=tuple(str(n) for n in next_list),
            display_scope=display_scope,
            requires_boss_or_arcana=requires_boss,
            llm_gate=llm_gate,
        )

    entry_node = str(data["entry_node"])
    if entry_node not in parsed_nodes:
        raise PipelineValidationError(f"entry_node '{entry_node}' not found in nodes")

    # Verify all transition targets exist
    for node_id, node in parsed_nodes.items():
        for nxt in node.next_nodes:
            if nxt not in parsed_nodes:
                raise PipelineValidationError(
                    f"Node '{node_id}' declares unknown next node '{nxt}'"
                )

    return PipelineSpec(
        schema_version=str(data["schema_version"]),
        pipeline_name=str(data["pipeline_name"]),
        entry_node=entry_node,
        nodes=parsed_nodes,
    )


def load_pipeline(path: Path | str) -> PipelineSpec:
    p = Path(path)
    raw = json.loads(p.read_text(encoding="utf-8"))
    return parse_pipeline(raw)


# ---------------------------------------------------------------------------
# Deterministic Runner
# ---------------------------------------------------------------------------

class PipelineRunner:
    """Executes declarative theater UI transitions with debounce, boss guard, and LLM gate."""

    def __init__(
        self,
        spec: PipelineSpec,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.spec = spec
        self._clock = clock
        self._lock = threading.RLock()

        now = self._clock()
        self._current_node_id: str = spec.entry_node
        self._entered_at: float = now
        self._current_act_index: int = 0

        # Debounce tracking for candidate transitions
        self._pending_target: Optional[str] = None
        self._pending_count: int = 0
        self._pending_first_ts: Optional[float] = None

        # Current-node stability tracking for llm_gate
        self._stable_frames_on_node: int = 0

        # LLM gate throttling state
        self._last_llm_call_ts: Optional[float] = None
        self._llm_calls_per_act: Dict[int, int] = {}

    @staticmethod
    def _validate_act_index(act_index: int) -> int:
        if isinstance(act_index, bool) or not isinstance(act_index, int) or act_index < 0:
            raise ValueError(f"act_index must be a non-negative integer, got {act_index!r}")
        return act_index

    @property
    def current_node(self) -> PipelineNode:
        with self._lock:
            return self.spec.nodes[self._current_node_id]

    @property
    def current_act_index(self) -> int:
        with self._lock:
            return self._current_act_index

    def set_act_index(self, act_index: int) -> None:
        """Advance/update current act index (scopes ``max_calls_per_act`` counter)."""
        validated = self._validate_act_index(act_index)
        with self._lock:
            self._current_act_index = validated

    def reset(self, *, act_index: Optional[int] = None) -> None:
        """Safely recover to ``entry_node`` (e.g. after ``TIMED_OUT``).

        Preserves LLM rate-limit counters (``_last_llm_call_ts`` / ``_llm_calls_per_act``)
        so recovery cannot bypass per-act call throttling.
        """
        validated_act = self._validate_act_index(act_index) if act_index is not None else None
        with self._lock:
            if validated_act is not None:
                self._current_act_index = validated_act
            self._current_node_id = self.spec.entry_node
            self._entered_at = self._clock()
            self._stable_frames_on_node = 0
            self._clear_pending()

    def _clear_pending(self) -> None:
        self._pending_target = None
        self._pending_count = 0
        self._pending_first_ts = None

    def observe(
        self,
        target_node_id: str,
        *,
        is_boss_or_arcana: bool = False,
        act_index: Optional[int] = None,
    ) -> TransitionResult:
        """Feed one recognized node observation into the state machine."""
        validated_act = self._validate_act_index(act_index) if act_index is not None else None
        with self._lock:
            now = self._clock()
            if validated_act is not None:
                self._current_act_index = validated_act

            cur = self.spec.nodes[self._current_node_id]

            # 1. Timeout check on current node
            if (now - self._entered_at) > cur.timeout_s:
                self._clear_pending()
                return TransitionResult(
                    ok=False,
                    status="TIMED_OUT",
                    current_node=cur.node_id,
                    reason=f"节点 '{cur.node_id}' 已超时 ({now - self._entered_at:.1f}s > {cur.timeout_s:.1f}s)",
                )

            # 2. Invalid node name
            if target_node_id not in self.spec.nodes:
                self._clear_pending()
                return TransitionResult(
                    ok=False,
                    status="BLOCKED_INVALID_NODE",
                    current_node=cur.node_id,
                    reason=f"未知节点 '{target_node_id}'，已拦截",
                )

            # 3. Staying on the same node increments stability counter (resets pending jump)
            if target_node_id == cur.node_id:
                self._clear_pending()
                self._stable_frames_on_node += 1
                return TransitionResult(
                    ok=True,
                    status="STAYED",
                    current_node=cur.node_id,
                    reason="stay",
                )

            # 4. Enforce declarative transition graph
            if target_node_id not in cur.next_nodes:
                self._clear_pending()
                return TransitionResult(
                    ok=False,
                    status="BLOCKED_INVALID_JUMP",
                    current_node=cur.node_id,
                    reason=f"非法跳转：'{cur.node_id}' 不允许直接跳转至 '{target_node_id}'",
                )

            # 5. Enforce Boss / Arcana guard
            target = self.spec.nodes[target_node_id]
            if target.requires_boss_or_arcana and not is_boss_or_arcana:
                self._clear_pending()
                return TransitionResult(
                    ok=False,
                    status="BLOCKED_NOT_BOSS_OR_ARCANA",
                    current_node=cur.node_id,
                    reason=f"非 Boss/圣牌幕禁止进入 '{target_node_id}'（严格隔离全局与 Boss 提示）",
                )

            # 6. Debounce stabilization before committing transition
            if self._pending_target != target_node_id:
                self._pending_target = target_node_id
                self._pending_count = 1
                self._pending_first_ts = now
            else:
                self._pending_count += 1

            elapsed_debounce = now - (self._pending_first_ts or now)
            if (
                self._pending_count < target.debounce_frames
                or elapsed_debounce < target.debounce_s
            ):
                return TransitionResult(
                    ok=True,
                    status="DEBOUNCING",
                    current_node=cur.node_id,
                    reason=(
                        f"去抖中 {target_node_id}: frames={self._pending_count}/{target.debounce_frames}, "
                        f"elapsed={elapsed_debounce:.2f}s/{target.debounce_s:.2f}s"
                    ),
                )

            # Commit transition
            self._current_node_id = target_node_id
            self._entered_at = now
            self._stable_frames_on_node = 1
            self._clear_pending()
            return TransitionResult(
                ok=True,
                status="TRANSITIONED",
                current_node=target_node_id,
                reason=f"已切换至 '{target_node_id}'",
            )

    def can_call_llm(self) -> LLMGateDecision:
        """Check whether the current node allows triggering slow-layer DeepSeek."""
        with self._lock:
            node = self.spec.nodes[self._current_node_id]
            gate = node.llm_gate
            used = self._llm_calls_per_act.get(self._current_act_index, 0)

            if not gate.enabled:
                return LLMGateDecision(
                    allowed=False,
                    reason=f"节点 '{node.node_id}' 的 llm_gate 已禁用",
                    node_id=node.node_id,
                    prompt_layer=gate.prompt_layer,
                    calls_used_in_act=used,
                )

            if self._stable_frames_on_node < gate.require_stable_frames:
                return LLMGateDecision(
                    allowed=False,
                    reason=(
                        f"节点 '{node.node_id}' 尚未稳定 "
                        f"({self._stable_frames_on_node}/{gate.require_stable_frames} 帧)"
                    ),
                    node_id=node.node_id,
                    prompt_layer=gate.prompt_layer,
                    calls_used_in_act=used,
                )

            if used >= gate.max_calls_per_act:
                return LLMGateDecision(
                    allowed=False,
                    reason=f"当前幕 ({self._current_act_index}) DeepSeek 调用已达上限 ({used}/{gate.max_calls_per_act})",
                    node_id=node.node_id,
                    prompt_layer=gate.prompt_layer,
                    calls_used_in_act=used,
                )

            if self._last_llm_call_ts is not None:
                elapsed = self._clock() - self._last_llm_call_ts
                if elapsed < gate.min_interval_s:
                    remaining = round(gate.min_interval_s - elapsed, 3)
                    return LLMGateDecision(
                        allowed=False,
                        reason=f"llm_gate 节流冷却中，剩余 {remaining:.1f}s",
                        node_id=node.node_id,
                        prompt_layer=gate.prompt_layer,
                        cooldown_remaining_s=remaining,
                        calls_used_in_act=used,
                    )

            return LLMGateDecision(
                allowed=True,
                reason="OK",
                node_id=node.node_id,
                prompt_layer=gate.prompt_layer,
                calls_used_in_act=used,
            )

    def record_llm_call(self) -> None:
        """Record that a slow-layer DeepSeek call was dispatched on the current act."""
        with self._lock:
            self._last_llm_call_ts = self._clock()
            self._llm_calls_per_act[self._current_act_index] = (
                self._llm_calls_per_act.get(self._current_act_index, 0) + 1
            )

    def filter_foreground_payload(self, raw_payload: Dict[str, Any]) -> Dict[str, Any]:
        """Strip disallowed global-route / boss-hint fields for the active node.

        Guarantees non-Boss acts NEVER leak global route planning into foreground UI.
        """
        with self._lock:
            scope = self.spec.nodes[self._current_node_id].display_scope
        out: Dict[str, Any] = {}
        for k, v in raw_payload.items():
            if k in ("global_route", "global_plan") and not scope.allow_global_route:
                continue
            if k in ("boss_hint", "arcana_hint") and not scope.allow_boss_hint:
                continue
            out[k] = v

        # Enforce max_lines on foreground lines if present
        if "lines" in out and isinstance(out["lines"], (list, tuple)):
            out["lines"] = list(out["lines"])[: scope.max_lines]
        return out
