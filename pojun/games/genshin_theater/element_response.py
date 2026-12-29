"""Only redirect to a verified visit already present in the online hand."""
from .sim_target import _sources, _TYPES, _read, _stamp
from .skill_catalog import CATALOG


def counters(enemies, party):
    if not isinstance(enemies, (tuple, list)) or not enemies or not all(isinstance(s,str) and s for s in enemies):
        return {}
    local, _ = _sources()
    records = [local.get(n, {}) for n in enemies]
    # Mixed waves cannot bind an anonymous overhead bar to a specific opponent.
    if any(rec != records[0] for rec in records):
        return {}
    record = records[0]
    shield = record.get("shield")
    choices = record.get("shield_counters")
    if not isinstance(shield, str) or shield not in _TYPES or not isinstance(choices, list):
        return {}
    elements = {_TYPES[e] for e in choices if isinstance(e,str) and e in _TYPES}
    skills = _read(CATALOG, _stamp(CATALOG)).get("skills", {})
    if not isinstance(skills, dict):
        return {}
    available = {s.get("name") for s in skills.values() if isinstance(s, dict) and s.get("element") in elements}
    return {_TYPES[shield]: tuple(n for n in party if n in available)}


def ready_visit(plan, cursor, actors, slots, active, skill, burst, optional, cooldowns, blocked, now):
    if plan[cursor][0] in actors:
        return None
    # Never skip a prerequisite within a visit, synthesize an attack, or
    # spend a conditional burst outside the planned window.
    for offset in range(1, len(plan)):
        i = (cursor + offset) % len(plan)
        name, move, _ = plan[i]
        if name not in actors or (i and plan[i-1][0] == name):
            continue
        if move not in ("E", "长按E", "Q") or (move == "Q" and name in optional):
            continue
        key = name, move[-1]
        if max(cooldowns.get(key, 0), blocked.get(key, 0)) > now:
            continue
        if slots[name] in (burst if move == "Q" else skill):
            return i
    return None
