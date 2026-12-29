"""Read-only checks of a proposed hand. No simulated casts or guessed tap times."""
import re
from itertools import groupby

from .mechanic_review import CATALOG, RULES, _inputs, _normal, _parse
from .strategy_guides import _load


def scheduled_bursts(keys):
    return {name for name, action in (s.rsplit(None, 1) for s in keys) if action in ("Q", "QE", "EQ")}


def hold_reasons(raw, keys, team):
    """A model's reason is metadata, never executable or a substitute for Q."""
    if not isinstance(raw, dict):
        return {}
    cast = scheduled_bursts(keys)
    return {name: reason.strip() for name in team
            if name not in cast and isinstance(reason := raw.get(name), str)
            and re.fullmatch(r"[\u3400-\u9fffEQ0-9、，。%]{2,24}", reason.strip())
            and not re.search(r"\d{6,}|未亮|没亮|未就绪|冷却中|未充满|能量不足|充能不足|缺能|能量不够", reason)
            and not re.fullmatch(r"Q?(?:不放|不开|不用|保留|跳过|待命|待定|看情况|未安排|无理由|不需要)Q?[。]?", reason.strip())}


def _claimed_bonus(name, plan):
    return any(re.search(re.escape(name) + r"(?:开?Q|爆发|提供|负责|给队友|后台|E后Q)*(?:加攻|增攻|增伤|加伤|增益)", line)
               for line in (plan.get("reason"), plan.get("strategy")) if isinstance(line, str))


def _bonus_window(name, profile, guide, plan):
    buff = guide.get("buff", {})
    if buff.get("trigger") == "Q":
        return buff["seconds"]
    # A talent's ATK term alone can just be a damage multiplier. Require the
    # plan to claim a buff and the skill to describe off-field ATK interaction.
    q = profile.get("Q", {})
    if _claimed_bonus(name, plan) and {"后台", "攻击力"} <= set(q.get("terms", ())):
        duration = re.fullmatch(r"(\d+(?:\.\d+)?)秒", q.get("seconds", {}).get("持续时间", ""))
        if duration:
            return float(duration[1])


def focus(team, plan):
    """Bind declared roles to known talent windows before the first request."""
    if not isinstance(plan, dict) or plan.get("primary") not in team:
        return {}
    try:
        names, _, _, modes, _, profiles = _inputs(CATALOG.stat().st_mtime_ns, RULES.stat().st_mtime_ns)
        _, guides, _ = _load()
        sustained = {m["actor"] for m in modes if m.get("sustained")}
        primary = plan["primary"]
        result = {}
        for name in team:
            actor = names.get(_normal(name))
            if not actor:
                continue
            if name == primary:
                if actor in sustained:
                    result[name] = "保连续蓄力窗口，核对收尾Q与留Q代价"
                continue
            if not _claimed_bonus(name, plan):
                continue
            seconds = _bonus_window(name, profiles[actor], guides.get(name, {}), plan)
            if seconds:
                result[name] = f"Q标称{seconds:g}秒，增益要覆盖{primary}，核对启动条件"
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def _notes(team, keys, plan):
    names, _, _, modes, _, profiles = _inputs(CATALOG.stat().st_mtime_ns, RULES.stat().st_mtime_ns)
    _, guides, _ = _load()
    members = {names.get(_normal(n), _normal(n)): n for n in team}
    steps = _parse([s for s in keys if not s.endswith(" 待命")], names, members)
    if not steps:
        return
    primary = plan.get("primary")
    visits = [(members[actor], list(group)) for actor, group in groupby(steps, key=lambda s:s[0])]
    active = {actor for actor, _ in visits}
    cast = {members[n] for n, action, _ in steps if action == "Q"}
    holds = getattr(keys, "q_hold", {})
    bonus_windows = {}
    for actor, name in members.items():
        if name not in active:
            continue
        window = _bonus_window(name, profiles.get(actor, {}), guides.get(name, {}), plan)
        if window and name in cast:
            bonus_windows[name] = window
        if name not in cast and window and _claimed_bonus(name, plan):
            yield f"{name}未排Q，不能计入Q增益"

    attacks = {i:[(a, duration) for _, a, duration in group if a in ("普攻", "重击")]
               for i, (_, group) in enumerate(visits)}
    output = [i for i, (name, _) in enumerate(visits) if name == primary and attacks[i]]
    if len(output) > 1:
        yield f"{primary}输出被切人拆成{len(output)}段"
    if output:
        index = output[0]
        actor = names.get(_normal(primary))
        stance = guides.get(primary, {}).get("stance", {})
        sustained = any(mode["actor"] == actor and mode.get("sustained") for mode in modes)
        first = attacks[index]
        # Tap counts are not seconds. Only compare fully timed strings.
        span = sum(duration for _, duration in first) if all(duration for _, duration in first) else None
        if span and stance and span < stance["seconds"] / 2:
            yield f'{primary}攻击仅{span:g}秒，核对{stance["seconds"]}秒输出期'
        for i, (source, group) in enumerate(visits[:index]):
            if source not in bonus_windows or not any(a == "Q" for _, a, _ in group):
                continue
            for j in range(i + 1, index):
                other = visits[j][0]
                # Distinguish a second carry returning for an attack chain from
                # one support visit with required trigger taps or a setup E.
                if other == primary or len(attacks[j]) < 2 or not any(n == other for n,_ in visits[:i]):
                    continue
                yield f"{other}回场连击占用{source}Q增益，核对{primary}站场"
                if sustained and span and span < bonus_windows[source] / 2:
                    yield f"{primary}蓄力{span:g}秒，不足{source}Q标称时长一半"

    if hasattr(keys, "q_hold"):
        unexplained = [name for name in team if name in active - cast and name not in holds
                       and names.get(_normal(name)) in profiles]
        if unexplained:
            yield "未说明留Q原因：" + "、".join(unexplained)


def warnings(team, keys, plan):
    try:
        return tuple(dict.fromkeys(_notes(team, keys, plan if isinstance(plan, dict) else {})))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return ()
