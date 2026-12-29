"""Imaginarium Theater Macro Decision Engine (v0.5.0).

Provides lightweight local guardrails & offline fallback alongside the real-time
DeepSeek analyst (`deepseek_analyst.py`):
- Hard vigor-first redline when `total_vigor < needed_vigor` and companion choices exist.
- Anti-overkill carry & borrowed friend-support conservation.
- Produces `short_verdict` (1 concise line for collapsed V2 pill) + `detailed_reasoning`
  (tucked behind `▸`/`▾`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

BOSS_ACTS = (3, 6, 8, 10)


@dataclass
class RosterCharacter:
    key: str  # GOOD key or Chinese/English name
    level: int = 90
    constellation: int = 0
    vigor: int = 2
    is_carry: bool = False
    power_score: float = 0.0
    element: str = ""
    tags: tuple[str, ...] = ()
    is_friend_support: bool = False


@dataclass
class TheaterRunState:
    current_act: int = 6
    max_act: int = 10
    fantasia_flowers: int = 180
    roster: list[RosterCharacter] = field(default_factory=list)
    active_blessings: list[str] = field(default_factory=list)
    investment_tier: str = "low"  # "low" | "mid" | "high"

    @classmethod
    def from_good_json(
        cls,
        good_path: str | Path,
        current_act: int = 6,
        max_act: int = 10,
        fantasia_flowers: int = 180,
    ) -> "TheaterRunState":
        """Load character build strength from a standard GOOD v2/v3 JSON file."""
        def _safe_int(val: object, default: int = 0) -> int:
            if isinstance(val, bool):
                return default
            try:
                return int(val)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return default

        raw = json.loads(Path(good_path).read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raw = {}
        chars_raw = raw.get("characters", [])
        weapons_raw = raw.get("weapons", [])
        artifacts_raw = raw.get("artifacts", [])
        if not isinstance(chars_raw, list):
            chars_raw = []
        if not isinstance(weapons_raw, list):
            weapons_raw = []
        if not isinstance(artifacts_raw, list):
            artifacts_raw = []

        weapon_lv: dict[str, int] = {}
        for w in weapons_raw:
            if not isinstance(w, dict):
                continue
            loc = str(w.get("location", "")).strip()
            if loc:
                weapon_lv[loc] = max(weapon_lv.get(loc, 0), _safe_int(w.get("level", 1), 1))

        art_20_count: dict[str, int] = {}
        for a in artifacts_raw:
            if not isinstance(a, dict):
                continue
            loc = str(a.get("location", "")).strip()
            if loc and _safe_int(a.get("level", 0), 0) >= 16:
                art_20_count[loc] = art_20_count.get(loc, 0) + 1

        roster: list[RosterCharacter] = []
        for c in chars_raw:
            if not isinstance(c, dict):
                continue
            key = str(c.get("key", "")).strip()
            if not key:
                continue
            lv = _safe_int(c.get("level", 1), 1)
            if not (1 <= lv <= 100) or lv < 70:
                continue
            cons = _safe_int(c.get("constellation", 0), 0)
            if not (0 <= cons <= 6):
                continue
            talents = c.get("talent", {})
            if not isinstance(talents, dict):
                talents = {}
            talent_sum = (
                _safe_int(talents.get("auto", 1), 1)
                + _safe_int(talents.get("skill", 1), 1)
                + _safe_int(talents.get("burst", 1), 1)
            )
            w_lv = weapon_lv.get(key, 0)
            a_cnt = art_20_count.get(key, 0)
            score = lv * 0.6 + talent_sum * 2.0 + w_lv * 0.3 + a_cnt * 6.0 + cons * 4.0
            roster.append(
                RosterCharacter(
                    key=key,
                    level=lv,
                    constellation=cons,
                    vigor=2,
                    power_score=round(score, 1),
                )
            )

        roster.sort(key=lambda r: r.power_score, reverse=True)
        top8 = [r.power_score for r in roster[:8]]
        avg_top = (sum(top8) / len(top8)) if top8 else 0.0
        tier = "low" if avg_top < 118.0 else ("mid" if avg_top < 138.0 else "high")
        return cls(
            current_act=current_act,
            max_act=max_act,
            fantasia_flowers=fantasia_flowers,
            roster=roster,
            investment_tier=tier,
        )


@dataclass
class MacroDecision:
    short_verdict: str
    detailed_reasoning: str
    reserved_carries: list[str] = field(default_factory=list)
    recommended_action: str = ""
    recommended_squad: list[str] = field(default_factory=list)


def advise_theater_choice(
    state: TheaterRunState,
    available_choices: Iterable[str] = (),
) -> MacroDecision:
    """Compute concise 1-line verdict + expandable detailed reasoning for V2 overlay."""
    remaining_bosses = [act for act in BOSS_ACTS if act >= state.current_act and act <= state.max_act]
    upcoming_bosses_after_now = [act for act in remaining_bosses if act > state.current_act]
    is_boss_now = state.current_act in BOSS_ACTS

    available_carries = [c for c in state.roster if (c.is_carry or c.is_friend_support) and c.vigor > 0]
    available_carries.sort(key=lambda c: (1 if c.is_friend_support else 0, c.power_score), reverse=True)
    reserve_count = min(len(available_carries), len(upcoming_bosses_after_now))
    reserved = [c.key for c in available_carries[:reserve_count]]

    choices = [c.strip() for c in available_choices if c.strip()]
    blessing_opts = [c for c in choices if ("祝福" in c or "Blessing" in c)]
    companion_opts = [c for c in choices if ("伙伴" in c or "角色" in c or "Companion" in c)]

    avail_units = [c for c in state.roster if c.vigor > 0]
    total_vigor = sum(max(0, c.vigor) for c in avail_units)
    needed_vigor = max(0, (state.max_act - state.current_act + 1) * 4)
    vigor_deficit = (total_vigor < needed_vigor) or (len(avail_units) < 4)

    if vigor_deficit and companion_opts:
        rec = f"耐力红线 · 优先选「{companion_opts[0]}」补人"
        reason_shop = (
            f"当前可用人数 {len(avail_units)}、总耐力 {total_vigor} < 后续所需 {needed_vigor}，必须优先补人防断档。"
        )
    elif blessing_opts and state.fantasia_flowers >= 60:
        rec = f"优先买「{blessing_opts[0]}」"
        reason_shop = f"当前幻剧之花 {state.fantasia_flowers} 充足，优先叠辉彩祝福提升全队下限。"
    elif is_boss_now:
        rec = f"第{state.current_act}幕 BOSS · 上对策位+主力"
        reason_shop = "当前为关键 Boss 幕，先满足破盾/群奶等机制，再派主力稳过。"
    else:
        rec = f"第{state.current_act}幕常规关 · 省主力用副C"
        reason_shop = "非 Boss 幕尽量消耗中低练/副 C 耐力，避免提前透支核心主 C 与好友助演。"

    reserve_tag = f" · 留{'/'.join(reserved[:2])}" if reserved else ""
    short_verdict = f"{rec}{reserve_tag}"

    detail_lines = [
        f"• 进度与档位：第 {state.current_act}/{state.max_act} 幕（档位：{state.investment_tier}，后续 Boss 幕：{upcoming_bosses_after_now or '无'}）",
        f"• 经济与耐力：幻剧之花 {state.fantasia_flowers}，可用人数 {len(avail_units)}，总耐力 {total_vigor} / 估算需 {needed_vigor}",
        f"• 策略依据：{reason_shop}",
    ]
    if reserved:
        detail_lines.append(f"• 建议保留核心：{', '.join(reserved)}（留给后续高压 Boss / 圣牌挑战）")

    return MacroDecision(
        short_verdict=short_verdict,
        detailed_reasoning="\n".join(detail_lines),
        reserved_carries=reserved,
        recommended_action=rec,
    )


def advise_with_stage_lookup(
    state: TheaterRunState,
    *,
    ocr_text: str = "",
    card_texts: list[str] | None = None,
    available_elements: Iterable[str] = (),
    db: "SeasonDatabase | None" = None,
) -> MacroDecision:
    """Combine local guardrails with Nightreign-style finite-pool stage lookup."""
    from .season_db import SeasonDatabase

    season_db = db or SeasonDatabase()
    base = advise_theater_choice(state)
    reserve_tag = f" · 留{'/'.join(base.reserved_carries[:2])}" if base.reserved_carries else ""

    if card_texts and len(card_texts) >= 2:
        pick = season_db.rank_event_cards(
            card_texts,
            act=state.current_act,
            available_elements=available_elements,
        )
        short = f"{pick.short_verdict}{reserve_tag}"
        detail = f"{pick.detailed_reasoning}\n{base.detailed_reasoning}"
        return MacroDecision(
            short_verdict=short,
            detailed_reasoning=detail,
            reserved_carries=base.reserved_carries,
            recommended_action=pick.short_verdict,
        )

    match = season_db.match_stage(ocr_text, act=state.current_act)
    if match is None:
        return base

    st = match.stage
    tip = f" · {st.quick_tip}" if st.quick_tip else ""
    short = f"{st.title_zh}{tip}{reserve_tag}"
    waves = " → ".join("+".join(w) for w in st.waves) if st.waves else "见静态表"
    counter_str = "/".join(st.counter_elements) if st.counter_elements else "泛用"
    danger_str = " / ".join(st.danger_tags) if st.danger_tags else "无特殊机制"
    stage_detail = (
        f"• 关卡查表命中：{st.title_zh}（置信度 {match.confidence:.0%}，方式：{match.matched_by}）\n"
        f"• 波次构成：{waves}\n"
        f"• 机制预警：{danger_str} | 推荐对策：{counter_str}\n"
        f"{base.detailed_reasoning}"
    )
    return MacroDecision(
        short_verdict=short,
        detailed_reasoning=stage_detail,
        reserved_carries=base.reserved_carries,
        recommended_action=st.title_zh,
    )
