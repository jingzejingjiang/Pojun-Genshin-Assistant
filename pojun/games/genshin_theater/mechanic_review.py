"""Small, advisory checks on an existing rotation. Never generate or reorder actions."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from itertools import groupby

from .skill_catalog import CATALOG, _normal

RULES = CATALOG.with_name("mechanics.json")
_ALIASES = {"A": "普攻", "普通攻击": "普攻", "CA": "重击", "元素战技": "E",
            "元素爆发": "Q", "下落": "下落攻击"}


@lru_cache(maxsize=1)
def _inputs(catalog_time, rules_time):
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    config = json.loads(RULES.read_text(encoding="utf-8"))
    if config["sources"]["skills"] != "genshin-db " + catalog["version"]:
        return {}, {}, [], [], {}, {}
    names, elements = {}, {}
    for key, record in catalog["skills"].items():
        for name in [key, record["name"], *record.get("aliases", ())]:
            names[_normal(name)] = key
        elements[key] = record["element"]
    return names, elements, config["rules"], config.get("field_modes", []), config.get("resources", {}), catalog["skills"]


def resource_facts(roster):
    """Only reviewed resource notes. No account data, sources or invented current energy."""
    if not isinstance(roster, (tuple, list, dict, set, frozenset)):
        return {}
    try:
        names, _, _, _, resources, skills = _inputs(CATALOG.stat().st_mtime_ns, RULES.stat().st_mtime_ns)
        result = {}
        for n in roster:
            if not isinstance(n, str):
                continue
            actor = names.get(_normal(n))
            if actor not in resources:
                continue
            note = resources[actor].get("note", "")
            if not isinstance(note, str) or not re.fullmatch(r"[\u3400-\u9fffEQ。，“”、]{1,90}", note):
                continue
            # Use catalog names only; avoid echoing raw aliases or screen text.
            result[skills[actor]["name"]] = note
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def resource_constraints(roster):
    """Explain prerequisites in the same terms used by the execution validator."""
    try:
        names, _, _, _, resources, skills = _inputs(CATALOG.stat().st_mtime_ns, RULES.stat().st_mtime_ns)
    except (ValueError, OSError, KeyError, TypeError):
        return {}
    output = {role: mode["note"] for role, mode in sustained_modes(roster).items()}
    for role in roster:
        key = names.get(_normal(role))
        rule = resources.get(key,{})
        if rule.get("kind") != "ordered_state":
            continue
        actions = rule["actions"]
        statements = []
        for action, effects in actions.items():
            for state in effects.get("requires",[]):
                prepare = next((m for m,t in actions.items() if state in t.get("grant",[])),None)
                if not prepare:
                    continue
                prefix = [m for m,t in actions.items() if set(t.get("grant",[])) & set(actions[prepare].get("consume",[]))]
                reset = [m for m,t in actions.items() if state in t.get("reset",[])]
                order = "→".join([*prefix,prepare,action])
                statements.append("先后顺序"+order+"。其间禁止"+"、".join(reset)+"。输出完成后再评估消耗状态的动作。")
        if statements:
            output[skills[key]["name"]] = "".join(statements)
    return output


def field_skill_followups(roster):
    """E may become another attack during this field visit, not after a swap."""
    try:
        names, _, _, modes, _, _ = _inputs(CATALOG.stat().st_mtime_ns, RULES.stat().st_mtime_ns)
        allowed = {m["actor"] for m in modes if m.get("trigger") == "E" and "E" in m.get("attacks", ())}
        return {n for n in roster if names.get(_normal(n)) in allowed}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return set()


def _field_modes(roster):
    try:
        names, _, _, modes, _, _ = _inputs(CATALOG.stat().st_mtime_ns, RULES.stat().st_mtime_ns)
        by_actor = {m["actor"]: m for m in modes}
        return {n: by_actor[key] for n in roster if isinstance(n, str)
                and (key := names.get(_normal(n))) in by_actor}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def sustained_modes(roster):
    return {n: m for n, m in _field_modes(roster).items() if m.get("sustained")}


def flight_exit_actions(roster):
    """Use only explicit, reviewed exit inputs. Never infer from state names."""
    return {n: m["flight_exit"] for n, m in _field_modes(roster).items() if m.get("flight_exit") == "E"}


def field_requirements(roster):
    return {n: mode["trigger"]+"开启"+mode["state"]+"，离场前需兑现输出。"+mode.get("note","")
            for n, mode in _field_modes(roster).items() if mode.get("severity") != "hints"}


def _field_review(modes, steps):
    """Evaluate each separate field visit. Follow-up skills can themselves deal damage."""
    by_actor = {mode["actor"]: mode for mode in modes}
    for actor, visit in groupby(steps, key=lambda item: item[0]):
        mode = by_actor.get(actor)
        if not mode:
            continue
        sequence = list(visit)
        actions = [action for _, action, _ in sequence]
        trigger = mode["trigger"]
        if mode.get("sustained"):
            # The executor, not a blind second skill in a repeating hand, must
            # check that flight is still active before attempting to end it.
            attacks = mode["attacks"]
            if trigger not in actions:
                if any(a in (*attacks, "普攻", "长按E") for a in actions):
                    yield actor, "risks", f'本次站场未用{trigger}开启「{mode["state"]}」。' + mode["note"]
                continue
            after = sequence[actions.index(trigger)+1:]
            if any(a in (mode.get("flight_exit"), "长按E") for _, a, _ in after):
                yield actor, "risks", "不可在循环中固定插入退出动作，由执行器确认实际状态。"
            if not any(a in attacks and duration and duration > 0 for _, a, duration in after):
                yield actor, "risks", f'{trigger}后本次站场缺少持续{"、".join(attacks)}@秒数。' + mode["note"]
            continue
        if trigger not in actions:
            continue
        after = actions[actions.index(trigger)+1:]
        if any(action in mode["attacks"] for action in after):
            continue
        labels = dict.fromkeys("再次E" if a in ("E", "长按E") and trigger == "E"
                               else "E" if a == "长按E" else a for a in mode["attacks"])
        attacks = "、".join(labels)
        message = f'{trigger}开启「{mode["state"]}」，离场前未安排{attacks}，站场输出未兑现。'
        yield actor, mode.get("severity", "risks"), message + mode.get("note", "")


def _parse(keys, names, members):
    steps = []
    for item in keys:
        parts = item.rsplit(None, 1) if isinstance(item, str) else []
        if len(parts) != 2:
            return []
        name = _normal(parts[0])
        actor = names.get(name, name)
        if actor not in members:
            return []
        taps = re.fullmatch(r"普攻x([1-9]|10)", parts[1])
        if taps:
            # As in the execution parser, zero means a discrete tap, never a timed attack.
            steps.extend([(actor, "普攻", 0.0)] * int(taps[1]))
            continue
        action, _, suffix = parts[1].upper().partition("@")
        action = _ALIASES.get(action, action.replace("+", ""))
        if action not in ("E", "Q", "EQ", "QE", "长按E", "普攻", "重击", "下落攻击"):
            return []
        if suffix and not re.fullmatch(r"(?:\d*\.)?\d+(?:~(?:\d*\.)?\d+)?", suffix):
            return []
        duration = float(suffix.split("~")[0]) if suffix else None
        for key in (action if action in ("EQ", "QE") else [action]):
            steps.append((actor, key, duration))
    return steps


def on_hit_windows(team, steps):
    """Bind only explicitly planned taps to reviewed, team-dependent on-hit skills."""
    try:
        names, elements, rules, _, resources, _ = _inputs(CATALOG.stat().st_mtime_ns, RULES.stat().st_mtime_ns)
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    members = {names.get(_normal(name)) for name in team}
    windows = {}
    for i,(name,move,_) in enumerate(steps):
        actor = names.get(_normal(name))
        if move!="E" or resources.get(actor,{}).get("kind")!="on_hit":
            continue
        for rule in rules:
            hits, frame = rule.get("min_hits"), rule.get("hit_frame")
            if (rule["actor"]!=actor or rule["trigger"]!=move or not hits or not frame
                    or "普攻" not in rule.get("requires",()) or i+hits>=len(steps)):
                continue
            if _inspect(rule,members,elements,[(actor,move,0)]) is None:
                continue
            if all(a==name and k=="普攻" and not seconds for a,k,seconds in steps[i+1:i+1+hits]):
                windows[i] = (hits,frame*1000/60)
    return windows


def _inspect(rule, members, elements, steps):
    actor = rule["actor"]
    if actor not in members:
        return None
    if "elements" in rule:
        allies = [elements.get(k) for k in members if k != actor]
        count = sum(e in rule["elements"] for e in allies if e)
        if count < rule.get("min_allies", 0):
            return None
        if "max_allies" in rule and (len(allies) != 3 or not all(allies) or count > rule["max_allies"]):
            return None
    triggers = rule["trigger"].split("|")
    timing_hint = None
    for index, (name, action, _) in enumerate(steps):
        if name != actor or action not in triggers:
            continue
        if "consecutive" in rule:
            run = steps[index:index+rule["consecutive"]]
            if len(run) != rule["consecutive"] or any(n != actor or k not in triggers for n, k, _ in run):
                continue
        scope = rule.get("scope")
        if not scope:
            return "hints", rule["message"]
        if scope == "team":
            window = steps
        elif scope == "actor":
            window = [step for step in steps if step[0] == actor]
        else:
            window = []
            for step in steps[index+1:]:
                if step[0] != actor:
                    break
                window.append(step)
        matches = [step for step in window if step[1] in rule["requires"]]
        if not matches:
            return rule.get("severity", "hints"), rule["message"]
        if scope == "team" and not any(s[1] in rule["requires"] for s in steps[index+1:]):
            return "hints", f"协同触发动作只在{action}之前，首轮需核对开启后的触发机会。"
        if rule.get("min_hits") and all(s[1] == "普攻" and s[2] == 0 for s in matches):
            if len(matches) < rule["min_hits"]:
                return "risks", f'仅安排{len(matches)}次普攻，常规条件需要至少{rule["min_hits"]}次有效命中。'
            # Counted inputs have no reliable duration. Recheck every later visit.
            continue
        if ("hit_frame" in rule and all(s[1] == "普攻" and s[2] for s in matches)
                and sum(s[2] for s in matches) * 60 < rule["hit_frame"]):
            timing_hint = "hints", rule["timing"]
        # Do not let a valid first visit waive the requirements of later visits.
        if scope != "field":
            break
    return timing_hint


def _ordered_resource_risks(resources, steps):
    """Follow each actor across swaps. Validate only moves spending a prepared state."""
    states = {}
    for actor, action, _ in steps:
        resource = resources.get(actor, {})
        if resource.get("kind") != "ordered_state":
            continue
        transition = resource["actions"].get(action)
        if not transition:
            continue
        # A lone trigger attack could use an initial state or drive an ally.
        # Once a setup or reset is explicit, review the proposed sequence.
        if transition.get("reset") or (transition.get("grant") and not transition.get("consume")):
            states.setdefault(actor, set())
        if actor not in states:
            continue
        state = states[actor]
        required = transition.get("requires", ())
        if required and not state.issuperset(required):
            missing = "、".join(s for s in required if s not in state)
            yield actor, f"{action}前缺少{missing}的有效获取步骤。" + resource["note"]
            continue
        state.difference_update(transition.get("reset", ()))
        consumed = transition.get("consume", ())
        if state.issuperset(consumed):
            state.difference_update(consumed)
            state.update(transition.get("grant", ()))


def _resource_hints(resources, skills, steps, modes):
    """Check timing risks only. Initial charge, particle travel, hits and funnel intent are unknown."""
    for actor, visit in groupby(steps, key=lambda step:step[0]):
        moves = [a for _,a,_ in visit]
        if (sum(a in ("E","长按E") for a in moves) < 2
                or any(m["actor"]==actor and "E" in m["attacks"] for m in modes)):
            continue
        spec = skills.get(actor,{}).get("E",{})
        if any(re.search(r"初始[2-9]次", t) for t in spec.get("terms",[])):
            continue
        cooldown = spec.get("seconds",{}).get("冷却时间")
        if cooldown:
            yield actor, f"同次站场多次E，基础冷却{cooldown}，需确认重置或额外次数，未就绪不应空等。"
    for i, (actor, action, _) in enumerate(steps):
        if action != "Q":
            continue
        resource = resources.get(actor, {})
        if resource.get("kind") == "skill_particles":
            skills_used = [j for j, (n, a, _) in enumerate(steps)
                           if n == actor and a in ("E", "长按E")]
            if not skills_used:
                yield actor, "本轮开Q未安排战技产球，核对外部回能和下一轮充能。"
            for j in skills_used:
                if j > i and steps[(j + 1) % len(steps)][0] != actor:
                    yield actor, "Q后战技紧接换人，微粒可能由下一人接取。核对是自充还是转给队友。"
                    break
        elif resource.get("kind") == "alternative_burst" and resource.get("setup_term"):
            term = resource["setup_term"]
            before = steps[:i]
            has_setup = any(a == "普攻" or (a in ("E", "长按E")
                            and term in skills.get(n, {}).get("E", {}).get("terms", []))
                            for n, a, _ in before)
            if not has_setup:
                yield actor, "Q前未见明确的资源积累动作，核对起始资源和实际就绪。" + resource["note"]


def review_rotation(team: list[str], keys: list[str]) -> dict[str, list[str]]:
    """Report missing triggers as risks and conditional caveats as hints. No simulation."""
    if not isinstance(team, (list, tuple)) or not isinstance(keys, (list, tuple)) or len(keys) > 64:
        return {}
    try:
        names, elements, rules, modes, resources, skills = _inputs(CATALOG.stat().st_mtime_ns, RULES.stat().st_mtime_ns)
        members = {names.get(_normal(n), _normal(n)): n for n in team if isinstance(n, str) and n.strip()}
        if len(members) != len(team):
            return {}
        steps = _parse(keys, names, members)
        if not steps:
            return {}
        review = {}
        for actor, message in _ordered_resource_risks(resources, steps):
            review.setdefault("risks", []).append(members[actor] + "：" + message)
        for actor, kind, message in _field_review(modes, steps):
            review.setdefault(kind, []).append(members[actor] + "：" + message)
        for rule in rules:
            result = _inspect(rule, members, elements, steps)
            if result:
                kind, message = result
                review.setdefault(kind, []).append(members[rule["actor"]] + "：" + message)
        for actor, message in _resource_hints(resources, skills, steps, modes):
            review.setdefault("hints", []).append(members[actor] + "：" + message)
        return {kind: list(dict.fromkeys(messages))[:4] for kind, messages in review.items()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}
