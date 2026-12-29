"""Translate observed enemy identities into gcsim targets and qualify results.

In gcsim v2.52.1 parseTarget.go adds resistances, including the all-element
field. damage.go uses 1/(4*res+1) at high RES, so even 100% is not immunity.
Use explicit values for all eight types and exclude immune damage afterwards.
"""
from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
import re

_ROOT = Path(__file__).resolve().parents[3]
_ICONS = _ROOT / "models" / "monsters" / "index.json"
_MECHANICS = _ICONS.with_name("mechanics.json")
_WIKI = _ROOT / "assets" / "wiki" / "monster_mechanics.json"
_BASE = _ROOT / "tools" / "gcsim" / "target_catalog.json"
_TYPES = dict(Physical="物", Pyro="火", Hydro="水", Electro="雷", Cryo="冰",
              Anemo="风", Geo="岩", Dendro="草")


def _stamp(path):
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


@lru_cache(maxsize=4)
def _read(path, stamp):
    if stamp is not None:
        try:
            data = json.loads(path.read_bytes())
            if isinstance(data, dict):
                return data
        except (ValueError, OSError):
            pass
    return {}


def _sources():
    icons, records, cache = (_read(p, _stamp(p)) for p in (_ICONS, _MECHANICS, _WIKI))
    # Ambiguous icons cannot identify variants, even if one related name is known.
    local = {names[0]: records[icon] for icon, names in icons.items()
             if isinstance(names, list) and len(names) == 1 and isinstance(names[0], str)
             and isinstance(records.get(icon), dict)}
    wiki = cache.get("monsters")
    return local, wiki if isinstance(wiki, dict) else {}


def _values(field):
    return field if isinstance(field, (list, tuple)) else (field,)


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _profile(name, local, wiki, base, state):
    if not isinstance(wiki, dict):
        wiki = {}
    states = [row for row in _values(wiki.get("res_states")) if isinstance(row, dict)]
    phase = next((row for row in states if state and row.get("state") == state), {})
    baseline = wiki.get("base_res") or wiki.get("resistances")
    table = phase.get("resistances") or baseline
    table = table if isinstance(table, dict) else {}
    resist = {k: v for k,v in table.items() if k in _TYPES and _number(v, -100, 1000)}
    immune = {k for k,v in table.items() if k in _TYPES and v == "immune"}
    conflict = False
    shield = set()
    for row in (local, wiki):
        shield.update(k for k in _values(row.get("shield")) if isinstance(k, str) and k in _TYPES)
        if phase:
            continue
        for k in _values(row.get("immune")):
            if isinstance(k, str) and k in _TYPES:
                conflict |= k in resist
                immune.add(k)
        high = row.get("high_res")
        if isinstance(high, dict):
            for k,v in high.items():
                if k in _TYPES and _number(v, -100, 1000):
                    conflict |= k in resist and resist[k] != v
                    # Retain the documented higher RES for a conservative
                    # sensitivity check, never a winner when sources disagree.
                    resist[k] = max(resist.get(k, v), v)
    for k in immune:
        resist.pop(k, None)
    # Generic simulator profiles omit immunity and alternate phases. Only
    # fill missing values, retaining the gallery and explicit phase evidence.
    if not isinstance(base, dict):
        base = {}
    for k in _TYPES:
        v = base.get(k.lower())
        if k not in immune and _number(v, -1, 10):
            pct = round(100*v, 5)
            if not phase and k in resist and pct != resist[k]:
                conflict = True
            resist.setdefault(k, pct)
    freeze = base.get("freeze")
    # Older gallery entries sometimes state an equipped shield only in prose.
    # Do not match player advice like “建议带护盾” or “无视护盾”.
    if not shield and (wiki.get("shield_type") not in (None, "", "其他")
                       or "护盾" in str(wiki.get("raw_tags", ""))
                       or "shield" in _values(local.get("tags"))
                       or re.match(r"^[火水冰雷岩风草木]盾", name)
                       or re.search(r"并带有?[火水冰雷岩风草]甲?护?盾", str(local.get("fact", "")))):
        shield.add("unknown")
    return dict(resist=resist, immune=sorted(immune), shield=sorted(shield),
                phase=state if phase else "", dynamic=bool(states or state or wiki.get("res_notes")),
                invulnerable_window="invulnerable_window" in _values(local.get("tags")),
                freeze=freeze if _number(freeze, 0, 1) else None, conflict=conflict)


def _target_line(level, default, resist, index, freeze=None):
    # One specimen per observed type, never an inferred wave/kill count.
    # Space centers >2 radii apart to avoid accidental hitbox overlap.
    x = (0, 2.1, -2.1)[index % 3]
    y = 2.4 + 2.1 * (index // 3)
    values = " ".join(f"{k.lower()}={resist[k]/100 if k in resist else default}"
                      for k in _TYPES) if resist else f"resist={default}"
    if freeze is not None:
        values += f" freeze_resist={freeze}"
    return f"target lvl={level} {values} pos={x:g},{y:g} radius=1;"


def resolve_target(context, cfg):
    """Build a deterministic, JSON-safe target. No OCR/model text enters the script."""
    level = context.get("enemy_level")
    observed = type(level) is int and 1 <= level <= 200
    if not observed:
        level = cfg["target_level"]
    default = cfg["resist"]
    if type(level) is not int or not 1 <= level <= 200 or not _number(default, 0, 1):
        raise ValueError("无效的模拟目标参数")
    enemies = context.get("enemies") or ()
    if not isinstance(enemies, (list, tuple)):
        enemies = ()
    local, wiki = _sources()
    catalog = _read(_BASE, _stamp(_BASE))
    profiles, immune, shield = {}, {}, {}
    unknown = len(enemies) > 12
    for name in enemies[:12]:
        if not isinstance(name, str) or (name not in local and name not in wiki and name not in catalog):
            unknown = True
            continue
        if name in profiles:
            continue
        state = context.get("enemy_state")
        if isinstance(state, dict):
            state = state.get(name)
        elif len(enemies) != 1:
            state = None
        p = _profile(name, local.get(name, {}), wiki.get(name, {}), catalog.get(name, {}),
                     state if isinstance(state, str) else "")
        if not (p["resist"] or p["immune"] or p["shield"]):
            unknown = True
            continue
        profiles[name] = p
        for k in p["immune"]:
            immune.setdefault(k, []).append(name)
        for k in p["shield"]:
            shield.setdefault(k, []).append(name)

    mode = "multiple" if len(profiles)>1 or (profiles and unknown) else "single" if profiles else "neutral"
    lines, summary, notes = [], {}, []
    for name, p in profiles.items():
        lines.append(_target_line(level, default, p["resist"], len(lines), p["freeze"]))
        summary[name] = {k:v for k,v in p["resist"].items() if v != default*100}
    if unknown or not profiles:
        lines.append(_target_line(level, default, {}, len(lines)))
        notes.append("未知目标用基准抗性")
    if mode == "multiple":
        notes.append("每种敌人一靶，实际数量、站位和波次未知")
    if shield:
        notes.append("需处理护盾，未模拟破盾过程")
    mixed = bool(immune) and (unknown or any(len(v) != len(profiles) for v in immune.values()))
    if mixed:
        notes.append("混合免疫，无法按敌人拆分元素伤害")
    elif immune and not shield:
        notes.append("免疫伤害按元素剔除，未模拟常驻附着")
    if any(p["dynamic"] for p in profiles.values()):
        notes.append("固定抗性快照，不推演阶段变化")
    if any(p["invulnerable_window"] for p in profiles.values()):
        notes.append("未模拟无敌时间")
    if not local and profiles:
        notes.append("机制图鉴缺失，免疫与护盾可能不全")
    if any(p["conflict"] for p in profiles.values()):
        notes.append("资料有冲突，仅供参考")
    if any(len(p["resist"])+len(p["immune"]) < len(_TYPES) for p in profiles.values()):
        notes.append("缺少的抗性按基准估算")
    label = "基准" if not profiles else "敌群" if mode == "multiple" else "实敌抗性"
    if mode == "single":
        if immune:
            label = "".join(_TYPES[k] for k in immune) + "免"
        elif shield:
            label = "".join(_TYPES.get(k, "") for k in shield) + "盾"
        elif values := next(iter(summary.values())):
            k = max(values, key=values.get)
            label = f"{_TYPES[k]}抗{values[k]:g}%"
    return dict(mode=mode, line=" ".join(lines), label=label, level=level,
                level_observed=observed, default_resist=default, resist_pct=summary,
                freeze_resist={n:p["freeze"] for n,p in profiles.items() if p["freeze"] is not None},
                states={n:p["phase"] for n,p in profiles.items() if p["phase"]},
                immune=immune, shield=shield, rankable=mode=="single" and not notes,
                hide_dps=bool(shield or mixed), notes=notes)


def adjust_damage(report, stats, target):
    """Suppress unscorable encounters. Remove immune elements only if attributable."""
    if not target["rankable"]:
        report["rankable"] = False
    if target["mode"] != "neutral" and target["notes"]:
        report["approximate"] = True
    if not target["hide_dps"]:
        if not target["immune"]:
            return report
        immune = {k.lower() for k in target["immune"]}
        values = stats.get("element_dps")
        total = stats.get("dps", {})
        if (isinstance(values, dict) and isinstance(total, dict)
                and _number(total.get("mean"), 0, 1e9)):
            by_type = {k:row["mean"] for k,row in values.items()
                       if isinstance(k, str) and k == k.lower()
                       and isinstance(row, dict) and _number(row.get("mean"), 0, 1e9)}
            if (len(by_type) == len(values)
                    and math.isclose(sum(by_type.values()), total["mean"], abs_tol=1e-5)):
                report["dps"] = round(sum(v for k,v in by_type.items() if k not in immune))
                # The raw aggregate SD includes excluded damage and its covariance.
                report.pop("sd", None)
                return report
    report.pop("dps", None)
    report.pop("sd", None)
    return report
