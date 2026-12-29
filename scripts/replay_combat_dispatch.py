"""Measure offer-to-key dispatch for recorded FULL frames. No OS input or network."""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median
import sys
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pojun.games.genshin_theater.auto_battle import AutoBattle


def token(entry):
    return tuple(entry.get(k) for k in ("cycle", "step", "slot", "action"))


def records(path, pid):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("pid") == pid:
                yield r


def evidence(events, summary):
    """Stream independent observations. HUD confirmations cannot establish a hit or attribution."""
    counts = {key: Counter() for key in ("issued", "manual", "confirmations", "manual_confirmations",
                                         "suspended", "adjustments", "discarded_frames")}
    delays = {}
    bindings = []
    current = None
    for event in events:
        kind = event.get("event")
        reason = event.get("reason") or "未知"
        if kind == "combat_bind":
            current = dict(act=event.get("act"), team=event.get("team"),
                           at=event.get("timestamp"), counts=Counter())
            bindings.append(current)
        if current is not None and kind in ("auto_action","skill_confirmed","auto_suspend",
                                             "auto_yield","rotation_adjust","auto_stop"):
            current["counts"][kind] += 1
        if kind in ("auto_action", "skill_confirmed"):
            actor = event.get("actor") or "未知"
            action = event.get("action") or "未知"
            if kind == "auto_action":
                bucket = "issued"
                delay = event.get("offer_to_down_ms")
                if type(delay) in (float, int) and 0 <= delay < float("inf") and event.get("attempt") == 1:
                    delays.setdefault(action, []).append(delay)
            else:
                bucket = "manual_confirmations" if "手动" in reason else "confirmations"
            counts[bucket][f"{actor} {action}"] += 1
        elif kind == "auto_yield":
            counts["manual"][reason] += 1
        elif kind == "auto_suspend":
            counts["suspended"][reason] += 1
        elif kind == "rotation_adjust":
            counts["adjustments"][reason] += 1
        elif kind == "capture_discard":
            counts["discarded_frames"][reason] += 1
        yield event
    summary.update(counts)
    summary["bindings"] = bindings
    summary["first_offer_to_down_ms"] = {
        k: dict(samples=len(v), median=median(v), maximum=max(v)) for k, v in delays.items()
    }


def compare(events):
    # Reproduce one dispatch at a time. Use the recorded previous action and
    # stable slot, not a fictitious future HUD produced by earlier key presses.
    previous = prior_frame = candidate = None
    result = []
    for event in events:
        kind = event.get("event")
        if kind in ("auto_start","auto_pause","auto_yield","auto_suspend","auto_stop","auto_skip",
                    "combat_bind","pause","rotation_restored"):
            previous = prior_frame = candidate = None
        if kind == "combat_frame":
            if not (event.get("enabled") and event.get("verified") and not event.get("override")):
                prior_frame = candidate = None
                continue
            offer = event.get("offered")
            if offer and not event.get("blocked"):
                if not candidate or token(offer) != token(candidate[0]["offered"]):
                    candidate = event, prior_frame
            else:
                candidate = None
            prior_frame = event
        if kind != "auto_action":
            continue
        last, previous = previous, event
        pair, candidate = candidate, None
        if not pair or not last or event.get("attempt") != 1:
            continue
        first, prior = pair
        if not prior or token(first["offered"]) != token(event):
            continue
        if not all(isinstance(row.get("ts_ms"), (int,float)) for row in (event,first,last,prior)):
            continue
        lag = event["ts_ms"] - first["ts_ms"]
        if not 0 < lag <= 250 or last["ts_ms"] >= prior["ts_ms"]:
            continue
        if (not isinstance(first.get("party"),list) or len(first["party"])!=4
                or prior.get("party") != first["party"] or not 0 < first["ts_ms"]-prior["ts_ms"] < 200):
            continue
        # Skip intervals still covered by an earlier physical hold or its guard.
        lock = max(240, last["duration"]*1000)
        if first["ts_ms"] - last["ts_ms"] < lock:
            continue
        party = dict(enumerate(first["party"],1))
        backend, coach = Mock(), Mock()
        backend.ready.return_value = True
        backend.manual_action.return_value = ""
        now = 10.
        a = AutoBattle(backend,coach,Mock(),lambda:now)
        a.order = tuple(sorted(party.items()))
        a.requested = a.enabled = True
        a.previous, a.attempts = token(last),last["attempt"]
        a.frame(party,prior["active_slot"],None,now*1000,True)
        now += (first["ts_ms"]-prior["ts_ms"])/1000
        a.frame(party,first["active_slot"],first["offered"],now*1000,True)
        result.append(dict(at=first["timestamp"][11:23],action=event["action"],
                           observed_ms=lag, dispatched_on_offer=bool(backend.down.called)))
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    p.add_argument("--pid", type=int, required=True)
    args = p.parse_args()
    summary = {}
    rows = compare(evidence(records(args.path,args.pid), summary))
    fast = [r["observed_ms"] for r in rows if r["dispatched_on_offer"]]
    print(json.dumps(dict(eligible=len(rows), immediate=len(fast),
                          old_median_ms=median(fast) if fast else None,
                          evidence=summary, rows=rows),ensure_ascii=False,indent=2))
