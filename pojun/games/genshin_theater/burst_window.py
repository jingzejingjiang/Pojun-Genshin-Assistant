"""Live gates for model-authorized, end-of-visit bursts."""
from math import isfinite


def optional(spec):
    return bool(spec and spec["mode"] in ("damage", "heal", "resource", "finish"))


def label(spec):
    purpose = {"must":"关键", "buff":"增益", "damage":"补伤", "heal":"治疗",
               "resource":"资源", "finish":"收尾"}[spec["mode"]]
    limits = [f"{text}≤{spec[k]}{unit}" for k, text, unit in (
        ("hp", "血", "%"), ("enemy", "敌血", "%"), ("left", "剩", "秒")) if k in spec]
    return purpose + ("·" + "或".join(limits) if limits else "·就绪才放" if optional(spec) else "")


def decision(spec, checks, remaining, *, armed, ready, manual):
    if not armed:
        return "未完成本次站场动作"
    if manual:
        return "玩家已按Q"
    if not ready or checks.get("q_cd") is not False:
        return "未确认就绪"
    readings = {"hp": checks.get("stable_hp"), "enemy": checks.get("target_hp"), "left": remaining}
    constraints = [k for k in readings if k in spec]
    if constraints and not any(type(readings[k]) in (int, float) and isfinite(readings[k])
                               and 0 < readings[k] <= spec[k] for k in constraints):
        return "未满足条件"
    return ""
