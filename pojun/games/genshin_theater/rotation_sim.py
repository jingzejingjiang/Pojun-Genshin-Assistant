"""One bounded, local gcsim benchmark for validated online rotations. No input API."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import zlib

from .skill_catalog import CATALOG
from .build_context import _aliases, _normal

_ROOT = Path(__file__).resolve().parents[3]
_TOOL = _ROOT / "tools" / "gcsim"
_EXE = _TOOL / "gcsim_windows_amd64.exe"
_RUNS = _ROOT / "data" / "simulation"
_POLICY = _ROOT / "assets" / "gcsim.json"
_SHA = "527c42d45b77d367e90916748138a5f742a96b3261296fd796833b6e55a4c44d"
_COMMIT = "f562f01bdb2e4caadcf0ce70faf0a0a03aa79a3b"
_LOCK = threading.Lock()
_CAPS = (20,40,50,60,70,80,90)
_STATS = dict(hp="hp", atk="atk", **{"def":"def"}, hp_="hp%", atk_="atk%", def_="def%",
              eleMas="em", enerRech_="er", critRate_="cr", critDMG_="cd", heal_="heal",
              physical_dmg_="phys%", **{e+"_dmg_":e+"%" for e in
                                       ("anemo","geo","pyro","hydro","electro","cryo","dendro")})


class Unavailable(ValueError):
    pass


def _number(x, lo, hi, integer=False):
    if type(x) not in (int,float) or not lo <= x <= hi or (integer and type(x) is not int):
        raise Unavailable("数值超出支持范围")
    return x


def _key(value, catalog):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9 _'-]+", value):
        raise Unavailable("装备名称未匹配")
    key = re.sub("[^a-z0-9]", "", value.lower())
    if not key or key not in catalog:
        raise Unavailable("模拟器未收录")
    return key


@lru_cache(maxsize=1)
def _catalog():
    db = json.loads((_TOOL/"catalog.json").read_bytes())
    if db["version"] != "v2.52.1":
        raise Unavailable("资料版本不同")
    names = {row["name"]:key for key,row in json.loads(CATALOG.read_bytes())["skills"].items()}
    aliases = _aliases(CATALOG,CATALOG.stat().st_mtime_ns)
    return db, {_normal(alias):names[cn] for alias,cn in aliases.items() if cn in names}


def policy():
    try:
        cfg = json.loads(_POLICY.read_bytes())
        if sys.platform == "win32" and isinstance(cfg,dict) and cfg.get("enabled") is True and _EXE.is_file():
            return cfg
    except (OSError, ValueError):
        pass
    return None


def _owned(row, db):
    stage = _number(row["ascension"],0,6,True)
    wstage = _number(row["weapon_ascension"],0,6,True)
    stats, sets = Counter(), Counter()
    if len(row["pieces"]) != 5:
        raise Unavailable("圣遗物不全")
    for slot, name, main, rarity, lv, subs in row["pieces"]:
        sets[_key(name, db["sets"])] += 1
        stats[_STATS[main]] += db["main"][str(rarity)][main][_number(lv,0,20,True)]
        for key,value in subs:
            stats[_STATS[key]] += value / (100 if key.endswith("_") else 1)
    return (row["level"],_CAPS[stage],row["constellation"],row["talent"],row["weapon"],
            row["weapon_level"],_CAPS[wstage],row["refinement"],sets,stats)


def _actor(name, db, values):
    lvl,cap,cons,talents,weapon,wl,wcap,refine,sets,stats = values
    weapon = _key(weapon,db["weapons"])
    if db["weapons"][weapon] != db["characters"][name] or len(talents)!=3:
        raise Unavailable("角色装备不符")
    for level,limit in ((lvl,cap),(wl,wcap)):
        _number(limit,20,90,True)
        _number(level,1,limit,True)
        if limit not in _CAPS or level < (1 if limit==20 else _CAPS[_CAPS.index(limit)-1]):
            raise Unavailable("突破数据不完整")
    ts = ",".join(str(_number(t,1,10,True)) for t in talents)
    lines = [f"{name} char lvl={lvl}/{cap} cons={_number(cons,0,6,True)} talent={ts};",
             f'{name} add weapon="{weapon}" refine={_number(refine,1,5,True)} lvl={wl}/{wcap};']
    for key,n in sorted(sets.items()):
        if n >= 2:
            lines.append(f'{name} add set="{key}" count={4 if n>=4 else 2};')
    if set(stats)-set(_STATS.values()):
        raise Unavailable("属性不支持")
    lines.append(name+" add stats "+" ".join(f"{k}={round(_number(v,0,50000),6)}" for k,v in sorted(stats.items()))+";")
    return lines


def _setup(team, equipment, cfg, target=None):
    db, aliases = _catalog()
    names, owned, lines = {}, [], []
    duration = _number(cfg["window_s"],10,90,True)
    iterations = _number(cfg["iterations"],2,500,True)
    lines.append(f"options iteration={iterations} duration={duration} swap_delay=12 workers=1;")
    if target is None:
        from .sim_target import resolve_target
        target = resolve_target({},cfg)
    lines.append(target["line"])
    for label in team:
        key = _key(aliases.get(_normal(label)),db["characters"])
        if key in names.values():
            raise Unavailable("角色重复")
        names[label] = key
        if label in equipment:
            try:
                lines.extend(_actor(key,db,_owned(equipment[label],db)))
                owned.append(label)
                continue
            except (KeyError,ValueError,TypeError,IndexError):
                pass
        ref = cfg["reference"]
        lines.extend(_actor(key,db,(ref["level"],ref["max_level"],0,ref["talent"],
                     ref["weapons"][db["characters"][key]],ref["weapon_level"],
                     ref["weapon_max"],1,{},ref["stats"])))
    return names, owned, lines


def _compile(team, keys, names, lines):
    from .combat_coach import _parse_online, _name
    from .online_choice import _valid_rotation
    if not _valid_rotation(team,keys):
        raise Unavailable("动作未校验")
    from .burst_window import optional
    _, steps, minima, burst_if = _parse_online(team, keys)
    conditional = {_name(n) for n, grant in getattr(keys, "q_policy", {}).items() if optional(grant)}
    if burst_if:
        # No live HP or clock in the baseline. Never count a situational finisher.
        steps = steps[:-1]
    actors = {_name(n):key for n,key in names.items()}
    source = [*lines, f"active {actors[steps[0][0]]};"]
    required = Counter()
    approximate = bool(burst_if or conditional)
    for i,(actor,action,seconds) in enumerate(steps):
        if action == "Q" and actor in conditional:
            continue
        key = actors[actor]
        if action in ("普攻","重击"):
            verb = "attack" if action == "普攻" else "charge"
            # f() uses game frames. Count at least one attack, even for a quick tap.
            frames = max(1,round(seconds*60))
            source.append(f"let t{i} = f();")
            source.append(f"while f() < t{i} + {frames} {{ {key} {verb}; }}")
            approximate |= minima[i] is not None or action == "重击"
        elif action in ("E","Q"):
            verb = "skill" if action=="E" else "burst"
            source.append(f"{key} {verb};")
        else:
            raise Unavailable("长按战技需专属参数")
        required[key,verb] += 1
    source.append("wait(6000);")
    return "\n".join(source)+"\n",required,approximate


def _result(folder, filename):
    # v2.52.1 writes a zlib stream despite the .gz extension.
    path = folder/(filename+".gz")
    if path.stat().st_size > 4_000_000:
        raise Unavailable("输出过大")
    reader = zlib.decompressobj()
    raw = reader.decompress(path.read_bytes(), 16_000_000)
    if not reader.eof:
        raise Unavailable("输出不完整")
    return json.loads(raw)


def _run(cfg, compiled, deadline, target):
    from .sim_target import adjust_damage
    from .sim_cycles import WAIT_FLAGS
    source, required, approximate = compiled
    _RUNS.mkdir(parents=True,exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=_RUNS,prefix="run-"))
    (folder/"input.txt").write_text(source,encoding="ascii")
    result = subprocess.run([str(_EXE),"-nb","-c","input.txt","-out","stats","-sample","trace","-gz"],
                            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),cwd=folder,
                            timeout=max(.001,deadline-time.monotonic()),shell=False)
    if result.returncode:
        raise Unavailable("模拟器不支持该配置")
    obj = _result(folder,"stats")
    stats = obj["statistics"]
    if (obj["sim_version"]!=_COMMIT or stats["iterations"]!=cfg["iterations"]
            or set(stats["warnings"])-WAIT_FLAGS or any(stats["duration"][x]!=cfg["window_s"] for x in ("min","max"))):
        raise Unavailable("模拟结果未通过校验")
    names = [x["name"] for x in obj["character_details"]]
    actions = stats["character_actions"]
    for (n,verb),count in required.items():
        if actions[names.index(n)]["sources"].get(verb,{}).get("min",0) < count:
            raise Unavailable("窗口内动作未打完")
    end = next((e["frame"] for e in _result(folder,"trace")["logs"]
                if e.get("msg")=="executed wait" and e.get("logs",{}).get("f")==6000),None)
    if end is None or end >= 60*cfg["window_s"]:
        raise Unavailable("窗口内未完成循环")
    dps = stats["dps"]
    report = dict(dps=round(_number(dps["mean"],0,1e9)),sd=round(_number(dps["sd"],0,1e9),2),
                sample_end_s=round(end/60,2),approximate=approximate,
                waits={n:{k:round(v["mean"],2) for k,v in row.items() if v["mean"]>.01}
                       for n,row in zip(names,stats["failed_actions"]) if any(v["mean"]>.01 for v in row.values())})
    return adjust_damage(report,stats,target)


def _trial(cfg, compiled, deadline, context, target):
    from .sim_cycles import run_cycles
    result = _run(cfg, compiled, deadline, target)
    if cfg.get("cycles"):
        # A second-pass timeout cannot revoke a completed first turn.
        try:
            result["cycles"] = run_cycles(cfg, compiled, deadline, context, target)
        except Exception as exc:
            result["cycles"] = dict(status="unavailable", reason="多轮模拟未完成", error=type(exc).__name__)
    return result


def _compare(report, key, context):
    """Give the planner evidence only when the two benchmarks are comparable."""
    a, b = report["main"], report[key]
    if not report["target"].get("rankable") or a.get("approximate") or b.get("approximate"):
        return
    if "守护" in str(context.get("title")) or "镇石" in str(context.get("objective")):
        return
    if key == "candidate":
        # Mixed real and synthetic accounts can bias the results in either direction.
        if len(report["equipped"]) != len(b["equipped"]) or len(b["equipped"]) not in (0,4):
            return
    a,b = a.get("cycles") or {}, b.get("cycles") or {}
    if (not a.get("rankable") or not b.get("rankable") or not (a.get("second_cycle") and b.get("second_cycle"))
            or a.get("window_s") != b.get("window_s")
            or not all("dps" in trial and "sd" in trial and trial.get("iterations",0)>1 for trial in (a,b))):
        return
    margin = 2*math.sqrt(a["sd"]**2/a["iterations"]+b["sd"]**2/b["iterations"])
    if abs(a["dps"]-b["dps"]) > margin:
        report["leading"] = key if b["dps"] > a["dps"] else "main"


def evaluate(team, keys, equipment, context, cfg):
    """Run two online proposals against identical targets and time limits."""
    from .sim_target import resolve_target
    budget = _number(cfg["timeout_s"],.2,5)
    deadline = time.monotonic()+budget
    if not _LOCK.acquire(timeout=budget):
        raise Unavailable("模拟器忙")
    try:
        with _EXE.open("rb") as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024*1024), b""):
                digest.update(chunk)
            if digest.hexdigest()!=_SHA:
                raise Unavailable("组件未通过校验")
        target = resolve_target(context,cfg)
        names, owned, lines = _setup(team,equipment,cfg,target)
        main = _compile(team,keys,names,lines)
        report = dict(target={k:v for k,v in target.items() if k!="line"}, window_s=cfg["window_s"],
                      iterations=cfg["iterations"], equipped=owned, team=list(team), selected="main")
        alt = getattr(keys,"alternative",None)
        candidate = getattr(keys,"candidate",None) if cfg.get("compare_teams") else None
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(_trial,cfg,main,deadline,context,target)
            second = None
            if candidate or alt:
                key = "candidate" if candidate else "alternative"
                try:
                    if candidate:
                        squad, alt = candidate["team"], candidate["keys"]
                        if len(set(squad))!=4 or set(squad)==set(team):
                            raise Unavailable("备队无效")
                        names, other_owned, lines = _setup(squad,equipment,cfg,target)
                    else:
                        squad = team
                    other = _compile(squad,alt,names,lines)
                    if other[0]!=main[0]:
                        second = pool.submit(_trial,cfg,other,deadline,context,target)
                except (ValueError,KeyError,IndexError,TypeError):
                    report[key+"_rejected"] = True
            report["main"] = first.result()
            if second:
                try:
                    comparison = second.result()
                    if candidate:
                        comparison.update(team=squad,primary=candidate["primary"],equipped=other_owned,actions=alt)
                    else:
                        report["alternative_actions"] = list(alt)
                    report[key] = comparison
                    _compare(report,key,context)
                except (ValueError,KeyError,TypeError,IndexError,OSError,zlib.error,subprocess.SubprocessError) as exc:
                    report[key+"_rejected"] = str(exc) if isinstance(exc,Unavailable) else type(exc).__name__
        return report
    finally:
        _LOCK.release()


def benchmark(team, keys, equipment, context, cfg):
    """Measurements inform review without changing the active input plan."""
    try:
        report = evaluate(team,keys,equipment,context,cfg)
    except Unavailable as exc:
        return {"status":"unavailable","reason":str(exc)}
    except subprocess.TimeoutExpired:
        return {"status":"unavailable","reason":"模拟超时"}
    except Exception as exc:
        return {"status":"unavailable","reason":"模拟未完成","error":type(exc).__name__}
    report["status"] = "ok"
    return report


def _gear_mode(count):
    return "基准" if not count else "实装" if count==4 else f"混合{count}/4"


def _rate(value):
    return f"{value:.0f}/s" if value < 10000 else f"{value/10000:.2f}万/s"


def detail(report):
    if report.get("status")!="ok":
        return ""
    main = report["main"]
    cycles = main.get("cycles",{})
    if "dps" not in main:
        return " · ".join(report["target"]["notes"][:2])
    if cycles.get("status")=="unavailable":
        return cycles["reason"]+" · 仅显示单轮参考"
    other = report.get("candidate") or report.get("alternative")
    if other:
        label = "同队备选手法"
        if "team" in other:
            removed = [n for n in report["team"] if n not in other["team"]]
            added = [n for n in other["team"] if n not in report["team"]]
            label = ("备队 "+"、".join(removed)+" → "+"、".join(added) if len(removed)<=2
                     else "备队 "+"、".join(other["team"]))
        trial = other.get("cycles",{}) if cycles.get("status")=="ok" else other
        if "dps" in trial:
            gear = _gear_mode(len(other.get("equipped",report["equipped"])))
            mark = "≈" if trial.get("approximate") else ""
            label += f' · {gear} {mark}{_rate(trial["dps"])}'
            if trial.get("second_cycle") is False:
                label += " · 二轮未确认"
        else:
            label += " · 暂无同窗口结果"
        return label
    if cycles.get("status")=="ok":
        waits = cycles.get("waits",{}).values()
        if any(r.get("insufficient_energy") for r in waits):
            return "模拟有缺能等待 · 复核接球和爆发顺序"
        if cycles.get("second_cycle"):
            return f'样本第二轮完成 {cycles["sample_second_end_s"]}秒 · 仅供参考'
        return "尚未验证第二轮 · 不按秒伤排序"
    return ""


def caption(report):
    if report.get("status")!="ok":
        return report.get("reason","模拟未完成")
    count = len(report["equipped"])
    mode = _gear_mode(count)
    main = report["main"]
    target = report["target"]
    label = "靶测" if target["mode"]=="neutral" else "·"+target["label"]
    if "dps" not in main:
        return label.lstrip("·")+" · "+("需破盾" if target.get("shield") else "免疫分布不明")
    cycles = main.get("cycles",{})
    multi = cycles.get("status")=="ok" and "dps" in cycles
    score = cycles if multi else main
    mark = "≈" if main.get("approximate") or score.get("approximate") else ""
    period = str(score["window_s"])+"秒" if multi else "单轮"
    if multi and not cycles.get("second_cycle"):
        period += "·二轮未确认"
    hint = "·备队领先" if report.get("leading")=="candidate" else ""
    return f'{mode}{label} {mark}{_rate(score["dps"])}·{period}{hint}'


def for_planner(report):
    """Bound the online evidence. Never include simulator code or raw traces."""
    out = {k:report[k] for k in ("target","window_s","team","equipped","leading","alternative_actions") if k in report}
    for key in ("main","alternative","candidate"):
        if key not in report:
            continue
        row = report[key]
        entry = {k:row[k] for k in ("team","primary","equipped","actions","dps","approximate","sample_end_s") if k in row}
        cycles = row.get("cycles",{})
        if cycles:
            entry["cycles"] = {k:cycles[k] for k in ("status","window_s","window_source","dps","second_cycle",
                               "sample_second_end_s","sample_second_stalls_s","waits","reason") if k in cycles}
        if cycles.get("status") != "ok":
            entry["waits"] = row.get("waits",{})
        out[key] = entry
    return out
