"""
good_importer.py — 零硬编码的 GOOD.json (v2 / v3) 解析、校验与 SQLite accounts.db 导入模块。

设计原则：
1. 零硬编码：不内置任何用户示例角色、配队、开幕名单或静态中文角色表；
   中英文角色/武器/圣遗物套装名映射全部通过外部 JSON 映射文件或字典注入（NameResolver），
   未命中映射时保留 GOOD 原始 key 并记录 warning，绝不伪造数据。
2. 协议兼容：支持 GOOD v2 与 v3（含 v3 新增的 unactivatedSubstats、initialValue、
   totalRolls、astralMark、elixirCrafted 及 2026 年开放的角色 100 级上限）。
3. 严格校验：拦截非法等级/命座/天赋/星级/圣遗物词条数值、主副词条冲突、
   未知槽位或非法 statKey，输出结构化 ValidationIssue 列表。
4. 纯离线、无网络、无注入：仅处理本地 JSON 文件或 dict，事务化写入 SQLite accounts.db。
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union


# ---------------------------------------------------------------------------
# GOOD 协议级枚举常量（属于格式规范，不含任何具体角色/用户数据）
# ---------------------------------------------------------------------------

SUPPORTED_GOOD_VERSIONS = {2, 3}

VALID_ARTIFACT_SLOTS = frozenset({"flower", "plume", "sands", "goblet", "circlet"})

VALID_STAT_KEYS = frozenset(
    {
        "hp",
        "hp_",
        "atk",
        "atk_",
        "def",
        "def_",
        "eleMas",
        "enerRech_",
        "heal_",
        "critRate_",
        "critDMG_",
        "physical_dmg_",
        "anemo_dmg_",
        "geo_dmg_",
        "electro_dmg_",
        "hydro_dmg_",
        "pyro_dmg_",
        "cryo_dmg_",
        "dendro_dmg_",
    }
)

# 圣遗物主词条合法范围（按槽位）
VALID_MAIN_STATS_BY_SLOT: Mapping[str, frozenset[str]] = {
    "flower": frozenset({"hp"}),
    "plume": frozenset({"atk"}),
    "sands": frozenset({"hp_", "atk_", "def_", "eleMas", "enerRech_"}),
    "goblet": frozenset(
        {
            "hp_",
            "atk_",
            "def_",
            "eleMas",
            "physical_dmg_",
            "anemo_dmg_",
            "geo_dmg_",
            "electro_dmg_",
            "hydro_dmg_",
            "pyro_dmg_",
            "cryo_dmg_",
            "dendro_dmg_",
        }
    ),
    "circlet": frozenset(
        {"hp_", "atk_", "def_", "eleMas", "critRate_", "critDMG_", "heal_"}
    ),
}

# 圣遗物副词条合法集合
VALID_SUBSTAT_KEYS = frozenset(
    {
        "hp",
        "hp_",
        "atk",
        "atk_",
        "def",
        "def_",
        "eleMas",
        "enerRech_",
        "critRate_",
        "critDMG_",
    }
)

# 圣遗物不同星级最大强化等级（协议上限）
MAX_ARTIFACT_LEVEL_BY_RARITY: Mapping[int, int] = {
    1: 4,
    2: 4,
    3: 12,
    4: 16,
    5: 20,
}

# 副词条数值物理合理上限（宽容校验，防止负值或数量级错误）
SUBSTAT_MAX_REASONABLE: Mapping[str, float] = {
    "hp": 2500.0,
    "hp_": 45.0,
    "atk": 200.0,
    "atk_": 45.0,
    "def": 250.0,
    "def_": 55.0,
    "eleMas": 200.0,
    "enerRech_": 50.0,
    "critRate_": 30.0,
    "critDMG_": 55.0,
}

# 词条中文标签（仅协议级属性名映射）
STAT_KEY_ZH: Mapping[str, str] = {
    "hp": "生命值",
    "hp_": "生命值%",
    "atk": "攻击力",
    "atk_": "攻击力%",
    "def": "防御力",
    "def_": "防御力%",
    "eleMas": "元素精通",
    "enerRech_": "元素充能%",
    "heal_": "治疗加成%",
    "critRate_": "暴击率%",
    "critDMG_": "暴击伤害%",
    "physical_dmg_": "物理伤害%",
    "anemo_dmg_": "风元素伤害%",
    "geo_dmg_": "岩元素伤害%",
    "electro_dmg_": "雷元素伤害%",
    "hydro_dmg_": "水元素伤害%",
    "pyro_dmg_": "火元素伤害%",
    "cryo_dmg_": "冰元素伤害%",
    "dendro_dmg_": "草元素伤害%",
}


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ValidationIssue:
    severity: str  # "error" | "warning"
    path: str
    message: str


@dataclass
class ParsedSubstat:
    key: str
    value: float
    initial_value: Optional[float] = None
    unactivated: bool = False


@dataclass
class ParsedArtifact:
    set_key: str
    set_name_zh: str
    set_name_en: str
    slot_key: str
    level: int
    rarity: int
    main_stat_key: str
    location_key: str
    location_name_zh: str
    lock: bool
    substats: List[ParsedSubstat] = field(default_factory=list)
    total_rolls: Optional[int] = None
    astral_mark: bool = False
    elixir_crafted: bool = False
    source_id: Optional[str] = None


@dataclass
class ParsedWeapon:
    key: str
    name_zh: str
    name_en: str
    level: int
    ascension: int
    refinement: int
    location_key: str
    location_name_zh: str
    lock: bool
    source_id: Optional[str] = None


@dataclass
class ParsedCharacter:
    key: str
    name_zh: str
    name_en: str
    level: int
    constellation: int
    ascension: int
    talent_auto: int
    talent_skill: int
    talent_burst: int
    element: Optional[str] = None


@dataclass
class GoodImportResult:
    good_version: int
    source: str
    characters: List[ParsedCharacter] = field(default_factory=list)
    weapons: List[ParsedWeapon] = field(default_factory=list)
    artifacts: List[ParsedArtifact] = field(default_factory=list)
    issues: List[ValidationIssue] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def error_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for i in self.issues if i.severity == "warning")

    @property
    def is_valid(self) -> bool:
        return self.error_count == 0


# ---------------------------------------------------------------------------
# 零硬编码外部映射器（NameResolver）
# ---------------------------------------------------------------------------


def _normalize_token(text: str) -> str:
    return re.sub(r"[\s_\-'’·:()（）]+", "", str(text or "")).lower()


def _pascal_to_words(key: str) -> str:
    if not key:
        return ""
    return re.sub(r"(?<!^)(?=[A-Z])", " ", key).strip()


class NameResolver:
    """
    通过外部注入的字典或 JSON 文件解析中英文角色/武器/圣遗物套装名。
    外部 JSON 建议结构：
    {
      "characters": { "<GoodKey>": { "zh": "中文名", "en": "English Name" }, ... },
      "weapons":    { "<GoodKey>": { "zh": "中文名", "en": "English Name" }, ... },
      "artifacts":  { "<GoodKey>": { "zh": "中文名", "en": "English Name" }, ... }
    }
    支持反向查表（输入中文名或英文名均可归一到 GOOD key）。
    """

    def __init__(
        self,
        characters: Optional[Mapping[str, Mapping[str, str]]] = None,
        weapons: Optional[Mapping[str, Mapping[str, str]]] = None,
        artifacts: Optional[Mapping[str, Mapping[str, str]]] = None,
    ) -> None:
        self._maps: Dict[str, Dict[str, Dict[str, str]]] = {
            "characters": {k: dict(v) for k, v in (characters or {}).items()},
            "weapons": {k: dict(v) for k, v in (weapons or {}).items()},
            "artifacts": {k: dict(v) for k, v in (artifacts or {}).items()},
        }
        self._reverse: Dict[str, Dict[str, str]] = {"characters": {}, "weapons": {}, "artifacts": {}}
        for domain, entries in self._maps.items():
            rev = self._reverse[domain]
            for good_key, names in entries.items():
                rev[_normalize_token(good_key)] = good_key
                if names.get("en"):
                    rev[_normalize_token(names["en"])] = good_key
                if names.get("zh"):
                    rev[_normalize_token(names["zh"])] = good_key

    @classmethod
    def from_json_file(cls, path: Union[str, Path]) -> "NameResolver":
        p = Path(path)
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError(f"Mapping file must be a JSON object: {p}")
        return cls(
            characters=raw.get("characters"),
            weapons=raw.get("weapons"),
            artifacts=raw.get("artifacts"),
        )

    @classmethod
    def empty(cls) -> "NameResolver":
        return cls()

    def resolve(self, domain: str, raw_key: str) -> Tuple[str, str, str, bool]:
        """返回 (canonical_key, name_zh, name_en, matched)。"""
        if not raw_key:
            return "", "", "", True
        rev = self._reverse.get(domain, {})
        entries = self._maps.get(domain, {})
        canonical = rev.get(_normalize_token(raw_key))
        if canonical and canonical in entries:
            item = entries[canonical]
            return (
                canonical,
                item.get("zh") or canonical,
                item.get("en") or _pascal_to_words(canonical),
                True,
            )
        # 未命中时保留原始 key，不臆造名称
        return raw_key, raw_key, _pascal_to_words(raw_key), False


# ---------------------------------------------------------------------------
# 核心解析与校验器
# ---------------------------------------------------------------------------


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _as_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        if not math.isfinite(val):
            return None
        return val
    return None


def _check_ascension_vs_level(
    level: int, ascension: int, path: str, issues: List[ValidationIssue]
) -> None:
    if not (0 <= ascension <= 6):
        issues.append(
            ValidationIssue("error", f"{path}.ascension", f"突破阶段超出合法范围 0..6: {ascension}")
        )
        return
    # 2026 年 Genshin 支持角色突破后最高 100 级（ascension=6 时 level 可达 100）
    min_level = {0: 1, 1: 20, 2: 40, 3: 50, 4: 60, 5: 70, 6: 80}[ascension]
    max_level = {0: 20, 1: 40, 2: 50, 3: 60, 4: 70, 5: 80, 6: 100}[ascension]
    if not (min_level <= level <= max_level):
        issues.append(
            ValidationIssue(
                "warning",
                f"{path}.level",
                f"等级 {level} 与突破阶段 {ascension} 不匹配（预期 {min_level}..{max_level}）",
            )
        )


def parse_good_payload(
    payload: Union[str, bytes, Path, Mapping[str, Any]],
    resolver: Optional[NameResolver] = None,
) -> GoodImportResult:
    """解析 GOOD.json (v2/v3)，返回包含角色、武器、圣遗物与校验问题的结构化结果。"""
    active_resolver = resolver or NameResolver.empty()
    issues: List[ValidationIssue] = []

    if isinstance(payload, (str, bytes, Path)):
        try:
            if isinstance(payload, Path):
                data = json.loads(payload.read_text(encoding="utf-8-sig"))
            else:
                text = payload.decode("utf-8-sig") if isinstance(payload, bytes) else payload
                data = json.loads(text)
        except Exception as exc:
            return GoodImportResult(
                good_version=0,
                source="",
                issues=[ValidationIssue("error", "$", f"JSON 解析失败: {exc}")],
            )
    elif isinstance(payload, Mapping):
        data = dict(payload)
    else:
        return GoodImportResult(
            good_version=0,
            source="",
            issues=[ValidationIssue("error", "$", f"不支持的输入类型: {type(payload).__name__}")],
        )

    if not isinstance(data, dict):
        return GoodImportResult(
            good_version=0,
            source="",
            issues=[ValidationIssue("error", "$", "GOOD 顶层结构必须为 JSON 对象")],
        )

    fmt = data.get("format")
    if fmt != "GOOD":
        issues.append(
            ValidationIssue("error", "$.format", f"无效的 format 字段: {fmt!r}（预期 'GOOD'）")
        )

    version = _as_int(data.get("version"))
    if version not in SUPPORTED_GOOD_VERSIONS:
        issues.append(
            ValidationIssue(
                "error",
                "$.version",
                f"不支持的 GOOD 版本: {data.get('version')!r}（仅支持 v2 / v3）",
            )
        )
        version = version or 0

    source = str(data.get("source") or "unknown")
    result = GoodImportResult(good_version=version, source=source, issues=issues)
    occupied = {}

    def check_location(owner, slot, path):
        if not owner:
            return
        previous = occupied.setdefault((owner, slot), path)
        if previous != path:
            issues.append(ValidationIssue("error", f"{path}.location",
                                          f"同一角色的装备位置与 {previous} 冲突"))

    # 1) Characters
    raw_chars = data.get("characters", [])
    if raw_chars is not None and not isinstance(raw_chars, list):
        issues.append(ValidationIssue("error", "$.characters", "characters 必须为数组"))
        raw_chars = []
    seen_chars: set[str] = set()
    for idx, item in enumerate(raw_chars or []):
        path = f"$.characters[{idx}]"
        if not isinstance(item, dict):
            issues.append(ValidationIssue("error", path, "角色条目必须为对象"))
            continue
        raw_key = str(item.get("key") or "").strip()
        if not raw_key:
            issues.append(ValidationIssue("error", f"{path}.key", "缺少角色 key"))
            continue
        ckey, name_zh, name_en, matched = active_resolver.resolve("characters", raw_key)
        if not matched and resolver is not None:
            issues.append(
                ValidationIssue("warning", f"{path}.key", f"外部映射表未收录角色 key: {raw_key}")
            )
        if ckey in seen_chars:
            issues.append(ValidationIssue("warning", f"{path}.key", f"重复的角色条目: {ckey}"))
        seen_chars.add(ckey)

        level = _as_int(item.get("level"))
        if level is None or not (1 <= level <= 100):
            issues.append(ValidationIssue("error", f"{path}.level", f"角色等级非法 (1..100): {item.get('level')!r}"))
            continue
        constellation = _as_int(item.get("constellation", 0))
        if constellation is None or not (0 <= constellation <= 6):
            issues.append(
                ValidationIssue("error", f"{path}.constellation", f"命座非法 (0..6): {item.get('constellation')!r}")
            )
            continue
        ascension = _as_int(item.get("ascension", 0))
        if ascension is None:
            issues.append(ValidationIssue("error", f"{path}.ascension", f"突破阶段非法: {item.get('ascension')!r}"))
            continue
        _check_ascension_vs_level(level, ascension, path, issues)

        talent = item.get("talent") or {}
        if not isinstance(talent, dict):
            issues.append(ValidationIssue("error", f"{path}.talent", "talent 必须为对象"))
            continue
        t_auto = _as_int(talent.get("auto", 1))
        t_skill = _as_int(talent.get("skill", 1))
        t_burst = _as_int(talent.get("burst", 1))
        for tname, tval in (("auto", t_auto), ("skill", t_skill), ("burst", t_burst)):
            if tval is None or not (1 <= tval <= 15):
                issues.append(
                    ValidationIssue("error", f"{path}.talent.{tname}", f"天赋等级非法 (1..15): {talent.get(tname)!r}")
                )
        if any(v is None or not (1 <= v <= 15) for v in (t_auto, t_skill, t_burst)):
            continue

        result.characters.append(
            ParsedCharacter(
                key=ckey,
                name_zh=name_zh,
                name_en=name_en,
                level=level,
                constellation=constellation,
                ascension=ascension,
                talent_auto=t_auto,  # type: ignore[arg-type]
                talent_skill=t_skill,  # type: ignore[arg-type]
                talent_burst=t_burst,  # type: ignore[arg-type]
                element=str(item["element"]) if item.get("element") else None,
            )
        )

    # 2) Weapons
    raw_weapons = data.get("weapons", [])
    if raw_weapons is not None and not isinstance(raw_weapons, list):
        issues.append(ValidationIssue("error", "$.weapons", "weapons 必须为数组"))
        raw_weapons = []
    for idx, item in enumerate(raw_weapons or []):
        path = f"$.weapons[{idx}]"
        if not isinstance(item, dict):
            issues.append(ValidationIssue("error", path, "武器条目必须为对象"))
            continue
        raw_key = str(item.get("key") or "").strip()
        if not raw_key:
            issues.append(ValidationIssue("error", f"{path}.key", "缺少武器 key"))
            continue
        wkey, name_zh, name_en, matched = active_resolver.resolve("weapons", raw_key)
        if not matched and resolver is not None:
            issues.append(
                ValidationIssue("warning", f"{path}.key", f"外部映射表未收录武器 key: {raw_key}")
            )
        level = _as_int(item.get("level"))
        if level is None or not (1 <= level <= 90):
            issues.append(ValidationIssue("error", f"{path}.level", f"武器等级非法 (1..90): {item.get('level')!r}"))
            continue
        ascension = _as_int(item.get("ascension", 0))
        if ascension is None or not (0 <= ascension <= 6):
            issues.append(ValidationIssue("error", f"{path}.ascension", f"武器突破阶段非法 (0..6): {item.get('ascension')!r}"))
            continue
        refinement = _as_int(item.get("refinement", 1))
        if refinement is None or not (1 <= refinement <= 5):
            issues.append(ValidationIssue("error", f"{path}.refinement", f"武器精炼非法 (1..5): {item.get('refinement')!r}"))
            continue
        loc_raw = str(item.get("location") or "").strip()
        loc_key, loc_zh, _, _ = active_resolver.resolve("characters", loc_raw) if loc_raw else ("", "", "", True)

        check_location(loc_key, "weapon", path)
        result.weapons.append(
            ParsedWeapon(
                key=wkey,
                name_zh=name_zh,
                name_en=name_en,
                level=level,
                ascension=ascension,
                refinement=refinement,
                location_key=loc_key,
                location_name_zh=loc_zh,
                lock=bool(item.get("lock", False)),
                source_id=str(item["id"]) if item.get("id") is not None else None,
            )
        )

    # 3) Artifacts
    raw_arts = data.get("artifacts", [])
    if raw_arts is not None and not isinstance(raw_arts, list):
        issues.append(ValidationIssue("error", "$.artifacts", "artifacts 必须为数组"))
        raw_arts = []
    for idx, item in enumerate(raw_arts or []):
        path = f"$.artifacts[{idx}]"
        if not isinstance(item, dict):
            issues.append(ValidationIssue("error", path, "圣遗物条目必须为对象"))
            continue
        raw_set = str(item.get("setKey") or "").strip()
        if not raw_set:
            issues.append(ValidationIssue("error", f"{path}.setKey", "缺少圣遗物 setKey"))
            continue
        skey, set_zh, set_en, matched = active_resolver.resolve("artifacts", raw_set)
        if not matched and resolver is not None:
            issues.append(
                ValidationIssue("warning", f"{path}.setKey", f"外部映射表未收录圣遗物套装: {raw_set}")
            )
        slot_key = str(item.get("slotKey") or "").strip()
        if slot_key not in VALID_ARTIFACT_SLOTS:
            issues.append(ValidationIssue("error", f"{path}.slotKey", f"未知圣遗物部位: {slot_key!r}"))
            continue
        rarity = _as_int(item.get("rarity"))
        if rarity is None or rarity not in MAX_ARTIFACT_LEVEL_BY_RARITY:
            issues.append(ValidationIssue("error", f"{path}.rarity", f"圣遗物星级非法 (1..5): {item.get('rarity')!r}"))
            continue
        level = _as_int(item.get("level"))
        max_lvl = MAX_ARTIFACT_LEVEL_BY_RARITY[rarity]
        if level is None or not (0 <= level <= max_lvl):
            issues.append(
                ValidationIssue("error", f"{path}.level", f"{rarity}★ 圣遗物等级非法 (0..{max_lvl}): {item.get('level')!r}")
            )
            continue
        main_stat = str(item.get("mainStatKey") or "").strip()
        if main_stat not in VALID_STAT_KEYS:
            issues.append(ValidationIssue("error", f"{path}.mainStatKey", f"未知主词条 statKey: {main_stat!r}"))
            continue
        if main_stat not in VALID_MAIN_STATS_BY_SLOT[slot_key]:
            issues.append(
                ValidationIssue(
                    "error",
                    f"{path}.mainStatKey",
                    f"部位 {slot_key} 不可能出现主词条 {main_stat}",
                )
            )
            continue

        # 解析已激活 substats + GOOD v3 unactivatedSubstats
        parsed_subs: List[ParsedSubstat] = []
        seen_sub_keys: set[str] = set()
        for field_name, is_unactivated in (("substats", False), ("unactivatedSubstats", True)):
            raw_subs = item.get(field_name) or []
            if not isinstance(raw_subs, list):
                issues.append(ValidationIssue("error", f"{path}.{field_name}", f"{field_name} 必须为数组"))
                continue
            for s_idx, sub in enumerate(raw_subs):
                s_path = f"{path}.{field_name}[{s_idx}]"
                if not isinstance(sub, dict):
                    issues.append(ValidationIssue("error", s_path, "副词条条目必须为对象"))
                    continue
                sub_key = str(sub.get("key") or "").strip()
                if not sub_key:
                    # 允许 GOOD 导出器留空占位槽
                    continue
                if sub_key not in VALID_SUBSTAT_KEYS:
                    issues.append(ValidationIssue("error", f"{s_path}.key", f"未知副词条 key: {sub_key!r}"))
                    continue
                if sub_key == main_stat:
                    issues.append(
                        ValidationIssue("error", f"{s_path}.key", f"副词条 {sub_key} 与主词条重复")
                    )
                    continue
                if sub_key in seen_sub_keys:
                    issues.append(
                        ValidationIssue("error", f"{s_path}.key", f"存在重复副词条: {sub_key}")
                    )
                    continue
                seen_sub_keys.add(sub_key)
                sub_val = _as_float(sub.get("value"))
                if sub_val is None or sub_val < 0:
                    issues.append(
                        ValidationIssue("error", f"{s_path}.value", f"副词条数值非法: {sub.get('value')!r}")
                    )
                    continue
                max_reason = SUBSTAT_MAX_REASONABLE.get(sub_key)
                if max_reason is not None and sub_val > max_reason:
                    issues.append(
                        ValidationIssue(
                            "warning",
                            f"{s_path}.value",
                            f"副词条 {sub_key}={sub_val} 高于常规上限 {max_reason}，请核对",
                        )
                    )
                init_val = _as_float(sub.get("initialValue"))
                if init_val is not None and init_val < 0:
                    issues.append(
                        ValidationIssue("warning", f"{s_path}.initialValue", f"initialValue 为负: {init_val}")
                    )
                    init_val = None
                parsed_subs.append(
                    ParsedSubstat(
                        key=sub_key,
                        value=sub_val,
                        initial_value=init_val,
                        unactivated=is_unactivated,
                    )
                )

        if len(parsed_subs) > 4:
            issues.append(
                ValidationIssue("error", f"{path}.substats", f"副词条总数超过 4 条: {len(parsed_subs)}")
            )
            continue

        loc_raw = str(item.get("location") or "").strip()
        loc_key, loc_zh, _, _ = active_resolver.resolve("characters", loc_raw) if loc_raw else ("", "", "", True)

        total_rolls = _as_int(item.get("totalRolls"))
        if total_rolls is not None and total_rolls < 0:
            issues.append(
                ValidationIssue("error", f"{path}.totalRolls", f"totalRolls 不能为负数: {total_rolls}")
            )
            total_rolls = None
        check_location(loc_key, slot_key, path)
        result.artifacts.append(
            ParsedArtifact(
                set_key=skey,
                set_name_zh=set_zh,
                set_name_en=set_en,
                slot_key=slot_key,
                level=level,
                rarity=rarity,
                main_stat_key=main_stat,
                location_key=loc_key,
                location_name_zh=loc_zh,
                lock=bool(item.get("lock", False)),
                substats=parsed_subs,
                total_rolls=total_rolls,
                astral_mark=bool(item.get("astralMark", False)),
                elixir_crafted=bool(item.get("elixirCrafted", False)),
                source_id=str(item["id"]) if item.get("id") is not None else None,
            )
        )

    result.metadata = {
        "characters_count": len(result.characters),
        "weapons_count": len(result.weapons),
        "artifacts_count": len(result.artifacts),
        "error_count": result.error_count,
        "warning_count": result.warning_count,
    }
    return result


# ---------------------------------------------------------------------------
# SQLite accounts.db Schema 与写入接口
# ---------------------------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS account_meta (
    uid TEXT PRIMARY KEY,
    good_version INTEGER NOT NULL,
    import_source TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS characters (
    uid TEXT NOT NULL,
    char_key TEXT NOT NULL,
    name_zh TEXT NOT NULL,
    name_en TEXT NOT NULL,
    level INTEGER NOT NULL CHECK(level BETWEEN 1 AND 100),
    constellation INTEGER NOT NULL CHECK(constellation BETWEEN 0 AND 6),
    ascension INTEGER NOT NULL CHECK(ascension BETWEEN 0 AND 6),
    talent_auto INTEGER NOT NULL CHECK(talent_auto BETWEEN 1 AND 15),
    talent_skill INTEGER NOT NULL CHECK(talent_skill BETWEEN 1 AND 15),
    talent_burst INTEGER NOT NULL CHECK(talent_burst BETWEEN 1 AND 15),
    element TEXT,
    PRIMARY KEY (uid, char_key)
);

CREATE TABLE IF NOT EXISTS weapons (
    uid TEXT NOT NULL,
    item_idx INTEGER NOT NULL,
    weapon_key TEXT NOT NULL,
    name_zh TEXT NOT NULL,
    name_en TEXT NOT NULL,
    level INTEGER NOT NULL CHECK(level BETWEEN 1 AND 90),
    ascension INTEGER NOT NULL CHECK(ascension BETWEEN 0 AND 6),
    refinement INTEGER NOT NULL CHECK(refinement BETWEEN 1 AND 5),
    location_key TEXT NOT NULL DEFAULT '',
    location_name_zh TEXT NOT NULL DEFAULT '',
    is_locked INTEGER NOT NULL DEFAULT 0,
    source_id TEXT,
    PRIMARY KEY (uid, item_idx)
);

CREATE TABLE IF NOT EXISTS artifacts (
    uid TEXT NOT NULL,
    item_idx INTEGER NOT NULL,
    set_key TEXT NOT NULL,
    set_name_zh TEXT NOT NULL,
    set_name_en TEXT NOT NULL,
    slot_key TEXT NOT NULL,
    level INTEGER NOT NULL CHECK(level BETWEEN 0 AND 20),
    rarity INTEGER NOT NULL CHECK(rarity BETWEEN 1 AND 5),
    main_stat_key TEXT NOT NULL,
    location_key TEXT NOT NULL DEFAULT '',
    location_name_zh TEXT NOT NULL DEFAULT '',
    is_locked INTEGER NOT NULL DEFAULT 0,
    substats_json TEXT NOT NULL,
    total_rolls INTEGER,
    astral_mark INTEGER NOT NULL DEFAULT 0,
    elixir_crafted INTEGER NOT NULL DEFAULT 0,
    source_id TEXT,
    PRIMARY KEY (uid, item_idx)
);
""".strip()


def build_schema_sql() -> str:
    """返回 accounts.db 初始化 DDL SQL。"""
    return SCHEMA_SQL


def write_import_to_sqlite(
    result: GoodImportResult,
    db_path: Union[str, Path],
    uid: str,
    replace_existing: bool = True,
    allow_warnings: bool = True,
) -> Dict[str, int]:
    """
    事务化将解析结果写入 SQLite accounts.db。
    若 result.error_count > 0，抛出 ValueError 拒绝污染数据库。
    """
    uid_clean = str(uid or "").strip()
    if not uid_clean:
        raise ValueError("uid 不能为空")
    if not result.is_valid:
        raise ValueError(f"导入数据存在 {result.error_count} 个 error，拒绝写入 accounts.db")
    if not allow_warnings and result.warning_count > 0:
        raise ValueError(f"严格模式：存在 {result.warning_count} 个 warning，拒绝写入")

    db_file = Path(db_path)
    db_file.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(db_file), timeout=5.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.executescript(SCHEMA_SQL)
        with conn:
            write_import_rows(conn, result, uid_clean, replace_existing=replace_existing)
        return {
            "characters": len(result.characters),
            "weapons": len(result.weapons),
            "artifacts": len(result.artifacts),
        }
    finally:
        conn.close()


def write_import_rows(conn: sqlite3.Connection, result: GoodImportResult, uid_clean: str, *,
                      replace_existing: bool = True) -> None:
    """Write validated rows inside the caller's transaction, with the schema already installed."""
    if not uid_clean or not result.is_valid:
        raise ValueError("无效的账号或 GOOD 数据")
    now_iso = datetime.now(timezone.utc).isoformat()
    if replace_existing:
        conn.execute("DELETE FROM characters WHERE uid = ?", (uid_clean,))
        conn.execute("DELETE FROM weapons WHERE uid = ?", (uid_clean,))
        conn.execute("DELETE FROM artifacts WHERE uid = ?", (uid_clean,))

    conn.execute(
        """
        INSERT INTO account_meta (uid, good_version, import_source, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(uid) DO UPDATE SET
            good_version = excluded.good_version,
            import_source = excluded.import_source,
            updated_at = excluded.updated_at
        """,
        (uid_clean, result.good_version, result.source, now_iso),
    )

    conn.executemany(
        """
        INSERT INTO characters (
            uid, char_key, name_zh, name_en, level, constellation,
            ascension, talent_auto, talent_skill, talent_burst, element
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(uid, char_key) DO UPDATE SET
            name_zh = excluded.name_zh,
            name_en = excluded.name_en,
            level = excluded.level,
            constellation = excluded.constellation,
            ascension = excluded.ascension,
            talent_auto = excluded.talent_auto,
            talent_skill = excluded.talent_skill,
            talent_burst = excluded.talent_burst,
            element = excluded.element
        """,
        [
            (
                uid_clean,
                c.key,
                c.name_zh,
                c.name_en,
                c.level,
                c.constellation,
                c.ascension,
                c.talent_auto,
                c.talent_skill,
                c.talent_burst,
                c.element,
            )
            for c in result.characters
        ],
    )

    conn.executemany(
        """
        INSERT INTO weapons (
            uid, item_idx, weapon_key, name_zh, name_en, level, ascension,
            refinement, location_key, location_name_zh, is_locked, source_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                uid_clean,
                idx,
                w.key,
                w.name_zh,
                w.name_en,
                w.level,
                w.ascension,
                w.refinement,
                w.location_key,
                w.location_name_zh,
                1 if w.lock else 0,
                w.source_id,
            )
            for idx, w in enumerate(result.weapons)
        ],
    )

    conn.executemany(
        """
        INSERT INTO artifacts (
            uid, item_idx, set_key, set_name_zh, set_name_en, slot_key,
            level, rarity, main_stat_key, location_key, location_name_zh,
            is_locked, substats_json, total_rolls, astral_mark, elixir_crafted, source_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                uid_clean,
                idx,
                a.set_key,
                a.set_name_zh,
                a.set_name_en,
                a.slot_key,
                a.level,
                a.rarity,
                a.main_stat_key,
                a.location_key,
                a.location_name_zh,
                1 if a.lock else 0,
                json.dumps(
                    [
                        {
                            "key": s.key,
                            "value": s.value,
                            "initialValue": s.initial_value,
                            "unactivated": s.unactivated,
                        }
                        for s in a.substats
                    ],
                    ensure_ascii=False,
                ),
                a.total_rolls,
                1 if a.astral_mark else 0,
                1 if a.elixir_crafted else 0,
                a.source_id,
            )
            for idx, a in enumerate(result.artifacts)
        ],
    )


def read_account_summary(db_path: Union[str, Path], uid: str) -> Dict[str, Any]:
    """只读查询某 UID 在 accounts.db 中的角色练度概览（供推荐引擎判断 own db 是否为空）。"""
    db_file = Path(db_path)
    empty = {"exists": False, "uid": uid, "characters_count": 0, "weapons_count": 0, "artifacts_count": 0}
    if not db_file.exists():
        return empty
    conn = sqlite3.connect(str(db_file), timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.row_factory = sqlite3.Row
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "account_meta" not in tables:
            return empty
        meta = conn.execute(
            "SELECT good_version, import_source, updated_at FROM account_meta WHERE uid = ?",
            (uid,),
        ).fetchone()
        c_cnt = conn.execute("SELECT COUNT(*) FROM characters WHERE uid = ?", (uid,)).fetchone()[0] if "characters" in tables else 0
        w_cnt = conn.execute("SELECT COUNT(*) FROM weapons WHERE uid = ?", (uid,)).fetchone()[0] if "weapons" in tables else 0
        a_cnt = conn.execute("SELECT COUNT(*) FROM artifacts WHERE uid = ?", (uid,)).fetchone()[0] if "artifacts" in tables else 0
        return {
            "exists": meta is not None,
            "uid": uid,
            "good_version": meta["good_version"] if meta else None,
            "import_source": meta["import_source"] if meta else None,
            "updated_at": meta["updated_at"] if meta else None,
            "characters_count": c_cnt,
            "weapons_count": w_cnt,
            "artifacts_count": a_cnt,
        }
    finally:
        conn.close()
