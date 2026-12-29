"""Compact KQM guide notes for the online planner.

Each check is a synthesis of the linked guides for its required/alternative
characters. Links stay in the adjacent data file, never in the model payload.
"""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re

from .avatar_catalog import AvatarCatalog


_GUIDES = Path(__file__).with_suffix(".json")
_CATALOG = Path(__file__).resolve().parents[3] / "assets" / "combat_avatar.json"


@lru_cache(maxsize=1)
def _load():
    data = json.loads(_GUIDES.read_text(encoding="utf-8"))
    return AvatarCatalog.load_default(_CATALOG), data["roles"], data["checks"]


def _plain(text):
    # Only curated short Chinese notes and catalog names, never raw input.
    return isinstance(text, str) and re.fullmatch(r"[\u3400-\u9fff·，、。]{1,64}", text)


def burst_stances(team):
    """Only gate attack strings for modes actually opened by a burst."""
    from .mechanic_review import field_requirements
    result = {n for n, text in field_requirements(team).items() if text.startswith("Q开启")}
    try:
        _, roles, _ = _load()
        result.update(n for n in team if roles.get(n, {}).get("stance", {}).get("trigger") == "Q")
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return result


def review_guide_moves(team, keys):
    """Check a repeating plan against sourced roles, without choosing any moves.

    The stance and buff windows in the data are talent durations from the
    project skill catalog. Only explicit minimum durations contribute to elapsed
    time. We cannot infer live hit timing, animations, movement or field uptime.
    """
    from .combat_coach import _parse_online
    plan = _parse_online(team, keys)
    if not plan:
        return {}
    try:
        _, guides, _ = _load()
    except (OSError, ValueError, TypeError, KeyError):
        return {}
    _, steps, minima, _ = plan
    spans = [low if low is not None else step[2] for step, low in zip(steps, minima)]
    risks, hints, buffs = [], [], []
    for i, (actor, move, _) in enumerate(steps):
        guide = guides.get(actor, {})
        toggle = guide.get("toggle")
        if toggle and move == toggle["action"]:
            risks.append(f'{actor}每轮无条件{move}会{toggle["effect"]}。形态未确认，不应写入重复循环。')
        buff = guide.get("buff")
        if buff and move == buff["trigger"]:
            buffs.append((i, actor, buff))

    for i, (actor, move, _) in enumerate(steps):
        stance = guides.get(actor, {}).get("stance")
        if not stance or move != stance["trigger"]:
            continue
        primary, window = stance["primary"], stance["seconds"]
        attacks = {}
        held_skill = 0
        for j in range(i + 1, len(steps)):
            name, action, _ = steps[j]
            if name != actor or action == move:
                break
            if action in ("普攻", "重击"):
                attacks[action] = attacks.get(action, 0) + spans[j]
            elif action == "长按E":
                held_skill += spans[j]
        # A counted normal attack has zero known duration. Its presence is
        # still evidence of an intended trigger, never of how long it lasted.
        if held_skill >= window / 2 and primary not in attacks:
            risks.append(f'{actor}{move}后的{window}秒输出期安排了长按E共{held_skill:g}秒，'
                         f'缺少{primary}。长按E是元素战技，不能代替{primary}，请核对动作和手法。')
        # A short trigger attack or an interruptible filler is not evidence
        # that the whole stance is being spent on the wrong attack type.
        used = sum(attacks.values())
        if used < window / 2:
            continue
        if primary not in attacks:
            risks.append(f'{actor}{move}后至少{used:g}秒只有{"、".join(attacks)}。'
                         f'核对{window}秒输出期的主攻类型，通常以{primary}为主，兼顾协同触发。')
        for b, source, buff in buffs:
            if source == actor or buff["stat"] != stance["stat"]:
                continue
            label = f'{source}{buff["trigger"]}的{buff["seconds"]}秒增益'
            if b > i:
                risks.append(f'{label}排在{actor}{move}之后，首轮启动无法获得该增益。')
                continue
            delay = sum(spans[b+1:i])
            if delay + min(used, window) > buff["seconds"]:
                risks.append(f'{label}已安排至少{delay:g}秒前置动作，难覆盖{actor}的输出期。')
            elif any(n not in (actor, source) for n, _, _ in steps[b+1:i]):
                hints.append(f'{label}与{actor}之间还有其他角色，核对动画和切换耗时。')
    return {k: list(dict.fromkeys(v)) for k, v in (("risks", risks), ("hints", hints)) if v}


def conditional_roles(names):
    """Expose support requirements in terms of this pool, before a team is chosen."""
    try:
        catalog, _, rules = _load()
    except (OSError, ValueError, KeyError):
        return {}
    result = {}
    for rule in rules:
        if not rule.get("unsupported_claims") or "max" not in rule:
            continue
        for actor in rule["requires"]:
            if actor in names:
                partners = [n for n in names if n!=actor and (spec:=catalog.resolve(n))
                            and spec.element in rule.get("elements",())]
                result[actor] = {"min_partners":rule["max"]+1,"from":partners,"benefits":rule["unsupported_claims"]}
    return result


def conflicting_claim(team, description):
    """Check only explicitly claimed benefits, never prohibit a character or team."""
    if not isinstance(description,str) or not description:
        return ""
    checks = guide_facts(team).get("checks",())
    if not checks:
        return ""
    for rule in _load()[2]:
        if rule.get("note") not in checks or not rule.get("unsupported_claims"):
            continue
        for part in re.split(r"[，。；、,;→]",description):
            if (any(n in part for n in rule["requires"])
                    and any(t in part for t in rule["unsupported_claims"])
                    and not re.search(r"不能|不计|不足|无法|不触发|未满足|不依赖", part)):
                return rule["note"]
    return ""


def guide_facts(names) -> dict:
    """Return only relevant tactics. A candidate pool is not a confirmed party."""
    if isinstance(names, (str, bytes)) or not names:
        return {}
    try:
        catalog, guides, rules = _load()
        roster = {}
        for name in names:
            if not isinstance(name, str) or not name.strip() or name.strip().isdigit():
                continue
            spec = catalog.resolve(name)
            if spec and spec.element and spec.name not in roster:
                roster[spec.name] = spec.element
        # Never claim that an element is absent if a slot is unknown.
        complete = len(names) == 4 and len(roster) == 4
        field = "note" if complete else "role"
        roles = {n: guides[n][field] for n in roster if n in guides
                 and _plain(n) and _plain(guides[n][field])}
        if not roles:
            return {}
        result = {"roles": roles}
        if complete:
            checks = []
            for rule in rules:
                if not all(n in roster for n in rule["requires"]):
                    continue
                if rule.get("one_of") and not any(n in roster for n in rule["one_of"]):
                    continue
                count = sum(e in rule.get("elements", ()) for e in roster.values())
                if rule.get("min", 0) <= count <= rule.get("max", 4) and _plain(rule["note"]):
                    checks.append(rule["note"])
            if checks:
                result["checks"] = checks[:4]
        return result
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        # Missing optional guide data should not disable the online planner.
        return {}
