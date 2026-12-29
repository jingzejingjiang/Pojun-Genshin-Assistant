"""Nightreign-Style Imaginarium Theater Season & Stage Fingerprint Database (v0.3.0).

Core insight:
- Imaginarium Theater is NOT arbitrary random generation.
- Every monthly season has:
  1. 100% fixed Boss acts (Acts 3, 6, 8, 10 + Arcana/Tarot challenge).
  2. A small finite pool of preset Combat Event cards for normal acts.
  3. A finite pool of Brilliant Blessing / Mystery Cache cards.
- Therefore, instead of running heavy combat CV to identify monsters mid-fight,
  we do a 10ms fingerprint lookup on the card-selection screen against a static
  monthly JSON table (auto-defaulting to the latest season, with manual update
  and manual season override supported).
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable


DEFAULT_SEASONS_DIR = Path(__file__).resolve().parents[3] / "assets" / "seasons"
SELECTION_STATE_FILENAME = "_selection.json"


def _normalize_text(text: str) -> str:
    return re.sub(r"[\s·•:：\-—_()（）\[\]【】,，.。!！?？/]+", "", (text or "").lower())


def _bigrams(text: str) -> set[str]:
    norm = _normalize_text(text)
    if len(norm) < 2:
        return {norm} if norm else set()
    return {norm[i : i + 2] for i in range(len(norm) - 1)}


def _dice_similarity(a: str, b: str) -> float:
    na, nb = _normalize_text(a), _normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return min(len(na), len(nb)) / max(len(na), len(nb)) * 0.95 + 0.05
    ba, bb = _bigrams(na), _bigrams(nb)
    if not ba or not bb:
        return 0.0
    return (2.0 * len(ba & bb)) / (len(ba) + len(bb))


@dataclass
class StageEntry:
    stage_id: str
    title_zh: str
    title_en: str = ""
    aliases: list[str] = field(default_factory=list)
    act_range: list[int] = field(default_factory=lambda: [1, 2, 4, 5, 7, 9])
    is_boss: bool = False
    is_monolith: bool = False
    waves: list[list[str]] = field(default_factory=list)
    shield_elements: list[str] = field(default_factory=list)
    immune_elements: list[str] = field(default_factory=list)
    counter_elements: list[str] = field(default_factory=list)
    danger_tags: list[str] = field(default_factory=list)
    difficulty_tier: int = 2  # 1 (easy) .. 5 (very hard)
    quick_tip: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> "StageEntry":
        return cls(
            stage_id=str(data.get("stage_id", "")),
            title_zh=str(data.get("title_zh", "")),
            title_en=str(data.get("title_en", "")),
            aliases=[str(x) for x in data.get("aliases", [])],
            act_range=[int(x) for x in data.get("act_range", [1, 2, 4, 5, 7, 9])],
            is_boss=bool(data.get("is_boss", False)),
            is_monolith=bool(data.get("is_monolith", False)),
            waves=[[str(m) for m in w] for w in data.get("waves", [])],
            shield_elements=[str(x) for x in data.get("shield_elements", [])],
            immune_elements=[str(x) for x in data.get("immune_elements", [])],
            counter_elements=[str(x) for x in data.get("counter_elements", [])],
            danger_tags=[str(x) for x in data.get("danger_tags", [])],
            difficulty_tier=int(data.get("difficulty_tier", 2)),
            quick_tip=str(data.get("quick_tip", "")),
        )

    def flat_monsters(self) -> list[str]:
        out: list[str] = []
        for wave in self.waves:
            out.extend(wave)
        return out


@dataclass
class BlessingCardEntry:
    card_id: str
    title_zh: str
    title_en: str = ""
    aliases: list[str] = field(default_factory=list)
    reaction_group: str = ""
    tier: str = "A"  # S / A / B / C
    quick_tip: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> "BlessingCardEntry":
        return cls(
            card_id=str(data.get("card_id", "")),
            title_zh=str(data.get("title_zh", "")),
            title_en=str(data.get("title_en", "")),
            aliases=[str(x) for x in data.get("aliases", [])],
            reaction_group=str(data.get("reaction_group", "")),
            tier=str(data.get("tier", "A")).upper(),
            quick_tip=str(data.get("quick_tip", "")),
        )


@dataclass
class SeasonData:
    season_id: str  # e.g. "2026-12"
    season_number: int  # e.g. 30
    version: str = "7.2"
    display_name: str = ""
    elements: list[str] = field(default_factory=list)
    updated_at: str = ""
    source: str = "builtin"
    opening_characters: list[str] = field(default_factory=list)
    special_guests: list[str] = field(default_factory=list)
    mode_rules: dict[str, Any] = field(default_factory=dict)
    roster_rules: dict[str, Any] = field(default_factory=dict)
    boss_schedule: list[dict[str, Any]] = field(default_factory=list)
    arcana_challenges: list[dict[str, Any]] = field(default_factory=list)
    economy_rules: dict[str, Any] = field(default_factory=dict)
    stages: list[StageEntry] = field(default_factory=list)
    blessings: list[BlessingCardEntry] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> "SeasonData":
        return cls(
            season_id=str(data.get("season_id", "")),
            season_number=int(data.get("season_number", 0)),
            version=str(data.get("version", "")),
            display_name=str(data.get("display_name", "")),
            elements=[str(x) for x in data.get("elements", [])],
            updated_at=str(data.get("updated_at", "")),
            source=str(data.get("source", "local")),
            opening_characters=[str(x) for x in data.get("opening_characters", [])],
            special_guests=[str(x) for x in data.get("special_guests", [])],
            mode_rules=copy.deepcopy(data["mode_rules"]) if isinstance(data.get("mode_rules"), dict) else {},
            roster_rules=copy.deepcopy(data["roster_rules"]) if isinstance(data.get("roster_rules"), dict) else {},
            boss_schedule=copy.deepcopy(data["boss_schedule"]) if isinstance(data.get("boss_schedule"), list) else [],
            arcana_challenges=(
                copy.deepcopy(data["arcana_challenges"])
                if isinstance(data.get("arcana_challenges"), list)
                else []
            ),
            economy_rules=copy.deepcopy(data["economy_rules"]) if isinstance(data.get("economy_rules"), dict) else {},
            stages=[StageEntry.from_dict(s) for s in data.get("stages", [])],
            blessings=[BlessingCardEntry.from_dict(b) for b in data.get("blessings", [])],
        )

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class StageMatch:
    stage: StageEntry
    confidence: float
    matched_by: str  # "boss_act_fixed" | "title_exact" | "title_fuzzy" | "monster_fingerprint"


@dataclass
class RankedCardOption:
    index: int
    raw_text: str
    match: StageMatch | None
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass
class CardPickRecommendation:
    best_index: int
    ranked: list[RankedCardOption]
    short_verdict: str
    detailed_reasoning: str


def _builtin_default_seasons() -> list[SeasonData]:
    """Built-in offline fallback seasons (verified Dec 2026 v7.2 / S32 Pyro/Hydro/Geo)."""
    s32 = SeasonData(
        season_id="2026-12",
        season_number=32,
        version="7.2",
        display_name="第32期 · 2026年12月 (v7.2 火/水/岩)",
        elements=["Pyro", "Hydro", "Geo"],
        updated_at="2026-12-21T00:00:00Z",
        source="builtin-verified-2026-12",
        stages=[
            StageEntry(
                stage_id="s32_act3_boss",
                title_zh="第3幕 首领 · 实验性场力发生装置",
                title_en="Act 3 Boss: Experimental Field Generator",
                aliases=[
                    "实验性场力发生装置",
                    "场力发生装置",
                    "重力发生装置",
                    "Experimental Field Generator",
                ],
                act_range=[3],
                is_boss=True,
                waves=[["实验性场力发生装置"]],
                counter_elements=["Pyro", "Hydro"],
                danger_tags=["低重力场", "芒性可破场", "前期省主力"],
                difficulty_tier=2,
                quick_tip="用中低练副C或下落攻击过，别交顶配主力",
            ),
            StageEntry(
                stage_id="s32_act6_boss",
                title_zh="第6幕 首领 · 历经百战的自律超级算力型场力发生装置",
                title_en="Act 6 Boss: Veteran Arithmetic Enhancer Mek",
                aliases=[
                    "历经百战的自律超级算力型场力发生装置",
                    "历经百战的机关·算力增幅器",
                    "自律超级算力型场力发生装置",
                    "算力增幅机关",
                    "Veteran Arithmetic Enhancer Mek",
                    "Arithmetic Enhancer Mek",
                ],
                act_range=[6],
                is_boss=True,
                waves=[["历经百战的自律超级算力型场力发生装置"]],
                shield_elements=["Geo"],
                counter_elements=["Geo", "Claymore", "Plunge"],
                danger_tags=["开局强岩盾", "需岩系/大剑/下落破盾"],
                difficulty_tier=4,
                quick_tip="必带岩系/大剑/下落角色先破岩盾再爆发",
            ),
            StageEntry(
                stage_id="s32_act8_boss",
                title_zh="第8幕 首领 · 蕴光月守宫",
                title_en="Act 8 Boss: Radiant Moongecko",
                aliases=[
                    "蕴光月守宫",
                    "月守宫",
                    "Radiant Moongecko",
                    "Moongecko",
                ],
                act_range=[8],
                is_boss=True,
                waves=[["蕴光月守宫"]],
                counter_elements=["Geo", "Healer"],
                danger_tags=["蕴光茧-100%暴击", "需满血解Debuff", "弱岩/月结晶"],
                difficulty_tier=4,
                quick_tip="必带群奶抬满血量解除-100%暴击茧，配岩系/月结晶输出",
            ),
            StageEntry(
                stage_id="s32_act10_boss",
                title_zh="第10幕 终幕首领 · 贪食匿叶龙山王",
                title_en="Act 10 Boss: Gluttonous Yumkasaur Mountain King",
                aliases=[
                    "贪食匿叶龙山王",
                    "匿叶龙山王",
                    "山王",
                    "Gluttonous Yumkasaur Mountain King",
                    "Yumkasaur Mountain King",
                ],
                act_range=[10],
                is_boss=True,
                waves=[["贪食匿叶龙山王"]],
                counter_elements=["Pyro", "Hydro"],
                danger_tags=["火元素点燃火榴果", "高额草抗", "终幕压轴"],
                difficulty_tier=5,
                quick_tip="终幕全交顶配火水蒸发主力，用火点燃火榴果炸高伤",
            ),
            StageEntry(
                stage_id="s32_arcana_1",
                title_zh="圣牌挑战 I · 黯色空壳浪潮",
                title_en="Arcana Challenge I: Shadowy Husks",
                aliases=["黯色空壳", "圣牌挑战I", "Shadowy Husks"],
                act_range=[11],
                is_boss=True,
                waves=[["黯色空壳·旗令", "黯色空壳·破阵", "黯色空壳·近卫"]],
                counter_elements=["Pyro", "Hydro", "Healer"],
                danger_tags=["18只长波次", "命中护盾触发反制", "带奶少带盾"],
                difficulty_tier=4,
                quick_tip="持续群伤 + 奶妈收割，尽量避免用护盾吃攻击触发回血/加盾",
            ),
            StageEntry(
                stage_id="s32_arcana_2",
                title_zh="圣牌挑战 II · 圣骸兽连战",
                title_en="Arcana Challenge II: Consecrated Beasts",
                aliases=["圣骸兽", "圣牌挑战II", "圣骸毒蝎", "圣骸牙兽", "Consecrated Beasts"],
                act_range=[12],
                is_boss=True,
                waves=[["圣骸毒蝎", "圣骸牙兽"], ["圣骸角鳄", "圣骸赤鹫"]],
                counter_elements=["Pyro", "Hydro", "Geo"],
                danger_tags=["高频高伤多动", "高元素抗性", "需生存保障"],
                difficulty_tier=5,
                quick_tip="高压连战，带强生存/霸体 + 爆发队抓噬骸能量块瘫痪窗口",
            ),
            StageEntry(
                stage_id="s32_norm_ruin_guards",
                title_zh="战斗事件 · 遗迹重机集群",
                title_en="Combat: Ruin Graders",
                aliases=["遗迹重机", "遗迹守卫", "耕地机", "Ruin Grader"],
                act_range=[1, 2, 4, 5, 7, 9],
                waves=[["遗迹守卫", "遗迹守卫"], ["遗迹重机"]],
                counter_elements=["Pyro", "Hydro", "Geo"],
                danger_tags=["纯白板怪", "无免疫盾"],
                difficulty_tier=1,
                quick_tip="最稳白给关，优先选来省主力活力",
            ),
            StageEntry(
                stage_id="s32_norm_hilichurl_monolith",
                title_zh="战斗事件 · 守护地脉镇石（丘丘人浪潮）",
                title_en="Combat: Defend Ley Line Monolith",
                aliases=["守护地脉镇石", "地脉镇石", "镇石", "Monolith"],
                act_range=[1, 2, 4, 5, 7],
                is_monolith=True,
                waves=[["丘丘暴徒", "丘丘射手", "丘丘人"], ["丘丘王", "萨满"]],
                counter_elements=["Anemo", "Geo"],
                danger_tags=["镇石", "需要拉仇恨或控场"],
                difficulty_tier=2,
                quick_tip="拉怪远离镇石即可稳过，无控场时注意射手仇恨",
            ),
            StageEntry(
                stage_id="s32_norm_hydro_mimics",
                title_zh="战斗事件 · 浊水幻灵群落",
                title_en="Combat: Tainted Hydro Phantasms",
                aliases=["浊水幻灵", "水幻灵", "Hydro Phantasm"],
                act_range=[4, 5, 7, 9],
                waves=[["浊水粉碎幻灵", "浊水喷吐幻灵"], ["浊水粉碎幻灵"]],
                immune_elements=["Hydro"],
                counter_elements=["Pyro", "Geo"],
                danger_tags=["水免", "高压近战"],
                difficulty_tier=4,
                quick_tip="全水免疫！水C队绝对避开，火系蒸发白赚",
            ),
            StageEntry(
                stage_id="s32_norm_pyro_lectors",
                title_zh="战斗事件 · 渊火咏者双人组",
                title_en="Combat: Abyss Lector: Fathomless Flames",
                aliases=["深渊咏者·渊火", "渊火咏者", "火咏者", "Fathomless Flames"],
                act_range=[5, 7, 9],
                waves=[["深渊咏者·渊火", "深渊咏者·渊火"]],
                shield_elements=["Pyro"],
                immune_elements=["Pyro"],
                counter_elements=["Hydro"],
                danger_tags=["双强火盾", "极易超时"],
                difficulty_tier=5,
                quick_tip="没双水/高频挂水破盾千万别选，极易翻车",
            ),
        ],
        blessings=[
            BlessingCardEntry(
                card_id="s32_bless_vape_core",
                title_zh="辉彩祝福 · 蒸腾原辉",
                title_en="Brilliant Blessing: Vaporize Core",
                aliases=["蒸腾原辉", "蒸发祝福", "Vaporize"],
                reaction_group="Vaporize",
                tier="S",
                quick_tip="火水蒸发核心加成，优先级最高",
            ),
            BlessingCardEntry(
                card_id="s32_bless_hydro_crystal",
                title_zh="辉彩祝福 · 澄晶月华（水结晶/月结晶）",
                title_en="Brilliant Blessing: Hydro-Crystallize / Lunar-Crystallize",
                aliases=["水结晶", "月结晶", "澄晶月华", "Hydro-Crystallize", "Lunar-Crystallize"],
                reaction_group="Crystallize",
                tier="S",
                quick_tip="+70%水/岩伤与+75%月结晶伤，克制第6/8幕Boss",
            ),
            BlessingCardEntry(
                card_id="s32_bless_mystery_vigor",
                title_zh="奇妙助益 · 恢复角色耐力",
                title_en="Mystery Cache: Restore Vigor",
                aliases=["恢复耐力", "耐力恢复", "回复活力", "Restore Vigor"],
                reaction_group="Utility",
                tier="S",
                quick_tip="给主C续命打 8/10 幕 Boss，见必拿",
            ),
        ],
    )
    return [s32]


class SeasonDatabase:
    """Manages monthly Imaginarium Theater season tables with auto-latest + manual override."""

    def __init__(self, seasons_dir: str | Path | None = None) -> None:
        self.seasons_dir = Path(seasons_dir) if seasons_dir is not None else DEFAULT_SEASONS_DIR
        self._seasons: dict[str, SeasonData] = {}
        self._manual_season_id: str | None = None
        self.reload()

    def reload(self) -> int:
        """Reload all season JSON files from disk plus built-in fallback."""
        self._seasons.clear()
        for builtin in _builtin_default_seasons():
            self._seasons[builtin.season_id] = builtin

        if self.seasons_dir.exists():
            for path in sorted(self.seasons_dir.glob("*.json")):
                if path.name.startswith("_"):
                    continue
                try:
                    payload = json.loads(path.read_text(encoding="utf-8-sig"))
                    season = SeasonData.from_dict(payload)
                    if season.season_id:
                        self._seasons[season.season_id] = season
                except Exception:
                    continue

        self._load_selection_state()
        return len(self._seasons)

    def _selection_path(self) -> Path:
        return self.seasons_dir / SELECTION_STATE_FILENAME

    def _load_selection_state(self) -> None:
        sel_path = self._selection_path()
        if not sel_path.exists():
            self._manual_season_id = None
            return
        try:
            data = json.loads(sel_path.read_text(encoding="utf-8"))
            sid = data.get("selected_season_id")
            self._manual_season_id = str(sid) if sid else None
        except Exception:
            self._manual_season_id = None

    def _save_selection_state(self) -> None:
        self.seasons_dir.mkdir(parents=True, exist_ok=True)
        payload = {"selected_season_id": self._manual_season_id}
        target = self._selection_path()
        tmp = target.with_name(f".{target.name}.tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(target)

    def list_seasons(self) -> list[SeasonData]:
        """Return all available seasons sorted newest-first."""
        return sorted(
            self._seasons.values(),
            key=lambda s: (s.season_number, s.season_id),
            reverse=True,
        )

    def get_latest_season(self, *, as_of_ym: str | None = None) -> SeasonData:
        """Return the latest *started* season (preferring non-empty stages/blessings)."""
        from datetime import datetime, timezone

        seasons = self.list_seasons()
        if not seasons:
            raise RuntimeError("No Imaginarium Theater season data available")
        cutoff = as_of_ym or datetime.now(timezone.utc).strftime("%Y-%m")
        started = [s for s in seasons if len(s.season_id) >= 7 and s.season_id[:7] <= cutoff]
        if started:
            populated = [s for s in started if s.stages or s.blessings]
            return populated[0] if populated else started[0]
        populated_all = [s for s in seasons if s.stages or s.blessings]
        return populated_all[0] if populated_all else seasons[0]

    def get_active_season(self) -> SeasonData:
        """Default to latest season unless user manually selected another season."""
        if self._manual_season_id and self._manual_season_id in self._seasons:
            return self._seasons[self._manual_season_id]
        return self.get_latest_season()

    @property
    def is_auto_latest(self) -> bool:
        return self._manual_season_id is None

    def select_season(self, season_id: str | None) -> SeasonData:
        """Manually select a season_id, or pass None to restore auto-latest."""
        if season_id is None or season_id.strip().lower() in ("", "auto", "latest"):
            self._manual_season_id = None
            self._save_selection_state()
            return self.get_latest_season()
        if season_id not in self._seasons:
            raise KeyError(f"Unknown season_id: {season_id!r}. Available: {list(self._seasons)}")
        self._manual_season_id = season_id
        self._save_selection_state()
        return self._seasons[season_id]

    def save_season(self, season: SeasonData) -> Path:
        """Atomically persist a synced SeasonData JSON file and register it live."""
        self.seasons_dir.mkdir(parents=True, exist_ok=True)
        target = self.seasons_dir / f"{season.season_id}.json"
        tmp = self.seasons_dir / f".{season.season_id}.json.tmp"
        tmp.write_text(json.dumps(season.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(target)
        self._seasons[season.season_id] = season
        return target

    def match_stage(
        self,
        ocr_text: str = "",
        *,
        act: int | None = None,
        visible_monsters: Iterable[str] = (),
        season: SeasonData | None = None,
    ) -> StageMatch | None:
        """Nightreign-style deterministic lookup against the finite season stage pool."""
        sec = season or self.get_active_season()
        candidates = sec.stages

        if act is not None:
            boss_hits = [s for s in candidates if s.is_boss and act in s.act_range]
            if len(boss_hits) == 1 and not ocr_text.strip() and not list(visible_monsters):
                return StageMatch(stage=boss_hits[0], confidence=1.0, matched_by="boss_act_fixed")

        norm_query = _normalize_text(ocr_text)
        vis_list = [_normalize_text(m) for m in visible_monsters if _normalize_text(m)]

        best_stage: StageEntry | None = None
        best_score = 0.0
        best_reason = "title_fuzzy"

        for stage in candidates:
            if act is not None and stage.act_range and act not in stage.act_range:
                act_bonus = -0.15
            else:
                act_bonus = 0.05 if act is not None else 0.0

            names = [stage.title_zh, stage.title_en, *stage.aliases]
            title_score = 0.0
            reason = "title_fuzzy"
            has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in norm_query)
            query_valid = (len(norm_query) >= 2) if has_cjk else (len(norm_query) >= 4)
            if query_valid:
                for n in names:
                    nn = _normalize_text(n)
                    if not nn:
                        continue
                    if nn == norm_query:
                        s = 0.98
                        if s > title_score:
                            title_score = s
                            reason = "title_exact"
                    elif nn in norm_query or norm_query in nn:
                        coverage = min(len(norm_query), len(nn)) / max(len(norm_query), len(nn))
                        if coverage >= 0.35 or (has_cjk and min(len(norm_query), len(nn)) >= 3):
                            s = 0.55 + 0.40 * coverage
                            if s > title_score:
                                title_score = s
                                reason = "title_exact"
                    else:
                        s = _dice_similarity(norm_query, nn)
                        if s > title_score:
                            title_score = s
                            reason = "title_fuzzy"

            monster_score = 0.0
            if vis_list:
                stage_monsters = [_normalize_text(m) for m in stage.flat_monsters()]
                hits = sum(
                    1
                    for vm in vis_list
                    if len(vm) >= 2 and any(vm in sm or sm in vm for sm in stage_monsters)
                )
                monster_score = hits / len(vis_list)

            base_score = max(title_score, monster_score * 0.92)
            combined = (base_score + act_bonus) if base_score > 0 else 0.0
            if monster_score > title_score and monster_score > 0:
                reason = "monster_fingerprint"
            if combined > best_score:
                best_score = combined
                best_stage = stage
                best_reason = reason

        if best_stage is None or best_score < 0.52:
            if act is not None and not norm_query and not vis_list:
                boss_hits = [s for s in candidates if s.is_boss and act in s.act_range]
                if boss_hits:
                    return StageMatch(stage=boss_hits[0], confidence=0.95, matched_by="boss_act_fixed")
            return None

        return StageMatch(
            stage=best_stage,
            confidence=round(min(1.0, best_score), 3),
            matched_by=best_reason,
        )

    def rank_event_cards(
        self,
        card_texts: list[str],
        *,
        act: int,
        available_elements: Iterable[str] = (),
        season: SeasonData | None = None,
    ) -> CardPickRecommendation:
        """Rank 2-4 Combat Event cards on the card-selection screen for instant V2 HUD advice."""
        sec = season or self.get_active_season()
        avail = {e.strip().lower() for e in available_elements if e.strip()}
        ranked: list[RankedCardOption] = []

        for idx, text in enumerate(card_texts):
            match = self.match_stage(text, act=act, season=sec)
            if match is None:
                ranked.append(
                    RankedCardOption(
                        index=idx,
                        raw_text=text,
                        match=None,
                        score=40.0,
                        reasons=["未命中本季静态关卡表，按未知常规关保守评估"],
                    )
                )
                continue

            st = match.stage
            score = 100.0 - st.difficulty_tier * 12.0
            reasons: list[str] = []

            if avail and st.immune_elements:
                imm = {e.lower() for e in st.immune_elements}
                if avail <= imm:
                    score -= 60.0
                    reasons.append(f"极度危险：全队元素被免疫 ({'/'.join(st.immune_elements)})")
                elif avail & imm:
                    score -= 22.0
                    reasons.append(f"注意免疫元素: {'/'.join(st.immune_elements)}")

            if st.shield_elements:
                counters = {e.lower() for e in st.counter_elements}
                if avail and counters and (avail & counters):
                    score += 8.0
                    reasons.append(f"手牌具备破盾对策 ({'/'.join(st.counter_elements)})")
                elif avail:
                    score -= 35.0
                    reasons.append(f"缺少破盾对策，易超时 ({'/'.join(st.shield_elements)}盾)")

            if st.is_monolith:
                if "anemo" in avail:
                    score += 12.0
                    reasons.append("风系聚怪打镇石极稳")
                elif avail:
                    score -= 10.0
                    reasons.append("无风系聚怪，镇石存在掉血风险")

            if st.quick_tip:
                reasons.append(st.quick_tip)

            ranked.append(
                RankedCardOption(
                    index=idx,
                    raw_text=text,
                    match=match,
                    score=round(score, 1),
                    reasons=reasons,
                )
            )

        ranked.sort(key=lambda r: r.score, reverse=True)
        best = ranked[0] if ranked else RankedCardOption(0, "", None, 0.0, [])
        best_title = best.match.stage.title_zh if best.match else (best.raw_text or "第1张卡")
        short = f"第{act}幕选卡 · 优先[{best.index + 1}] {best_title}"
        detail_lines = [
            f"当前赛季: {sec.display_name or sec.season_id} ({'自动最新' if self.is_auto_latest else '手动锁定'})",
        ]
        for r in ranked:
            t = r.match.stage.title_zh if r.match else r.raw_text
            waves = (
                " → ".join("+".join(w) for w in r.match.stage.waves)
                if (r.match and r.match.stage.waves)
                else "未知波次"
            )
            detail_lines.append(
                f"卡[{r.index + 1}] {t} (评分 {r.score:.0f}) | 波次: {waves} | {'；'.join(r.reasons)}"
            )
        return CardPickRecommendation(
            best_index=best.index,
            ranked=ranked,
            short_verdict=short,
            detailed_reasoning="\n".join(detail_lines),
        )

    def rank_blessing_cards(
        self,
        card_texts: list[str],
        *,
        season: SeasonData | None = None,
    ) -> list[tuple[int, BlessingCardEntry | None, float]]:
        """Match & rank Brilliant Blessing / Mystery Cache cards."""
        sec = season or self.get_active_season()
        tier_bonus = {"S": 100.0, "A": 80.0, "B": 60.0, "C": 40.0}
        results: list[tuple[int, BlessingCardEntry | None, float]] = []
        for idx, text in enumerate(card_texts):
            norm_t = _normalize_text(text)
            has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in norm_t)
            if not ((len(norm_t) >= 2) if has_cjk else (len(norm_t) >= 4)):
                results.append((idx, None, 50.0))
                continue
            best_b: BlessingCardEntry | None = None
            best_sim = 0.0
            for b in sec.blessings:
                sim = max(_dice_similarity(norm_t, name) for name in [b.title_zh, b.title_en, *b.aliases] if name)
                if sim > best_sim:
                    best_sim = sim
                    best_b = b
            if best_b and best_sim >= 0.45:
                results.append((idx, best_b, tier_bonus.get(best_b.tier, 60.0) + best_sim * 10.0))
            else:
                results.append((idx, None, 50.0))
        results.sort(key=lambda x: x[2], reverse=True)
        return results
