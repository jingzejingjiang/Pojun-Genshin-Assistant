"""Cross-game plugin interfaces and canonical 1080p/720p geometry helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


CANONICAL_WIDTH = 1920
CANONICAL_HEIGHT = 1080
FALLBACK_MIN_HEIGHT = 720


@dataclass(frozen=True)
class RelativeRect:
    """Resolution-independent rectangle normalized against 1920x1080."""

    x: float
    y: float
    w: float
    h: float

    @classmethod
    def from_1080p(cls, x: int, y: int, w: int, h: int) -> "RelativeRect":
        return cls(
            x=x / CANONICAL_WIDTH,
            y=y / CANONICAL_HEIGHT,
            w=w / CANONICAL_WIDTH,
            h=h / CANONICAL_HEIGHT,
        )

    def to_pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        left = max(0, min(width - 1, int(round(self.x * width))))
        top = max(0, min(height - 1, int(round(self.y * height))))
        right = max(left + 1, min(width, int(round((self.x + self.w) * width))))
        bottom = max(top + 1, min(height, int(round((self.y + self.h) * height))))
        return (left, top, right, bottom)


@dataclass
class FrameQuality:
    width: int
    height: int
    tier: str  # "1080p_primary", "720p_fallback", "below_min"
    is_16_9: bool

    @classmethod
    def evaluate(cls, width: int, height: int) -> "FrameQuality":
        aspect = (width / height) if height > 0 else 0.0
        is_16_9 = abs(aspect - (16.0 / 9.0)) <= 0.04
        if height >= CANONICAL_HEIGHT:
            tier = "1080p_primary"
        elif height >= FALLBACK_MIN_HEIGHT:
            tier = "720p_fallback"
        else:
            tier = "below_min"
        return cls(width=width, height=height, tier=tier, is_16_9=is_16_9)


@dataclass
class HudSnapshot:
    game_id: str
    scene: str
    active_slot: int | None = None
    burst_ready_slots: list[int] = field(default_factory=list)
    skill_ready: bool | None = None
    burst_ready: bool | None = None
    boss_hp_ratio: float | None = None
    frame_tier: str = "1080p_primary"
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ActionCommand:
    kind: str  # "hint", "switch_slot", "cast_skill", "cast_burst", "dodge", "wait"
    target: str = ""
    reason: str = ""
    priority: int = 0


@runtime_checkable
class GameAdapter(Protocol):
    game_id: str
    window_titles: tuple[str, ...]

    def analyze_hud(self, rgb_image: Any) -> HudSnapshot: ...

    def recommend(self, snapshot: HudSnapshot) -> list[ActionCommand]: ...


@runtime_checkable
class ExecutionBackend(Protocol):
    def dispatch(self, commands: list[ActionCommand]) -> None: ...


class OverlayOnlyBackend:
    def __init__(self) -> None:
        self.last_commands: list[ActionCommand] = []

    def dispatch(self, commands: list[ActionCommand]) -> None:
        self.last_commands = list(commands)
