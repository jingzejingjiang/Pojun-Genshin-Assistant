"""Small, stateless BetterGI condition subset for an already selected action.

See BetterGI AutoFight/Script/ConditionEvaluator.cs. Only allowlisted predicates
are interpreted. CombatCoach owns the sequence, cooldown evidence and retries.
"""
from __future__ import annotations

from collections.abc import Mapping
import re


def compile_condition(expression, team):
    """Return OR branches of AND terms. Unsupported expressions impose no gate."""
    if not isinstance(expression, str) or not 0 < len(expression) <= 256:
        return ()
    branches = []
    for branch in expression.split("||"):
        terms = []
        for text in branch.split("&&"):
            term = text.strip()
            if term in ("e-ready", "q-ready", "onfield", "low-hp", "!low-hp"):
                terms.append((term, None))
            elif match := re.fullmatch(r"in-party\(([^()]+)\)", term):
                if match[1] not in team:
                    return ()
                terms.append(("in-party", match[1]))
            elif match := re.fullmatch(r"(since|t)\s*>\s*(\d{1,4}(?:\.\d{1,3})?)", term):
                terms.append((match[1], float(match[2])))
            else:
                return ()
        branches.append(tuple(terms))
    return tuple(branches)


def evaluate_condition(action, snapshot, checks) -> str:
    """Return the first positive reason to withhold a new action, else ''.

    Pass a coach command or move name. Optional checks include party (slot to
    name), bgi_conditions from strategy_conditions(), low_hp (red indicator),
    t (combat seconds), since (seconds since this specific command). Unknown
    optional signals cannot permanently block an independent online plan.
    """
    checks = checks if isinstance(checks, Mapping) else {}
    command = action if isinstance(action, Mapping) else {"action": action}
    key = command.get("action")
    active = getattr(snapshot, "active_slot", None)
    if getattr(snapshot, "scene", None) != "combat" or active not in (1, 2, 3, 4):
        return "战斗画面待确认"
    slot = command.get("slot")
    if slot is not None and slot not in (1, 2, 3, 4):
        return "队伍位置无效"
    if key in ("起跳", "下落攻击") or command.get("phase") == "shield":
        if command.get("phase") != "shield" or checks.get("shield_state") != "present":
            return "核对盾条"
        if any(checks.get(k) for k in ("manual_override", "hp_drop", "dodging", "settling",
                                        "flight_controls", "buttons_dim")):
            return "核对破盾动作"
        if key in ("起跳", "下落攻击"):
            return "" if slot == active else "角色未上场"
    if key == "切人":
        if checks.get("flight_controls"):
            return "飞行中，暂不能切人"
        if slot == active:
            return "已在场上"
        return "切人冷却" if checks.get("switch_cd") else ""
    if slot is not None and slot != active:
        return "角色未上场"
    if key == "退出飞行":
        if (checks.get("flight_controls") is not True or checks.get("e_cd") is not False
                or snapshot.skill_ready is not True or checks.get("hp_drop")):
            return "核对飞行状态"
        return ""
    if key not in ("E", "长按E", "Q", "普攻", "重击"):
        return "动作未识别"

    def requirement(test, value):
        if test == "e-ready":
            if checks.get("e_cd"):
                return "战技冷却"
            return "" if snapshot.skill_ready is True else "战技未就绪"
        if test == "q-ready":
            if checks.get("q_cd"):
                return "爆发冷却"
            return "" if snapshot.burst_ready is True else "爆发未就绪"
        if test in ("low-hp", "!low-hp"):
            red = checks.get("low_hp")
            if isinstance(red, bool) and red != (test == "low-hp"):
                return "低血条件未满足"
        if test in ("since", "t"):
            elapsed = checks.get(test)
            if isinstance(elapsed, (int, float)) and elapsed <= value:
                return "触发时间未到"
        if test == "in-party" and value not in party.values():
            return "队伍条件未满足"
        # onfield is checked once by slot above.
        return ""

    party = checks.get("party", {})
    required = {"E": "e-ready", "长按E": "e-ready", "Q": "q-ready"}.get(key)
    if required:
        reason = requirement(required, None)
        if reason:
            return reason
    rules = checks.get("bgi_conditions")
    if not isinstance(rules, Mapping) or not isinstance(party, Mapping):
        return ""
    name = party.get(active)
    if not name or len(party) != 4 or not all(isinstance(n, str) for n in party.values()):
        return ""
    if rules.get("team") != sorted(party.values()):
        return ""
    first = ""
    for branch in rules.get("rules", {}).get(name, {}).get(key, ()):
        for test, value in branch:
            if test == required:
                continue
            reason = requirement(test, value)
            if reason:
                first = first or reason
                break
        else:
            return ""
    return first
