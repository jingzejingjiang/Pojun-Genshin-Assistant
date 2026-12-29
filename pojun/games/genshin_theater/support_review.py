"""Cross-check model support claims. Warnings never synthesize moves or teams."""
import re


ELEMENT_ZH = dict(Pyro="火", Hydro="水", Electro="雷", Cryo="冰", Anemo="风", Geo="岩", Dendro="草")


def permanent_aura(row):
    """Only explicit innate aura evidence counts. Immunity alone proves nothing."""
    aura = row.get("element_aura")
    if not aura:
        match = re.search(r"常驻([水火风雷岩冰草])元素附着", str(row.get("fact") or ""))
        aura = match[1] if match else None
    return next((e for e, label in ELEMENT_ZH.items() if aura in (e, label)), None)


def limits(context, skills, elements):
    result = {}
    own = [n for n, row in skills.items() if re.search(
        r"只接受自身.{0,4}治疗|无法接受(?:其他角色|队友).{0,4}治疗", row.get("mechanics") or "")]
    if own:
        result["self_heal_only"] = own
    enemies = context.get("enemies")
    if not isinstance(enemies, (list, tuple)) or not enemies or not all(
            isinstance(n, str) and n.strip() for n in enemies):
        return result
    hazards = context.get("enemy_hazards") or {}
    if not hazards.get("shield"):
        result["shield_unconfirmed"] = True
    for key in ("immune", "permanent_aura"):
        for element, targets in (hazards.get(key) or {}).items():
            actors = [n for n, e in elements.items() if e == element]
            if actors and set(enemies).issubset(targets):
                result.setdefault(key + "_all", {})[element] = actors
    return result


# Claimed benefits, not inferred skill effects. Damage and attachment by themselves
# cannot justify repeated slots against targets immune to the same element.
_HEAL = "治疗|回血|续航|奶"
_BENEFITS = ("减伤|抗打断|抗扰", "护盾|套盾|开盾", "减抗|降抗", "增伤|增攻|加攻|加伤|增益",
             "充能|回能|产球", "聚怪|牵引", "控制|冻结", _HEAL, "破盾")
_PASSIVE = re.compile("待命|备选|备用|不切|不上场|无需出场|凑队|共鸣|被动|不依赖|不靠|不提供")


def _issues(team, plan, constraints, standby=(), guide=()):
    """Ground each benefit in its named owner. Preserve valid standby and mixed waves."""
    plan = plan if isinstance(plan, dict) else {}
    primary = plan.get("primary")
    self_only = primary in constraints.get("self_heal_only", ())
    claims = {name: [] for name in team}
    for text in (plan.get("reason"), plan.get("strategy"), *guide):
        if not isinstance(text, str):
            continue
        for clause in re.split(r"[,，。；;、\n]", text):
            # Keep distinct actors' roles separate even for terse unpunctuated text.
            for name in team:
                if name not in clause:
                    continue
                tail = clause.split(name, 1)[1]
                for other in team:
                    if other != name:
                        tail = tail.split(other, 1)[0]
                if tail and not _PASSIVE.search(tail):
                    claims[name].append(tail)
    roles = {name: " ".join(parts) for name, parts in claims.items()}
    if constraints.get("shield_unconfirmed") and any(
            re.search("破.{0,2}盾", role) and not re.search("后续|下幕|预留|留给|保留|无需|不用", role)
            for parts in claims.values() for role in parts):
        yield "shield", "本幕未确认护盾，破盾收益待核"
    for name in team:
        if name in standby and re.search(r"协同|挂[火水雷冰草]|后台|上场|输出|[EQ]|" + "|".join(_BENEFITS), roles[name]):
            yield "standby", f"{name}本轮待命，未执行分工"
    for element, actors in constraints.get("permanent_aura_all", {}).items():
        label = ELEMENT_ZH.get(element, element)
        for name in team:
            if name not in actors or name in standby:
                continue
            if re.search(f"挂{label}|{label}附着|补{label}", roles[name]):
                yield "aura", f"敌人常驻{label}，核对{name}重复附着"
            elif (name in constraints.get("immune_all", {}).get(element, ())
                  and not any(re.search(pattern, roles[name]) for pattern in _BENEFITS)):
                yield "aura", f"常驻{label}且{label}免·{name}需有额外收益"
    for element, actors in constraints.get("immune_all", {}).items():
        affected = [n for n in team if n in actors]
        if len(affected) < 2:
            continue
        benefits = {n: {b for b in _BENEFITS if re.search(b, roles[n])} for n in affected}
        if self_only:
            for values in benefits.values():
                values.discard(_HEAL)
        for name, values in benefits.items():
            if not values or any(values == previous and len(values) == 1
                                 for other, previous in benefits.items() if other != name):
                yield "stacked", f"{ELEMENT_ZH.get(element,element)}免·{name}独立辅助收益待核"
    if self_only and any(n != primary and re.search("治疗|回血|奶", roles[n]) for n in team):
        yield "healing", f"{primary}战斗中仅能自疗"


def warnings(team, plan, constraints, standby=(), guide=()):
    return tuple(note for _, note in _issues(team, plan, constraints, standby, guide))


def review_team(team, plan, names, constraints):
    """Only hold automatic selection if an independent replacement is available."""
    immune = constraints.get("immune_all", {})
    issues = list(_issues(team, plan, constraints))
    alternatives = set(names).difference(team, *immune.values())
    # If every eligible character must play, the warning cannot change the pick.
    spare = set(names).difference(team)
    hold = next((note for code, note in issues if
                 (code == "stacked" and alternatives) or (code in {"shield", "aura"} and spare)), "")
    return [note for _, note in issues], hold
