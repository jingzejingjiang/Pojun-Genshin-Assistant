"""Sustained rotation diagnostics for the pinned CLI. Inputs come from rotation_sim."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import subprocess
import tempfile
import time

from . import rotation_sim as sim

WAIT_FLAGS = frozenset(("insufficient_energy", "insufficient_stamina", "swap_cd",
                        "skill_cd", "dash_cd", "burst_cd"))
_END = "TV_CYCLE_END"
_STALL = re.compile(r"could not execute (skill|burst|charge|attack|swap); action not ready")


def _script(source, duration, count):
    """Repeat the validated body without reinitializing buffs, energy or cooldowns."""
    setup, active, body = source.partition("\nactive ")
    actor, _, steps = body.partition("\n")
    if not active or not steps.endswith("wait(6000);\n"):
        raise sim.Unavailable("没有完整的循环边界")
    options, _, roster = setup.partition("\n")
    options, n = re.subn(r"^options iteration=\d+ duration=\d+ ",
                         f"options iteration={count} duration={duration} ", options)
    if n != 1:
        raise sim.Unavailable("模拟配置不完整")
    actions = steps.removesuffix("wait(6000);\n")
    # print records a trace event at the queue boundary without delaying the next action.
    return f'{options}\n{roster}{active}{actor}\nwhile 1 {{\n{actions}print("{_END}");\n}}\n'


def _sample(logs, names, duration):
    """A single trace can locate a stall, not assign its cause across all iterations."""
    ends, stalled = [], Counter()
    for event in logs:
        frame = event["frame"]
        if not 0 <= frame < duration * 60:
            continue
        if event["event"] == "user" and event["msg"] == _END:
            ends.append(frame)
        elif len(ends) == 1 and event["event"] == "sim":
            m = _STALL.fullmatch(event["msg"])
            idx = event["char_index"]
            if m and 0 <= idx < len(names):
                stalled[names[idx] + "." + m[1]] += 1
    return dict(sample_cycles=len(ends),
                sample_first_end_s=round(ends[0]/60, 2) if ends else None,
                sample_second_end_s=round(ends[1]/60, 2) if len(ends) >= 2 else None,
                sample_second_stalls_s={k: round(v/60, 2) for k, v in stalled.items()})


def _report(obj, logs, required, approximate, duration, count):
    stats = obj["statistics"]
    if (obj["sim_version"] != sim._COMMIT or stats["iterations"] != count
            or set(stats["warnings"]) - WAIT_FLAGS
            or any(stats["duration"][k] != duration for k in ("min", "max"))):
        raise sim.Unavailable("多轮结果未通过校验")
    names = [row["name"] for row in obj["character_details"]]
    if len(names) != 4 or len(stats["character_actions"]) != 4 or len(stats["failed_actions"]) != 4:
        raise sim.Unavailable("多轮角色数据不完整")
    sample = _sample(logs, names, duration)
    # E/Q each represent one queued action. A timed attack may expand into many
    # hits, so hit counts cannot establish how many rotations were executed.
    casts = {name: row["sources"] for name, row in zip(names, stats["character_actions"])}
    minimum = min((int(casts[name].get(verb, {}).get("min", 0)) // needed
                   for (name, verb), needed in required.items() if verb in ("skill", "burst")), default=0)
    if minimum < 1 or not sample["sample_cycles"]:
        raise sim.Unavailable("限时内首轮未打完")
    waits = {}
    for name, failed in zip(names, stats["failed_actions"]):
        reasons = {k: round(sim._number(v["mean"], 0, duration + 1), 2)
                   for k, v in failed.items() if k in WAIT_FLAGS and v["mean"] > .01}
        if reasons:
            waits[name] = reasons
    second = minimum >= 2 and sample["sample_cycles"] >= 2
    dps = stats["dps"]
    return dict(status="ok", window_s=duration, iterations=count,
                dps=round(sim._number(dps["mean"], 0, 1e9)),
                sd=round(sim._number(dps["sd"], 0, 1e9), 2),
                approximate=approximate, rankable=second and not approximate,
                min_cast_cycles=minimum, second_cycle=second, waits=waits, **sample)


def run_cycles(cfg, compiled, deadline, context, target=None):
    """Called after the parent's executable verification. Share its absolute deadline."""
    try:
        from .sim_target import adjust_damage, resolve_target
        source, required, approximate = compiled
        if target is None:
            target = resolve_target(context, cfg)
        star = context.get("star_seconds")
        duration = sim._number(cfg.get("cycle_window_s", 60) if star is None else star, 10, 180, True)
        count = sim._number(cfg.get("cycle_iterations", 16), 2, 128, True)
        script = _script(source, duration, count)
        if deadline <= time.monotonic():
            raise sim.Unavailable("多轮模拟超时")
        root = sim._RUNS / "cycles"
        root.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(dir=root, prefix="run-"))
        (folder / "input.txt").write_text(script, encoding="ascii")
        result = subprocess.run([str(sim._EXE), "-nb", "-c", "input.txt", "-out", "stats",
                                 "-sample", "trace", "-gz"], cwd=folder, shell=False,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                timeout=max(.001, deadline - time.monotonic()))
        if result.returncode:
            raise sim.Unavailable("模拟器不支持该循环")
        obj = sim._result(folder, "stats")
        logs = sim._result(folder, "trace")["logs"]
        report = _report(obj, logs, required, approximate, duration, count)
        report["window_source"] = "star_seconds" if star is not None else "reference"
        adjust_damage(report, obj["statistics"], target)
        if deadline <= time.monotonic():
            raise sim.Unavailable("多轮模拟超时")
        return report
    except sim.Unavailable as exc:
        return {"status": "unavailable", "reason": str(exc)}
    except subprocess.TimeoutExpired:
        return {"status": "unavailable", "reason": "多轮模拟超时"}
    except Exception as exc:
        return {"status": "unavailable", "reason": "多轮模拟失败", "error": type(exc).__name__}
