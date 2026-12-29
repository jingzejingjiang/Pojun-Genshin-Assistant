"""Build a local action ledger from one FULL diagnostics process. No network or input."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path


def ledger(events):
    """One row per issue. Match only the immediately pending action, never infer a hit."""
    frame = meter = pending = switched = None
    for line, event in enumerate(events, 1):
        kind, time = event["event"], event["ts_ms"]
        if kind == "combat_frame":
            frame = line, event
        if kind == "battle_meter":
            meter = line, event
        if pending:
            row, issue = pending
            action = issue["action"]
            match = event.get("slot") == issue.get("slot") and event.get("action") == action
            reason = None
            if kind == "auto_skip" and match:
                reason = event.get("reason") or "未确认跳过"
            elif (action == "退出飞行" and kind == "combat_decision" and event.get("phase") == "ground"
                  and event.get("actor") == issue.get("actor") and event.get("slot") == issue.get("slot")):
                reason = "飞行控件消失"
            elif (kind == "skill_confirmed" and match and event.get("actor")==issue.get("actor")
                  and "手动" not in event.get("reason","")):
                reason = event.get("reason") or "技能确认"
            elif (kind == "auto_attack_segment" and match and
                  all(event.get(k)==issue.get(k) for k in ("cycle","step"))):
                reason = "输入结束 · " + event.get("reason","")
                row["按住毫秒"] = event.get("held_ms")
            elif (action=="切人" and kind=="combat_frame" and event.get("verified")
                  and event.get("active_slot")==issue["slot"] and event.get("active_name")==issue["actor"]):
                if event.get("checks",{}).get("settling"):
                    switched = line, time
                else:
                    reason = "当前角色已核对"
            if reason:
                row.update(反馈=reason,反馈行=line,反馈间隔毫秒=time-issue["ts_ms"])
            if reason or kind in ("auto_action","pause","combat_bind","auto_pause"):
                if (not reason and kind=="auto_action" and event.get("attempt")==2 and match
                        and all(event.get(k)==issue.get(k) for k in ("actor","cycle","step"))):
                    row["反馈"] = "未确认，重试"
                elif not reason and switched:
                    row.update(反馈="已见目标角色，画面稳定中",反馈行=switched[0],反馈间隔毫秒=switched[1]-issue["ts_ms"])
                yield row
                pending = None
                switched = None
        if kind != "auto_action":
            continue
        row = dict(时间=event["timestamp"],动作行=line,轮=event.get("cycle"),步骤=event.get("step"),
                   槽位=event.get("slot"),角色=event.get("actor"),动作=event["action"],
                   第几次=event.get("attempt"),提示到按下毫秒=event.get("offer_to_down_ms"),
                   画面到按下毫秒=event.get("frame_to_down_ms"),按住毫秒=None,
                   反馈="无对应确认",反馈行=None,反馈间隔毫秒=None,
                   前帧行=None,前帧间隔毫秒=None,当前角色=None,当前血量百分比=None,飞行控件=None,
                   当前E亮=None,当前Q亮=None,预测冷却毫秒=None,计时行=None,计时间隔毫秒=None,
                   顶部读数秒=None,本幕剩余秒=None,明星剩余秒=None,击败=None,目标=None,可见敌血百分比=None)
        if frame and 0 <= time-frame[1]["ts_ms"] <= 350:
            i, sample = frame
            row.update(前帧行=i,前帧间隔毫秒=time-sample["ts_ms"],当前角色=sample.get("active_name"),
                       当前血量百分比=sample.get("checks",{}).get("hp"),当前E亮=sample.get("skill_ready"),
                       当前Q亮=sample.get("burst_ready"),飞行控件=sample.get("checks",{}).get("flight_controls"),
                       预测冷却毫秒=json.dumps(sample.get("predicted_cooldowns_ms",{}),ensure_ascii=False))
        if meter and 0 <= time-meter[1]["ts_ms"] <= 1100:
            i, sample = meter
            row.update(计时行=i,计时间隔毫秒=time-sample["ts_ms"],顶部读数秒=sample.get("elapsed_clock_s"),
                       本幕剩余秒=sample.get("stage_remaining_s"),明星剩余秒=sample.get("star_remaining_s"),
                       击败=sample.get("defeated"),目标=sample.get("total"),
                       可见敌血百分比="/".join(str(bar.get("percent","")) for bar in sample.get("enemy_bars",[])))
        pending = row, event
    if pending:
        yield pending[0]


def export(source, dest):
    with source.open(encoding="utf8") as f:
        records = [json.loads(line) for line in f]
    if len({record["pid"] for record in records}) != 1:
        raise ValueError("请传入单进程的完整日志")
    rows = list(ledger(records))
    if not rows or len(rows)!=sum(r["event"]=="auto_action" for r in records):
        raise ValueError("未找到动作或行数不匹配")
    with dest.open("x",encoding="utf-8-sig",newline="") as output:
        writer = csv.DictWriter(output,fieldnames=rows[0].keys())
        writer.writeheader()
        for row in rows:
            writer.writerow({k:("'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@"))
                                else v) for k,v in row.items()})
    print(len(rows), Counter((r["动作"],r["反馈"]) for r in rows))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("dest",type=Path)
    args = parser.parse_args()
    export(args.source,args.dest)
