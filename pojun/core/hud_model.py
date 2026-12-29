"""Game-agnostic HUD view model and theme profile contracts.

Defines pure data structures injected into the layered overlay renderer by a
game plugin or configuration file. Must never reference any specific game name,
character, icon naming convention, or activity-specific wording.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Tuple

RGBA = Tuple[int, int, int, int]
BadgeStyle = Tuple[RGBA, RGBA]  # (fill_rgba, text_rgba)

DEFAULT_NEUTRAL_THEME_ID = "neutral_dark"


@dataclass(frozen=True)
class ThemeProfile:
    """Visual styling tokens for the layered anti-aliased HUD renderer."""

    theme_id: str
    bg: RGBA
    bg_inner: RGBA
    accent: RGBA
    accent_dim: RGBA
    accent_bright: RGBA
    accent_glow: RGBA
    btn_top: RGBA
    btn_bot: RGBA
    btn_text: RGBA
    btn_outline: RGBA
    secondary: RGBA
    secondary_bg: RGBA
    text: RGBA
    text_muted: RGBA
    info_dot: RGBA
    ok_dot: RGBA
    ribbon_bg: RGBA
    pill_bg: RGBA
    pill_border: RGBA
    pill_text: RGBA
    header_divider: RGBA
    group_divider: RGBA
    badge_border_default: RGBA
    default_badge_style: BadgeStyle
    badge_colors: dict[str, BadgeStyle] = field(default_factory=dict)
    corner_radius: int = 16
    padding: int = 10
    button_radius: int = 8
    show_corner_ornaments: bool = True
    double_border: bool = True
    font_scale: float = 1.0
    action_button_labels: dict[str, str] = field(default_factory=dict)

    def badge_style(self, tag: str) -> BadgeStyle:
        """Look up (fill_rgba, text_rgba) for a generic step tag."""
        if not tag:
            return self.default_badge_style
        return self.badge_colors.get(tag.strip().lower(), self.default_badge_style)


def default_neutral_theme() -> ThemeProfile:
    """Return a clean, game-agnostic dark neutral theme profile."""
    return ThemeProfile(
        theme_id=DEFAULT_NEUTRAL_THEME_ID,
        bg=(18, 22, 30, 232),
        bg_inner=(28, 34, 46, 210),
        accent=(140, 180, 220, 240),
        accent_dim=(140, 180, 220, 120),
        accent_bright=(188, 218, 248, 255),
        accent_glow=(120, 192, 255, 175),
        btn_top=(148, 188, 228, 255),
        btn_bot=(112, 152, 196, 255),
        btn_text=(16, 20, 28, 255),
        btn_outline=(210, 230, 250, 210),
        secondary=(144, 154, 172, 170),
        secondary_bg=(32, 38, 50, 215),
        text=(238, 242, 248, 255),
        text_muted=(168, 178, 194, 240),
        info_dot=(96, 205, 255, 255),
        ok_dot=(98, 214, 152, 255),
        ribbon_bg=(30, 38, 52, 235),
        pill_bg=(30, 36, 48, 240),
        pill_border=(140, 180, 220, 220),
        pill_text=(220, 234, 248, 255),
        header_divider=(140, 180, 220, 75),
        group_divider=(140, 180, 220, 60),
        badge_border_default=(140, 180, 220, 170),
        default_badge_style=((40, 48, 62, 245), (226, 236, 248, 255)),
        badge_colors={},
        corner_radius=16,
        padding=10,
        button_radius=8,
        show_corner_ornaments=False,
        double_border=False,
        font_scale=1.0,
    )


@dataclass(frozen=True)
class HudSlotItem:
    """Single slot entry inside a HudSlotGroup."""

    label: str = ""
    icon_key: str = ""
    placeholder: str = ""
    disabled: bool = False
    highlight: bool = False


@dataclass(frozen=True)
class HudSlotGroup:
    """Labeled horizontal group of circular slots (e.g. active / reserve)."""

    label: str
    capacity: int = 0
    ring_style: str = "accent"  # "accent" | "muted"
    items: tuple[HudSlotItem, ...] = ()
    empty_prefix: str = ""


@dataclass(frozen=True)
class HudStepItem:
    """Single step in a compact action badge flow strip."""

    name: str
    action: str
    tag: str = ""
    glow: bool = False


@dataclass(frozen=True)
class HudViewModel:
    """Game-agnostic view model consumed by the layered HUD renderer."""

    ribbon_title: str = ""
    status_text: str = ""
    status_tone: str = "idle"  # "idle" | "ok" | "busy" | "warn"
    pill_tip: str = ""
    groups: tuple[HudSlotGroup, ...] = ()
    summary_line: str = ""
    steps: tuple[HudStepItem, ...] = ()
    active_step_idx: int = -1
    action_button_label: str = ""
    empty_summary_text: str = ""
    inferring: bool = False
    theme_id: str = DEFAULT_NEUTRAL_THEME_ID

    detail_lines: tuple[str, ...] = ()
    headline: str = ""
    action_mode: bool = False
    portraits: tuple[HudSlotItem, ...] = ()
    opponent: str = ""
    manual_guide: tuple[str, ...] = ()
    simulation_detail: str = ""

    def is_empty(self) -> bool:
        return not (
            self.ribbon_title
            or self.summary_line
            or self.pill_tip
            or self.steps
            or any(g.items for g in self.groups)
        )
