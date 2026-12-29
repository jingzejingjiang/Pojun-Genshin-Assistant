"""Anti-drift combat rotation tracker & share-code codec for Genshin Impact.

Architecture inspired by Sudongzai (EndAxisTimeline / EndAxisCombatPolicy) and
OneDragon (state-condition gating):
- Compact JSON + base64url(gzip(json)) share codes for community team rotations.
- External pause propagation: freezes step elapsed timer on cutscene/menu/non-combat.
- Condition-aware commit-on-completion: waits for HUD confirmation or step duration.
- Stall-timeout deadlock recovery so a missed cue never permanently locks the HUD.
"""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, field
import gzip
import json
from typing import Any

from .fast_vision import FastFrameObservation


@dataclass(frozen=True)
class RotationStep:
    slot: int  # 1..4
    character: str
    action: str  # "E", "Q", "A", "CA", "SW", "EQ", "HOLD_E"
    duration_s: float
    note: str = ""
    require_burst: bool = False
    stall_timeout_s: float = 3.5


@dataclass(frozen=True)
class RotationPlan:
    plan_id: str
    name: str
    team: tuple[str, ...]
    steps: tuple[RotationStep, ...]
    loop: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "name": self.name,
            "team": list(self.team),
            "loop": self.loop,
            "steps": [asdict(s) for s in self.steps],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RotationPlan":
        steps = tuple(
            RotationStep(
                slot=int(s["slot"]),
                character=str(s["character"]),
                action=str(s["action"]),
                duration_s=float(s["duration_s"]),
                note=str(s.get("note", "")),
                require_burst=bool(s.get("require_burst", False)),
                stall_timeout_s=float(s.get("stall_timeout_s", 3.5)),
            )
            for s in data["steps"]
        )
        return cls(
            plan_id=str(data["plan_id"]),
            name=str(data["name"]),
            team=tuple(str(c) for c in data["team"]),
            steps=steps,
            loop=bool(data.get("loop", True)),
        )


@dataclass
class RotationHudSnapshot:
    plan_name: str
    paused: bool
    pause_reason: str
    cycle_count: int
    step_index: int
    total_steps: int
    current_step: RotationStep | None
    upcoming_steps: list[RotationStep] = field(default_factory=list)
    step_elapsed_s: float = 0.0
    step_remaining_s: float = 0.0
    status_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_name": self.plan_name,
            "paused": self.paused,
            "pause_reason": self.pause_reason,
            "cycle_count": self.cycle_count,
            "step_index": self.step_index,
            "total_steps": self.total_steps,
            "current_step": asdict(self.current_step) if self.current_step else None,
            "upcoming_steps": [asdict(s) for s in self.upcoming_steps],
            "step_elapsed_s": round(self.step_elapsed_s, 2),
            "step_remaining_s": round(self.step_remaining_s, 2),
            "status_note": self.status_note,
        }


def encode_share_code(plan: RotationPlan) -> str:
    raw = json.dumps(plan.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=6)
    return "GTV1:" + base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")


def decode_share_code(code: str) -> RotationPlan:
    text = code.strip()
    if text.startswith("GTV1:"):
        text = text[5:]
    pad = "=" * ((4 - len(text) % 4) % 4)
    raw = gzip.decompress(base64.urlsafe_b64decode(text + pad))
    data = json.loads(raw.decode("utf-8"))
    return RotationPlan.from_dict(data)


BUILTIN_ROTATIONS: dict[str, RotationPlan] = {
    "theater_general_4p": RotationPlan(
        plan_id="theater_general_4p",
        name="剧诗通用 4 人循环（辅助先手→副C→主C爆发）",
        team=("1号主C", "2号副C", "3号增伤/聚怪", "4号生存/挂元素"),
        steps=(
            RotationStep(4, "4号位", "EQ", 2.0, "开盾/挂底元素"),
            RotationStep(2, "2号位", "E", 1.2, "脱手技能启动"),
            RotationStep(3, "3号位", "EQ", 2.2, "减抗/增伤/聚怪", require_burst=False),
            RotationStep(2, "2号位", "Q", 1.8, "补副C大招"),
            RotationStep(1, "1号主C", "EQ", 2.0, "主C开大爆发"),
            RotationStep(1, "1号主C", "A/CA", 6.5, "站场输出窗口"),
        ),
    ),
    "neuvillette_furina": RotationPlan(
        plan_id="neuvillette_furina",
        name="龙芙万白标准轴",
        team=("那维莱特", "芙宁娜", "枫原万叶", "白术"),
        steps=(
            RotationStep(1, "那维莱特", "E", 1.2, "产源水之滴挂水"),
            RotationStep(2, "芙宁娜", "EQ", 2.4, "沙龙成员 + 气氛值"),
            RotationStep(3, "枫原万叶", "E", 1.6, "扩散水减抗增伤"),
            RotationStep(4, "白术", "EQ", 2.0, "全队抬血叠气氛"),
            RotationStep(1, "那维莱特", "CA", 3.5, "首轮重击喷水"),
            RotationStep(1, "那维莱特", "Q", 1.8, "补源水之滴"),
            RotationStep(3, "枫原万叶", "E", 1.5, "补风套减抗"),
            RotationStep(1, "那维莱特", "CA", 6.0, "双轮重击收尾"),
        ),
    ),
}


class RotationTracker:
    """Stateful, pause-aware rotation teleprompter."""

    def __init__(self, plan: RotationPlan) -> None:
        self.plan = plan
        self.step_index = 0
        self.cycle_count = 1
        self._step_elapsed_s = 0.0
        self._last_tick_ms: int | None = None
        self._manual_paused = False
        self._external_paused = False
        self._pause_reason = ""
        self._status_note = "就绪"

    def set_manual_paused(self, paused: bool) -> None:
        self._manual_paused = paused
        if paused:
            self._pause_reason = "手动暂停"

    def toggle_manual_pause(self) -> bool:
        self.set_manual_paused(not self._manual_paused)
        return self._manual_paused

    def reset(self) -> None:
        self.step_index = 0
        self.cycle_count = 1
        self._step_elapsed_s = 0.0
        self._last_tick_ms = None
        self._status_note = "已重置轴表"

    def advance_manual(self) -> None:
        self._advance("手动跳步")

    def _advance(self, reason: str) -> None:
        if not self.plan.steps:
            return
        self._step_elapsed_s = 0.0
        if self.step_index + 1 < len(self.plan.steps):
            self.step_index += 1
        elif self.plan.loop:
            self.step_index = 0
            self.cycle_count += 1
        self._status_note = reason

    def update(self, obs: FastFrameObservation) -> RotationHudSnapshot:
        now_ms = obs.timestamp_ms
        if self._last_tick_ms is None:
            self._last_tick_ms = now_ms
        dt_s = max(0.0, min(1.0, (now_ms - self._last_tick_ms) / 1000.0))
        self._last_tick_ms = now_ms

        self._external_paused = obs.should_pause_rotation
        paused = self._manual_paused or self._external_paused
        if self._manual_paused:
            self._pause_reason = "手动暂停"
        elif self._external_paused:
            self._pause_reason = f"非战斗界面({obs.stable_scene})自动冻轴"
        else:
            self._pause_reason = ""

        current = self.plan.steps[self.step_index] if self.plan.steps else None
        if current is not None and not paused:
            self._step_elapsed_s += dt_s
            # If step requires burst and HUD says that slot doesn't have burst ready,
            # hold briefly until stall_timeout_s so we don't drift ahead silently.
            burst_blocked = (
                current.require_burst
                and obs.burst_ready_slots
                and (current.slot not in obs.burst_ready_slots)
            )
            if self._step_elapsed_s >= current.duration_s and not burst_blocked:
                self._advance("定时推进")
                current = self.plan.steps[self.step_index]
            elif self._step_elapsed_s >= (current.duration_s + current.stall_timeout_s):
                self._advance("防卡死超时恢复")
                current = self.plan.steps[self.step_index]

        upcoming: list[RotationStep] = []
        if self.plan.steps:
            n = len(self.plan.steps)
            for offset in (1, 2):
                idx = self.step_index + offset
                if idx < n:
                    upcoming.append(self.plan.steps[idx])
                elif self.plan.loop:
                    upcoming.append(self.plan.steps[idx % n])

        remaining = max(0.0, (current.duration_s - self._step_elapsed_s)) if current else 0.0
        return RotationHudSnapshot(
            plan_name=self.plan.name,
            paused=paused,
            pause_reason=self._pause_reason,
            cycle_count=self.cycle_count,
            step_index=self.step_index,
            total_steps=len(self.plan.steps),
            current_step=current,
            upcoming_steps=upcoming,
            step_elapsed_s=self._step_elapsed_s,
            step_remaining_s=remaining,
            status_note=self._status_note,
        )
