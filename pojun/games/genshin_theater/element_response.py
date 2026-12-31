"""Only redirect to a verified visit already present in the online hand."""
from .sim_target import _sources, _TYPES, _read, _stamp
from .skill_catalog import CATALOG


def target_event(enemies, party):
    if not isinstance(enemies, (list, tuple)) or not enemies or not all(isinstance(n, str) for n in enemies):
        return {}
    if len(set(enemies)) != 1:
        return {}
    rec = _sources()[0].get(enemies[0], {})
    event = rec.get("target_event") or {}
    if not isinstance(event, dict) or not event.get("label") or not event.get("cue"):
        return {"cue":rec["battle_tip"]} if rec.get("battle_tip") else {}
    element = _TYPES.get(event.get("element"))
    if not element:
        return dict(event, actors=()) if "element" not in event else {}
    skills = _read(CATALOG, _stamp(CATALOG)).get("skills", {})
    eligible = {s.get("name") for s in skills.values() if isinstance(s,dict) and s.get("element")==element}
    return dict(event, actors=tuple(n for n in party if n in eligible))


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


def ready_visit(plan, cursor, actors, slots, active, skill, burst, optional, cooldowns, blocked, now,
                timers=None):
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
        # The off-field E button isn't on the sidebar. Only revisit a measured
        # timer after expiry. On-field dispatch still needs the normal HUD gate.
        if (move != "Q" and slots[name] != active and key in cooldowns and timers
                and key in timers and now-timers[key] >= 1000):
            return i
    return None


def counter_tip(bar, actors, names, active, snapshot, *, allow_burst=True):
    if not bar or not actors:
        return ""
    actor = next((n for n in actors if names[active-1] == n), actors[0])
    slot = names.index(actor)+1
    cue = f"{bar['element']}盾 · {slot}号{actor}"
    if active != slot:
        return cue + "可破盾"
    if snapshot.skill_ready is True:
        return cue + " E"
    if allow_burst and snapshot.burst_ready is True:
        return cue + " Q可补附着"
    # Assistance only. Aimed shots still require manual targeting.
    units = _read(CATALOG, _stamp(CATALOG)).get("skills", {})
    weapon = next((s.get("weapon") for s in units.values() if isinstance(s,dict)
                   and s.get("name") == actor), None)
    return cue + {"弓":" 可手动满蓄力瞄射", "法器":" 可普攻补附着"}.get(weapon, " 关注技能冷却")
