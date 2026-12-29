"""Bind explicit per-actor burst grants to an existing online rotation."""
from __future__ import annotations

import re

from .mechanic_review import CATALOG, RULES, _inputs, _normal
from .strategy_guides import burst_stances


_REQUIRED = {"must", "buff"}
_OPTIONAL = {"damage", "heal", "resource", "finish"}
_LIMITS = {"hp": 100, "enemy": 100, "left": 30}


def _rule(raw):
    if not isinstance(raw, dict) or set(raw).difference(_LIMITS, {"mode"}):
        raise ValueError("模型Q授权字段无效")
    mode = raw.get("mode")
    if not isinstance(mode, str) or mode not in _REQUIRED | _OPTIONAL:
        raise ValueError("模型Q授权类型无效")
    for field, limit in _LIMITS.items():
        if field in raw and (type(raw[field]) is not int or not 1 <= raw[field] <= limit):
            raise ValueError("模型Q授权阈值无效")
    if ((mode in _REQUIRED and len(raw) != 1)
            or (mode == "heal" and "hp" not in raw)
            or (mode == "resource" and not {"hp", "left"}.intersection(raw))
            or (mode == "finish" and not {"enemy", "left"}.intersection(raw))):
        raise ValueError("模型Q授权条件与用途不符")
    return dict(raw)


def _actions(team, keys):
    if (not isinstance(team, (list, tuple, set, frozenset)) or len(team) != 4
            or not all(isinstance(n, str) and n.strip() for n in team) or len(set(team)) != 4
            or not isinstance(keys, (list, tuple)) or not 1 <= len(keys) <= 64):
        raise ValueError("模型Q授权需已确认四人手法")
    steps = []
    for i, key in enumerate(keys):
        pair = key.rsplit(None, 1) if isinstance(key, str) else ()
        if len(pair) != 2 or pair[0] not in team:
            raise ValueError("模型Q授权与角色不符")
        name, action = pair
        if action == "待命":
            continue
        action = action.upper()
        if action in ("E+Q", "Q+E"):
            action = action.replace("+", "")
        action = {"元素战技":"E", "元素爆发":"Q", "CA":"重击", "A":"普攻", "普通攻击":"普攻"}.get(action, action)
        if not re.fullmatch(r"E|Q|EQ|QE|普攻x(?:[1-9]|10)|(?:普攻|重击|长按E)(?:@(?:\d*\.)?\d+(?:~(?:\d*\.)?\d+)?)?", action, re.I):
            raise ValueError("模型Q授权动作格式无效")
        for move in (action if action in ("EQ", "QE") else [action]):
            steps.append((name, move, i))
    return steps


def _optional_safe(name, mode, previous):
    if "~" in previous:
        raise ValueError("模型可选Q不能作为弹性普攻的接续条件")
    try:
        names, _, _, modes, resources, _ = _inputs(CATALOG.stat().st_mtime_ns, RULES.stat().st_mtime_ns)
        actor = names.get(_normal(name))
        state = resources.get(actor, {})
        if (not names or name in burst_stances([name])
                or any(m["actor"] == actor and m["trigger"] == "Q" for m in modes)):
            raise ValueError("模型不能把形态启动Q设为可选")
        if state.get("kind") == "alternative_burst":
            raise ValueError("模型特殊资源Q须显式规划")
        if state.get("actions", {}).get("Q", {}).get("reset"):
            if mode != "resource" or not previous.startswith(("普攻", "重击")):
                raise ValueError("模型重置状态的Q须明确排在攻击后并声明资源条件")
    except (KeyError, TypeError, OSError, AttributeError) as exc:
        raise ValueError("模型可选Q缺少可核实的机制数据") from exc


def _bind(team, keys, raw, burst_if, *, compile_missing):
    if raw is None or (isinstance(raw, dict) and not raw):
        return {}, {}
    if not isinstance(raw, dict):
        raise ValueError("模型q_policy须为角色授权对象")
    steps = _actions(team, keys)
    grants, additions = {}, {}
    for name, value in raw.items():
        grant = _rule(value)
        mode = grant["mode"]
        positions = [i for i, (n, _, _) in enumerate(steps) if n == name]
        if not positions or any(k == f"{name} 待命" for k in keys):
            raise ValueError("模型不可给待命或队外角色授权Q")
        end = positions[-1]
        if burst_if is not None and steps[-1][0] == name:
            raise ValueError("模型同一角色不能混用burst_if和q_policy")
        casts = [i for i in positions if steps[i][1] == "Q"]
        if len(casts) > 1 or (not casts and (not compile_missing or mode in _REQUIRED or mode == "resource")):
            raise ValueError("模型Q授权须对应一个显式Q")
        if mode in _OPTIONAL:
            if mode != "resource" and (end - positions[0] + 1 != len(positions)
                    or steps[end][2] - steps[positions[0]][2] + 1 != len({steps[i][2] for i in positions})):
                raise ValueError("模型可选Q不能跨站场片段授权")
            before = end - int(bool(casts))
            if (casts and casts[0] != end) or before < 0 or steps[before][0] != name:
                raise ValueError("模型可选Q须在同角色动作后、站场末尾")
            previous = steps[before][1]
            _optional_safe(name, mode, previous)
            if not casts:
                additions[steps[end][2]] = name + " Q"
        grants[name] = grant
    return grants, additions


def validate(team, keys, raw, burst_if=None):
    """Validate a materialized hand again without ever appending or reordering keys."""
    return _bind(team, keys, raw, burst_if, compile_missing=False)[0]


def compile_actions(team, keys, raw, burst_if=None):
    """Only the initial model reply may authorize one missing end-of-visit cast."""
    if raw is None:
        raise ValueError("模型q_policy不能为null")
    grants, additions = _bind(team, keys, raw, burst_if, compile_missing=True)
    actions = []
    for i, key in enumerate(keys):
        actions.append(key)
        if i in additions:
            actions.append(additions[i])
    if len(actions) > 16:
        raise ValueError("模型Q授权后超出动作数量")
    return actions, grants
