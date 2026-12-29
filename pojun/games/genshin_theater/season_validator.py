#!/usr/bin/env python3
"""Standalone validator for Pojun-Genshin-Assistant season metadata JSON files.

Guarantees that assets/seasons/<YYYY-MM>.json contains ONLY publicly fixed
official season mechanics (elements, roster limits, opening 6, special guests,
bosses, arcana challenges) and ZERO hardcoded personal/demo characters or
fake fallback entries.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Set, Tuple


REQUIRED_TOP_KEYS: Set[str] = {
    "schema_version",
    "season_id",
    "elements",
    "official_opening_cast",
    "official_special_guests",
    "modes",
    "bosses",
    "arcana_challenges",
}

FORBIDDEN_KEY_PATTERNS: Tuple[str, ...] = (
    "user_",
    "personal_",
    "my_",
    "demo_",
    "sample_",
    "owned_",
    "account_",
    "uid",
    "local_fallback",
    "fallback_",
    "disabled_special_guests",
    "recommended_team",
    "player_roster",
)

FORBIDDEN_VALUE_SUBSTRINGS: Tuple[str, ...] = (
    "local-fallback",
    "【数据缺口说明】",
    "示例角色",
    "个人练度",
)


MODE_ROSTER_THRESHOLDS: Dict[str, Tuple[int, int, str]] = {
    "visionary": (22, 26, "卓越模式"),
    "lunar": (28, 32, "月谕模式"),
}

_ELEMENT_ALIASES: Dict[str, str] = {
    "火": "Pyro",
    "pyro": "Pyro",
    "水": "Hydro",
    "hydro": "Hydro",
    "风": "Anemo",
    "anemo": "Anemo",
    "雷": "Electro",
    "electro": "Electro",
    "草": "Dendro",
    "dendro": "Dendro",
    "冰": "Cryo",
    "cryo": "Cryo",
    "岩": "Geo",
    "geo": "Geo",
}

_HIGH_RES_PCT_ZH_RE = re.compile(r"(火|水|风|雷|草|冰|岩)(?:元素)?抗性?\s*[:：]?\s*(\d{1,3})\s*%")
_HIGH_RES_QUAL_ZH_RE = re.compile(r"高(?:额)?(火|水|风|雷|草|冰|岩)(?:元素)?抗")
_HIGH_RES_PCT_EN_RE = re.compile(
    r"(?:(\d{1,3})\s*%\s*(pyro|hydro|anemo|electro|dendro|cryo|geo)\s*res(?:istance)?)"
    r"|(?:(pyro|hydro|anemo|electro|dendro|cryo|geo)\s*res(?:istance)?\s*[:=]?\s*(\d{1,3})\s*%)",
    re.IGNORECASE,
)


def _canonical_element(name: str) -> str | None:
    return _ELEMENT_ALIASES.get(str(name).strip().lower())


def _extract_roster_bounds(mode_cfg: Dict[str, Any]) -> Tuple[int | None, int | None]:
    min_keys = ("min_characters", "min_chars", "min_roster", "roster_min", "min")
    max_keys = ("max_characters", "max_chars", "max_roster", "roster_max", "max")
    min_val: int | None = None
    max_val: int | None = None
    for k in min_keys:
        if k in mode_cfg and isinstance(mode_cfg[k], (int, float)) and not isinstance(mode_cfg[k], bool):
            min_val = int(mode_cfg[k])
            break
    for k in max_keys:
        if k in mode_cfg and isinstance(mode_cfg[k], (int, float)) and not isinstance(mode_cfg[k], bool):
            max_val = int(mode_cfg[k])
            break
    if min_val is None or max_val is None:
        raw_range = mode_cfg.get("roster_range") or mode_cfg.get("character_range")
        if isinstance(raw_range, list) and len(raw_range) == 2:
            if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in raw_range):
                min_val = int(raw_range[0]) if min_val is None else min_val
                max_val = int(raw_range[1]) if max_val is None else max_val
        elif isinstance(raw_range, str):
            m = re.search(r"(\d{1,2})\s*[-~至到]\s*(\d{1,2})", raw_range)
            if m:
                min_val = int(m.group(1)) if min_val is None else min_val
                max_val = int(m.group(2)) if max_val is None else max_val
    return min_val, max_val


def _extract_high_res_elements(entry: Dict[str, Any], min_res_pct: int = 50) -> Set[str]:
    high_res: Set[str] = set()
    resistances = entry.get("resistances") or entry.get("elemental_resistances")
    if isinstance(resistances, dict):
        for elem_key, val in resistances.items():
            canon = _canonical_element(elem_key)
            if not canon or isinstance(val, bool) or not isinstance(val, (int, float)):
                continue
            pct = val * 100.0 if 0.0 < val <= 1.0 else float(val)
            if pct >= min_res_pct:
                high_res.add(canon)

    immune = entry.get("immune_elements")
    if isinstance(immune, list):
        for elem in immune:
            canon = _canonical_element(str(elem))
            if canon:
                high_res.add(canon)

    texts: List[str] = []
    for field_name in ("tip", "quick_tip", "notes", "mechanics"):
        val = entry.get(field_name)
        if isinstance(val, str) and val:
            texts.append(val)
    danger_tags = entry.get("danger_tags")
    if isinstance(danger_tags, list):
        texts.extend(str(t) for t in danger_tags if isinstance(t, str))

    for text in texts:
        for elem_zh, pct_str in _HIGH_RES_PCT_ZH_RE.findall(text):
            if int(pct_str) >= min_res_pct:
                canon = _canonical_element(elem_zh)
                if canon:
                    high_res.add(canon)
        for elem_zh in _HIGH_RES_QUAL_ZH_RE.findall(text):
            canon = _canonical_element(elem_zh)
            if canon:
                high_res.add(canon)
        for pct1, elem1, elem2, pct2 in _HIGH_RES_PCT_EN_RE.findall(text):
            pct_str = pct1 or pct2
            elem_en = elem1 or elem2
            if pct_str and int(pct_str) >= min_res_pct:
                canon = _canonical_element(elem_en)
                if canon:
                    high_res.add(canon)
    return high_res


def _walk_keys(obj: Any, path: str = "$") -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            cur = f"{path}.{k}"
            found.append((cur, str(k)))
            found.extend(_walk_keys(v, cur))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            found.extend(_walk_keys(item, f"{path}[{idx}]"))
    return found


def _walk_strings(obj: Any, path: str = "$") -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    if isinstance(obj, str):
        found.append((path, obj))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            found.extend(_walk_strings(v, f"{path}.{k}"))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            found.extend(_walk_strings(item, f"{path}[{idx}]"))
    return found


def validate_season_data(data: Dict[str, Any], expected_season_id: str | None = None) -> List[str]:
    """Return a list of validation errors (empty list == valid)."""
    errors: List[str] = []

    if not isinstance(data, dict):
        return ["Root JSON value must be an object"]

    # Support both prompt_opt official schema and SeasonDatabase assets/seasons schema
    is_assets_schema = "boss_schedule" in data and "official_opening_cast" not in data
    if is_assets_schema:
        for req_key in ("season_id", "elements", "boss_schedule", "arcana_challenges"):
            if req_key not in data:
                errors.append(f"Missing required assets/seasons key: {req_key}")
    else:
        missing = sorted(REQUIRED_TOP_KEYS - set(data.keys()))
        if missing:
            errors.append(f"Missing required keys: {missing}")

    season_id = str(data.get("season_id", ""))
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", season_id):
        errors.append(f"Invalid season_id format (expected YYYY-MM): {season_id!r}")
    if expected_season_id and season_id != expected_season_id:
        errors.append(f"season_id mismatch: got {season_id!r}, expected {expected_season_id!r}")

    elements = data.get("elements")
    if not isinstance(elements, list) or len(elements) != 3:
        errors.append("elements must be a list of exactly 3 allowed elements")

    if is_assets_schema:
        bosses = data.get("boss_schedule")
        if not isinstance(bosses, list) or len(bosses) < 3:
            errors.append("boss_schedule must contain at least 3 act boss definitions")
        guests = data.get("special_guests", [])
        if guests and (not isinstance(guests, list) or len(guests) != 4):
            errors.append("special_guests must contain exactly 4 characters when populated")
        opening_chars = data.get("opening_characters")
        if (
            not isinstance(opening_chars, list)
            or not [x for x in opening_chars if isinstance(x, str) and x.strip()]
        ):
            errors.append(
                "opening_characters must be a non-empty list of characters"
            )
    else:
        opening = data.get("official_opening_cast")
        if not isinstance(opening, list) or len(opening) != 6:
            errors.append("official_opening_cast must contain exactly 6 characters")
        else:
            slots = [item.get("slot") for item in opening if isinstance(item, dict)]
            if sorted(slots) != [1, 2, 3, 4, 5, 6]:
                errors.append(f"official_opening_cast slots must be 1..6, got {slots}")

        guests = data.get("official_special_guests")
        if not isinstance(guests, list) or len(guests) != 4:
            errors.append("official_special_guests must contain exactly 4 characters")

        bosses = data.get("bosses")
        if not isinstance(bosses, list) or len(bosses) < 3:
            errors.append("bosses must contain at least 3 act boss definitions")
        else:
            for idx, boss in enumerate(bosses):
                if not isinstance(boss, dict):
                    errors.append(f"bosses[{idx}] must be an object")
                    continue
                for key in ("act", "name_zh", "mechanics"):
                    if key not in boss or not boss[key]:
                        errors.append(f"bosses[{idx}] missing required field '{key}'")

    # Cross-field validation: mode roster thresholds (Visionary 22-26, Lunar 28-32)
    modes = data.get("modes")
    if isinstance(modes, dict):
        for mode_key, (exp_min, exp_max, label_zh) in MODE_ROSTER_THRESHOLDS.items():
            mode_cfg = modes.get(mode_key)
            if not isinstance(mode_cfg, dict):
                continue
            min_val, max_val = _extract_roster_bounds(mode_cfg)
            if min_val is not None and min_val != exp_min:
                errors.append(
                    f"modes.{mode_key} ({label_zh}) min roster must be {exp_min}, got {min_val}"
                )
            if max_val is not None and max_val != exp_max:
                errors.append(
                    f"modes.{mode_key} ({label_zh}) max roster must be {exp_max}, got {max_val}"
                )

    # Cross-field validation: Boss counter_elements vs. own high-resistance/immune elements
    act_high_res: Dict[int, Set[str]] = {}
    boss_schedule = data.get("boss_schedule")
    if isinstance(boss_schedule, list):
        for entry in boss_schedule:
            if not isinstance(entry, dict):
                continue
            act = entry.get("act")
            if isinstance(act, int) and not isinstance(act, bool):
                res_elems = _extract_high_res_elements(entry)
                if res_elems:
                    act_high_res.setdefault(act, set()).update(res_elems)

    stages = data.get("stages")
    if isinstance(stages, list):
        for idx, stage in enumerate(stages):
            if not isinstance(stage, dict) or not stage.get("is_boss"):
                continue
            stage_id = str(stage.get("stage_id") or f"stages[{idx}]")
            act_range = [
                a for a in stage.get("act_range", [])
                if isinstance(a, int) and not isinstance(a, bool)
            ]
            high_res = _extract_high_res_elements(stage)
            for act in act_range:
                high_res.update(act_high_res.get(act, set()))
            shield_elems = {
                c for e in stage.get("shield_elements", [])
                if (c := _canonical_element(str(e)))
            }
            for counter in stage.get("counter_elements", []):
                canon = _canonical_element(str(counter))
                if canon and canon in high_res and canon not in shield_elems:
                    errors.append(
                        f"Boss stage '{stage_id}' (act {act_range}) lists high-resistance/immune "
                        f"element '{counter}' in counter_elements"
                    )

    boss_list = data.get("bosses")
    if isinstance(boss_list, list):
        for idx, boss in enumerate(boss_list):
            if not isinstance(boss, dict):
                continue
            boss_id = str(boss.get("name_zh") or boss.get("boss_id") or f"bosses[{idx}]")
            act = boss.get("act")
            high_res = _extract_high_res_elements(boss)
            if isinstance(act, int) and not isinstance(act, bool):
                high_res.update(act_high_res.get(act, set()))
            shield_elems = {
                c for e in boss.get("shield_elements", [])
                if (c := _canonical_element(str(e)))
            }
            for counter in boss.get("counter_elements", []):
                canon = _canonical_element(str(counter))
                if canon and canon in high_res and canon not in shield_elems:
                    errors.append(
                        f"Boss '{boss_id}' (act {act}) lists high-resistance/immune "
                        f"element '{counter}' in counter_elements"
                    )

    arcana = data.get("arcana_challenges")
    if not isinstance(arcana, list) or len(arcana) < 1:
        errors.append("arcana_challenges must be a non-empty list")

    # Enforce strict zero-hardcoding boundary
    for path, key in _walk_keys(data):
        low = key.lower()
        for pat in FORBIDDEN_KEY_PATTERNS:
            if low.startswith(pat) or f"_{pat}" in low:
                errors.append(f"Forbidden personal/fallback key '{key}' at {path}")

    for path, val in _walk_strings(data):
        low = val.lower()
        for sub in FORBIDDEN_VALUE_SUBSTRINGS:
            if sub.lower() in low:
                errors.append(f"Forbidden string marker '{sub}' at {path}")

    if data.get("data_scope") not in (None, "official_fixed_rules_only"):
        errors.append(f"Unexpected data_scope: {data.get('data_scope')!r}")

    return errors


def validate_season_file(path: str | Path, expected_season_id: str | None = None) -> List[str]:
    p = Path(path)
    if not p.exists():
        return [f"File not found: {p}"]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"Invalid JSON in {p}: {exc}"]
    return validate_season_data(data, expected_season_id=expected_season_id)


def main(argv: List[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print("Usage: python3 season_validator.py <path-to-season.json> [expected-YYYY-MM]")
        return 2
    target = args[0]
    expected = args[1] if len(args) >= 2 else None
    errors = validate_season_file(target, expected_season_id=expected)
    if errors:
        print(f"FAIL: {target}")
        for err in errors:
            print(f"  - {err}")
        return 1
    print(f"PASS: {target} (official-only, zero personal/hardcoded data)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
