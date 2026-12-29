"""Read-only menu suggestions. The caller owns opt-in and online failure checks."""
from pathlib import Path

from .avatar_catalog import AvatarCatalog
from .season_db import SeasonDatabase


def suggest(stage, facts):
    """Return (zero-based option, short reason) for a known choice screen only."""
    if stage not in ("伙伴招募", "演出结算", "选卡") or not isinstance(facts, dict):
        return None
    cards = facts.get("options")
    if not isinstance(cards, list) or not cards or facts.get("choose", 1) != 1:
        return None
    roster = facts.get("available", facts.get("last_seen_available")) or []
    if not isinstance(roster, (list, tuple, dict)):
        return None
    names = set()
    for unit in roster:
        if isinstance(unit, dict):
            if unit.get("vigor") == 0:
                continue
            unit = unit.get("name")
        if isinstance(unit, str) and unit.strip():
            names.add(unit.strip())

    catalog = AvatarCatalog.load_default(Path(__file__).resolve().parents[3] / "assets" / "combat_avatar.json")
    elements = {spec.element for name in names if (spec := catalog.resolve(name)) and spec.element}
    if stage != "选卡":
        # Follow the existing roster planner's element coverage preference.
        seen, ranked = set(), []
        for i, card in enumerate(cards):
            if not isinstance(card, dict):
                return None
            name, level = card.get("name"), card.get("level")
            if (not isinstance(name, str) or not name.strip() or name in seen
                    or type(level) is not int or not 1 <= level <= 100):
                return None
            seen.add(name)
            if name in names:
                continue
            spec = catalog.resolve(name)
            adds = bool(elements and spec and spec.element and spec.element not in elements)
            ranked.append(((adds, level), i))
        if not ranked:
            return None
        (adds, level), index = max(ranked, key=lambda r: r[0])
        reason = "补充当前缺少的元素" if adds else "按可见等级优先"
        if sum(score == (adds, level) for score, _ in ranked) > 1:
            reason += "，同分取靠前"
        return index, reason

    costs = facts.get("costs")
    if (not isinstance(costs, list) or len(costs) != len(cards)
            or not all(isinstance(c, str) and c.strip() for c in cards)):
        return None
    flowers = facts.get("flowers")
    valid = [i for i, cost in enumerate(costs) if type(cost) is int and
             (cost >= 0 or (type(flowers) is int and flowers >= -cost))]
    if not valid:
        return None
    recruits = [i for i in valid if "伙伴" in cards[i] or "角色" in cards[i]]
    fights = [i for i in valid if "战斗" in cards[i]]
    if recruits and (not names or len(names) < 4):
        return max(recruits, key=costs.__getitem__), "优先补足四人" if names else "阵容未知，先补伙伴"
    free = [i for i in valid if costs[i] == 0 and i not in fights]
    if free:
        return free[0], "先看免费事件，保留幻剧之花"
    if fights and (not names or len(names) >= 4):
        act, enemies = facts.get("act"), facts.get("enemies")
        if (len(fights) > 1 and type(act) is int and act > 0 and isinstance(enemies, list)
                and len(cards) == len(enemies)
                and all(isinstance(enemies[i], str) and enemies[i] for i in fights)):
            ranking = SeasonDatabase().rank_event_cards(
                [enemies[i] for i in fights], act=act, available_elements=elements)
            if all(item.match for item in ranking.ranked) and ranking.ranked[0].score > ranking.ranked[1].score:
                return fights[ranking.best_index], "按本季关卡和元素对策评估"
        return max(fights, key=costs.__getitem__), "先查看战斗，优先花奖励"
    other = [i for i in valid if i not in fights]
    if other:
        return max(other, key=costs.__getitem__), "优先保留幻剧之花"
    return None
