"""Genshin Impact Imaginarium Theater adapter plugin (1080p primary, 720p fallback)."""

from .adapter import GenshinTheaterAdapter
from .avatar_catalog import AvatarCatalog, CombatAvatarSpec
from .hud_geometry import (
    GENSHIN_1080P_HUD,
    GenshinHudGeometry,
    count_white_components,
    detect_active_slot,
    detect_offfield_burst_slots,
    detect_skill_ready_cc,
    detect_verdant_dew_shift_px,
    scan_boss_hp_ratio,
)
from .hud_theme import (
    GENSHIN_GOLD_THEME,
    GENSHIN_GOLD_THEME_ID,
    build_genshin_hud_view_model,
    load_genshin_icon_map,
    resolve_theater_ribbon_title,
    split_theater_slots,
)
from .season_db import (
    BlessingCardEntry,
    CardPickRecommendation,
    SeasonData,
    SeasonDatabase,
    StageEntry,
    StageMatch,
)

__all__ = [
    "GenshinTheaterAdapter",
    "AvatarCatalog",
    "CombatAvatarSpec",
    "GENSHIN_1080P_HUD",
    "GenshinHudGeometry",
    "count_white_components",
    "detect_active_slot",
    "detect_offfield_burst_slots",
    "detect_skill_ready_cc",
    "detect_verdant_dew_shift_px",
    "scan_boss_hp_ratio",
    "GENSHIN_GOLD_THEME",
    "GENSHIN_GOLD_THEME_ID",
    "build_genshin_hud_view_model",
    "load_genshin_icon_map",
    "resolve_theater_ribbon_title",
    "split_theater_slots",
    "BlessingCardEntry",
    "CardPickRecommendation",
    "SeasonData",
    "SeasonDatabase",
    "StageEntry",
    "StageMatch",
]
