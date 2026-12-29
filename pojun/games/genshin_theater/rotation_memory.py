"""One control-center session's validated online rotations, independent of slot order."""
from __future__ import annotations

import json
import os
from pathlib import Path
from threading import RLock
import time

from .online_choice import _valid_rotation, _review_rotation, _intent_risks
from .mechanic_review import sustained_modes
from .rotation_audit import hold_reasons, scheduled_bursts

_VERSION = "team-build-v8"
_BURST_POLICY = 3  # v2 introduced conditional Q. v3 adds a separate shield-only branch.


def normalize_encounter(context):
    """Ignore OCR punctuation width only in text read from the encounter HUD."""
    table = str.maketrans("：，％（）", ":,%()")
    return {k: v.translate(table) if isinstance(v, str) and k in (
        "blessing_effect", "star_challenge", "stage_effect", "objective") else v
        for k, v in context.items()}


def recover_intent(record, names, context, model):
    """Restore role guidance only on a verified hot reload. No key data crosses this boundary."""
    if not isinstance(record, dict) or record.get("model") != model or not model:
        return None
    team, battle = record.get("team"), record.get("battle")
    if (not isinstance(team, list) or len(team) != 4 or not all(isinstance(n, str) for n in team)
            or len(set(team)) != 4 or set(team) != set(names) or not isinstance(battle, dict)
            or not context.get("enemies") or not all(context["enemies"])
            or not context.get("act") or not context.get("objective") or context.get("missed_challenge")):
        return None
    old, new = normalize_encounter(battle), normalize_encounter(context)
    if any(old.get(k) != new.get(k) for k in ("act","enemies","title","objective","star_challenge",
                                              "stage_effect","star_seconds","advantage","blessing_level")):
        return None
    primary = record.get("primary")
    strategy = record.get("strategy")
    if (primary in names and isinstance(strategy, str) and strategy.isprintable()
            and 0 < len(strategy) <= 80):
        return dict(primary=primary, strategy=strategy)


def signature(model, context, names):
    # Old requests could omit support assignments and did not check enemy-wide immunity.
    return json.dumps([_VERSION, model, normalize_encounter(context), sorted(names)], sort_keys=True, ensure_ascii=False)


def _canonical_plans(plans):
    """Read old punctuation variants as a single entry, newest write wins."""
    result = {}
    for key, value in plans.items():
        try:
            record = json.loads(key)
            if (isinstance(record, list) and len(record)==4
                    and record[0] in (_VERSION, "team-build-v7", "team-build-v6")):
                _, model, context, team = record
                if (isinstance(context,dict) and isinstance(team,list)
                        and all(isinstance(name,str) for name in team)):
                    key = signature(model,context,team)
        except (TypeError,ValueError):
            continue
        result[key] = value
    return result


def _approved(team, keys, context):
    return (isinstance(keys, list) and 1 <= len(keys) <= 16
            and all(isinstance(k, str) for k in keys) and _valid_rotation(team, keys)
            and not _intent_risks(keys, context) and not _review_rotation(team, keys).get("risks"))


def _template_scope(team, context):
    """Require positive evidence of the same lead, targets and objective."""
    plan, foes = context.get("team_plan"), context.get("enemies")
    goal = context.get("objective") or context.get("star_challenge") or context.get("title")
    if (not context.get("act") or context.get("mode") == "overworld"
            or not isinstance(plan, dict) or plan.get("primary") not in team
            or not isinstance(foes, (list, tuple)) or not foes
            or not all(isinstance(n, str) and n.strip() for n in foes)
            or not isinstance(goal, str) or not goal.strip()
            or not isinstance(plan.get("strategy", ""), str)):
        return None
    return plan["primary"], plan.get("strategy", "").strip(), sorted(foes), goal.strip()


def _policy_scope(policy, window):
    # A smaller dict may still be valid after losing a role or one of its
    # thresholds. Check the original field set before granting any Q.
    return [window is not None, {actor: sorted(rule) for actor, rule in policy.items()}]


def _pack_hand(names, keys):
    from .burst_policy import validate
    raw = getattr(keys, "q_policy", {})
    window = getattr(keys, "burst_if", None)
    if not isinstance(raw, dict):
        return None
    try:
        policy = validate(names, keys, raw, window)
    except ValueError:
        return None
    entry = dict(keys=list(keys), guide=getattr(keys, "guide", ()), burst_policy=_BURST_POLICY,
                 q_policy=policy, burst_if=window, q_scope=_policy_scope(policy, window))
    if hasattr(keys, "q_hold"):
        entry["q_hold"] = hold_reasons(keys.q_hold, keys, names)
    if raw_block := getattr(keys, "shield_block", ()):
        from .shield_plan import validate_shield_block
        if block := validate_shield_block(raw_block, names):
            entry["shield_block"] = list(block)
    return entry


def _unpack_hand(entry, names, context, *, allow_legacy=True):
    from .manual_guide import GuidedRotation
    payload = entry if isinstance(entry, dict) else {}
    raw = payload.get("keys") if isinstance(entry, dict) else entry
    if not _approved(names, raw, context):
        return None
    version = payload.get("burst_policy", 1)
    if type(version) is not int or version not in (1, 2, _BURST_POLICY):
        return None
    if version == 1 and (not allow_legacy or "q_policy" in payload or "q_scope" in payload
                         or ("burst_if" in payload and payload["burst_if"] is None)):
        return None
    held = hold_reasons(payload.get("q_hold"), raw, names)
    primary = (context.get("team_plan") or {}).get("primary")
    # Only invalidate unreviewed legacy loops for a known sustained primary.
    # A new response missing optional explanations must not trigger a request loop.
    if (version == 1 and primary
            and primary not in held and primary not in scheduled_bursts(raw)
            and primary in sustained_modes([primary])):
        return None
    if not isinstance(entry, dict):
        return raw
    result = GuidedRotation(raw, entry.get("guide"), entry.get("burst_if"))
    if version >= 2:
        from .burst_policy import validate
        if not isinstance(entry.get("q_policy"), dict) or "burst_if" not in entry:
            return None
        try:
            result.q_policy = validate(names, raw, entry["q_policy"], result.burst_if)
        except ValueError:
            return None
        if entry.get("q_scope") != _policy_scope(result.q_policy, result.burst_if):
            return None
    if held or "q_hold" in entry:
        result.q_hold = held
    # A shield-only branch is optional and independent of the ordinary loop.
    # Restore by actor name, including when the player has reordered the slots.
    result.shield_block = ()
    if version == _BURST_POLICY and "shield_block" in entry:
        from .shield_plan import validate_shield_block
        result.shield_block = validate_shield_block(entry["shield_block"], names)
    if not _valid_rotation(names, result):
        return None
    return result


def _restore_actions(entry, names, context):
    """Recheck both paths independently. A bad comparison never replaces the main hand."""
    result = _unpack_hand(entry, names, context)
    if not result or not isinstance(entry, dict):
        return result
    allow_legacy = entry.get("burst_policy", 1) == 1
    intent = (context.get("team_plan") or {}).get("candidate")
    if intent:
        candidate = entry.get("candidate")
        if not isinstance(candidate, dict) or not isinstance(intent, dict):
            return result
        team, primary = candidate.get("team"), candidate.get("primary")
        if (isinstance(team, list) and len(team) == 4 and all(isinstance(n,str) and n for n in team)
                and len(set(team)) == 4 and set(team) != set(names) and team == intent.get("team")
                and primary in team and primary == intent.get("primary")):
            scope = dict(context, team_plan=intent, builds=context.get("candidate_builds", {}))
            secondary = _unpack_hand(candidate.get("keys"), team, scope, allow_legacy=allow_legacy)
            if secondary:
                result.candidate = dict(team=team, primary=primary, keys=secondary)
    else:
        alternate = _unpack_hand(entry.get("alternative"), names, context, allow_legacy=allow_legacy)
        if alternate and (alternate != result or getattr(alternate, "shield_block", ()) != result.shield_block):
            result.alternative = alternate
    return result


def _recovery_lines(path):
    """Read bounded chunks backwards, skipping full-mode frames before JSON parsing."""
    with path.open("rb") as stream:
        end = stream.seek(0, 2)
        carry = b""
        while end:
            size = min(128 * 1024, end)
            end -= size
            stream.seek(end)
            parts = (stream.read(size) + carry).split(b"\n")
            carry = parts[0] if end else b""
            for line in reversed(parts[1:] if end else parts):
                if b'"battle_ocr"' in line or b'"publish"' in line:
                    yield line


class RotationMemory:
    def __init__(self, path: Path, parent=None):
        self.path = path
        self.parent = parent or os.getppid()
        self._lock = RLock()
        self._stone_sample = None
        self._stone_logged = False

    def reset_attempt(self):
        self._stone_sample = None
        self._stone_logged = False

    def observe_defense(self, context, names, objective, now, report):
        """Two fresh readings below the displayed star goal indicate pressure, not defeat."""
        hp = objective.get("monolith_percent")
        target = objective.get("monolith_target")
        left = objective.get("defense_remaining_s")
        age = objective.get("monolith_age_ms")
        # A direct restart can bypass the formation page. A fresh full stone
        # and a rewound clock together distinguish it from a brief HUD gap.
        if (self._stone_logged and self._stone_sample and hp == 100 and type(left) is int
                and left > self._stone_sample[3] and target == self._stone_sample[1][-1]):
            self.reset_attempt()
        if (self._stone_logged or not context.get("act") or not any(context.get("enemies") or ())
                or len(names)!=4 or len(set(names))!=4 or not all(names)
                or not all(type(x) is int for x in (hp,target,left,age))
                or not (0 < hp < target <= 100 and left > 0 and 0 <= age <= 1100)):
            if hp is not None and not self._stone_logged:
                self._stone_sample = None
            return
        stamp = round(now)-age
        identity = (context["act"],tuple(context["enemies"]),context.get("title"),tuple(names),target)
        prior = self._stone_sample
        if prior and stamp <= prior[0]+2:
            return
        self._stone_sample = stamp, identity, hp, left
        if not (prior and stamp-prior[0] <= 1100 and identity == prior[1]
                and hp <= prior[2] and left <= prior[3]):
            return
        previous = self.feedback(context) or {}
        history = [t for t in previous.get("teams_below_goal",[]) if set(t)!=set(names)]
        if previous.get("team") and not history and set(previous["team"]) != set(names):
            history.append(list(previous["team"]))
        miss = dict(kind="defense_below_goal", act=context["act"], enemies=context["enemies"],
                    title=context.get("title"), seconds=context.get("star_seconds"), team=list(names),
                    monolith_percent=hp, monolith_target=target, defense_remaining_s=left,
                    teams_below_goal=history[-3:]+[list(names)], feedback=report.summary(now))
        self._stone_logged = True
        with self._lock:
            self._write(self._read(),miss)
        return miss

    def _read_raw(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf8"))
            if data["parent"] == self.parent and 0 <= time.time()-data["updated"] < 4*3600:
                plans = data["plans"] if isinstance(data.get("plans"), dict) else {}
                miss = data.get("miss") if isinstance(data.get("miss"), dict) else None
                return _canonical_plans(plans), miss
        except (OSError,TypeError,ValueError,KeyError):
            pass
        return {}, None

    def _read(self):
        return self._read_raw()[0]

    def record_miss(self, context, names, defeated, total, sequence, feedback=None):
        if (not context.get("act") or not any(context.get("enemies") or ()) or not context.get("star_seconds")
                or not 0 <= defeated < total or len(set(names)) != 4 or not sequence):
            return
        previous = self.feedback(context) or {}
        history = [t for t in previous.get("teams_below_goal", []) if set(t) != set(names)]
        if previous.get("team") and not history and set(previous["team"]) != set(names):
            history.append(list(previous["team"]))
        miss = dict(
            act=context["act"],
            enemies=context["enemies"],
            title=context.get("title"),
            seconds=context["star_seconds"],
            team=list(names),
            teams_below_goal=history[-3:] + [list(names)],
            defeated=defeated,
            total=total,
            previous=sequence[:400],
            **({"feedback": feedback} if feedback else {}),
        )
        with self._lock:
            self._write(self._read(), miss)

    def feedback(self, context):
        try:
            data = json.loads(self.path.read_text(encoding="utf8"))
            miss = data["miss"]
            if (data["parent"] == self.parent and 0 <= time.time()-data["updated"] < 4*3600
                    and miss and miss["act"] == context.get("act") and miss["enemies"] == context.get("enemies")
                    and miss["seconds"] == context.get("star_seconds")
                    and (not miss.get("title") or miss["title"] == context.get("title"))):
                return miss
        except (OSError, TypeError, ValueError, KeyError):
            pass
        return None

    def lookup(self, model, context, names):
        if not context.get("act") or not any(context.get("enemies") or ()):
            return None
        entry = self._read().get(signature(model,context,names))
        return _restore_actions(entry, names, context)

    def template_reference(self, team, context, *, model=None):
        """Return a compact model hint only. Never bind, publish or refresh a plan."""
        if (not isinstance(context, dict) or not isinstance(team, (list, tuple)) or len(team) != 4
                or not all(isinstance(n, str) and n.strip() for n in team) or len(set(team)) != 4):
            return None
        if model is None:
            model = context.get("model")
        current = normalize_encounter(context)
        scope = _template_scope(team, current)
        if not scope or not isinstance(model, str) or not model.strip():
            return None
        members = sorted(team)
        matches = []
        # Stable sorting preserves newest-first order among equally close plans.
        for key, entry in reversed(list(self._read().items())[-24:]):
            if not isinstance(entry, dict) or entry.get("burst_policy") != _BURST_POLICY:
                continue
            try:
                record = json.loads(key)
            except (TypeError, ValueError):
                continue
            if (not isinstance(record, list) or len(record) != 4 or record[:2] != [_VERSION, model]
                    or record[3] != members or not isinstance(record[2], dict)):
                continue
            saved = record[2]
            if _template_scope(team, saved) != scope:
                continue
            score = sum(bool(current.get(k)) and current[k] == saved.get(k) for k in (
                "act", "title", "star_challenge", "star_seconds", "enemy_state",
                "stage_effect", "blessing_effect", "builds"))
            matches.append((score, saved, entry))
        for _, saved, entry in sorted(matches, key=lambda item: -item[0]):
            try:
                keys = _unpack_hand(entry, members, saved, allow_legacy=False)
                if not keys or not _approved(team, keys, current):
                    continue
            except (ValueError, TypeError, KeyError, AttributeError, OSError):
                continue
            hint = dict(primary=scope[0], actions=list(keys))
            for field in ("q_policy", "q_hold", "burst_if"):
                if value := getattr(keys, field, None):
                    hint[field] = value
            if keys.shield_block:
                hint["shield_block"] = list(keys.shield_block)
            return hint
        return None

    def _restore(self, model, context, team):
        """Only during a confirmed pause. No relaxed matching for live planning."""
        matches = []
        for raw in self._read():
            try:
                record = json.loads(raw)
                if not isinstance(record, list) or len(record) != 4:
                    continue
                version, saved_model, saved, members = record
            except (TypeError, ValueError):
                continue
            if (version != _VERSION or saved_model != model or members != sorted(team)
                    or not isinstance(saved,dict) or any(not isinstance(saved.get(k, {}), dict)
                    for k in ("team_plan", "builds", "candidate_builds"))):
                continue
            intent = saved.get("team_plan", {})
            if "candidate" in intent:
                reserve = intent["candidate"]
                group = reserve.get("team") if isinstance(reserve, dict) else None
                if (not isinstance(group, list) or len(group) != 4
                        or not all(isinstance(n, str) and n.strip() for n in group)
                        or len(set(group)) != 4 or reserve.get("primary") not in group):
                    continue
            # A pause can lack the plan and builds that were added after the
            # last battle_ocr log entry. Never pick between conflicting versions.
            bare = {k:v for k,v in saved.items()
                    if k not in ("team_plan","builds","candidate_builds") or k in context}
            if normalize_encounter(bare) == normalize_encounter(context):
                matches.append(saved)
        if len(matches)==1:
            keys = self.lookup(model,matches[0],team)
            if keys:
                return matches[0],team,keys

    def _write(self, plans, miss=None):
        try:
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(dict(parent=self.parent, updated=time.time(), plans=plans, miss=miss),
                                       ensure_ascii=False), encoding="utf8")
            temp.replace(self.path)
        except OSError:
            pass

    def remember(self, model, context, names, keys):
        if (not context.get("act") or not any(context.get("enemies") or ())
                or not _approved(names, keys, context)):
            return
        entry = _pack_hand(names, keys)
        if not entry:
            return
        candidate = getattr(keys, "candidate", None)
        if isinstance(candidate, dict):
            team, secondary = candidate.get("team"), candidate.get("keys")
            if (isinstance(team, list) and len(team) == 4 and all(isinstance(n, str) for n in team)
                    and _valid_rotation(team, secondary) and (packed := _pack_hand(team, secondary))):
                entry["candidate"] = dict(team=team, primary=candidate.get("primary"), keys=packed)
        alternate = getattr(keys, "alternative", None)
        if _valid_rotation(names, alternate) and (packed := _pack_hand(names, alternate)):
            entry["alternative"] = packed
        key = signature(model, context, names)
        with self._lock:
            plans, miss = self._read_raw()
            plans.pop(key, None)
            plans[key] = entry
            self._write(dict(list(plans.items())[-24:]), miss)

    def clear(self):
        self.reset_attempt()
        with self._lock:
            self._write({})

    def reload_candidate(self, record, model):
        """A second reload while minimized may have no new game frames.

        Accept only a reference to an existing, validated same-hub plan.
        The first game frame must independently show the pause menu.
        """
        team, scope = record.get("team"), record.get("scope")
        if (not isinstance(team, list) or len(team) != 4
                or not all(isinstance(n,str) and n for n in team) or len(set(team)) != 4
                or not isinstance(scope, dict) or record.get("parent") != self.parent):
            return None
        return self._restore(model,scope,team)

    def paused_plan(self, directory, model):
        """Restore only a previously validated plan under the same hub process."""
        try:
            last = json.loads((directory/"latest.json").read_text(encoding="utf8"))
            if not 0 <= time.time()-last["ts_ms"]/1000 < 600:
                return
            from datetime import datetime
            day = datetime.fromtimestamp(last["ts_ms"]/1000).date()
            path = directory/f"{day}.jsonl"
            # A guide-clear or a late network response often follows the pause
            # notification. Inspect the last published view from that process.
            if last.get("event")!="publish" or last.get("source")=="gate":
                last = next((e for line in _recovery_lines(path) if
                             (e:=json.loads(line)).get("pid")==last.get("pid") and
                             e.get("event")=="publish" and not (
                                 e.get("source")=="gate" and e.get("scene") in ("", "待命"))),{})
            if (last.get("scene")!="等待画面" or "演出菜单" not in last.get("message","")
                    or not 0 <= time.time()-last["ts_ms"]/1000 < 600):
                return
            team = last.get("squad") if len(last.get("squad") or [])==4 else None
            faded = None
            for line in _recovery_lines(path):
                entry = json.loads(line)
                if entry.get("pid") != last["pid"]:
                    continue
                if not team and entry.get("scene") == "战斗中":
                    team = entry.get("squad")
                if team and entry.get("event") == "battle_ocr":
                    data = entry["facts"]
                    if faded and (faded["ts_ms"]-entry["ts_ms"]>1500 or
                            any(faded["facts"].get(k)!=data.get(k) for k in ("act","star_seconds"))):
                        return
                    if not any(data.get("enemies") or []):
                        # At most the immediately preceding transition, same act and timer.
                        faded = faded or entry
                        continue
                    context = {k:data[k] for k in ("act","title","advantage","enemies","enemy_level","enemy_state","star_seconds",
                                                   "objective","stage_effect","star_challenge","blessing_level",
                                                   "blessing_levels","blessing_effect") if data.get(k)}
                    miss = self.feedback(context)
                    if miss:
                        full = dict(context,missed_challenge=miss)
                        if miss.get("feedback"):
                            full["combat_feedback"] = miss["feedback"]
                        newer = self._restore(model, full, team)
                        if newer:
                            return newer
                    return self._restore(model, context, team)
        except (OSError,ValueError,TypeError,KeyError,AttributeError):
            return
