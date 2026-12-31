"""One combat loop. Image evidence stays local and online work stays off the capture thread."""
from __future__ import annotations

from collections import Counter, deque
from copy import deepcopy
from queue import Empty, SimpleQueue
import threading
import time

from .battle_meter import single_target_hp
from .combat_observer import CombatObserver
from .enemy_tracker import MAX_GAP_MS

_REVIEW_MS = 8000
_REVIEW_BUDGET_S = 20


def _error_code(exc):
    from .micro_advice import MicroError
    from .deepseek_analyst import gateway_error_code
    if isinstance(exc, MicroError):
        return exc.code
    code = gateway_error_code(exc)
    if code == "response_error" and isinstance(exc, ValueError):
        return "review_validation"
    return code


def _validation_detail(exc):
    """Only include local diagnostics, never remote responses or account data."""
    tb = exc.__traceback__
    if not isinstance(exc, ValueError) or not tb:
        return {}
    while tb.tb_next:
        tb = tb.tb_next
    code = tb.tb_frame.f_code
    fields = dict(check=code.co_name, line=tb.tb_lineno)
    if tb.tb_frame.f_globals.get("__name__") == __package__ + ".online_choice":
        reason = str(exc).split(" · ", 1)[0]
        if reason in code.co_consts:
            fields["validation"] = reason
    return fields


def _preserve_burst_policy(hand, keys, new_grants):
    """An online insertion may add an action, never relax existing conditions."""
    original = getattr(hand, "q_policy", {}) or {}
    proposed = getattr(keys, "q_policy", {}) or {}
    if not isinstance(proposed, dict) or any(
            name not in new_grants and original.get(name) != rule for name, rule in proposed.items()):
        return None
    if not original:
        return keys
    from .manual_guide import GuidedRotation
    patch = GuidedRotation(keys, getattr(keys, "guide", ()), getattr(keys, "burst_if", None))
    patch.shield_block = getattr(keys, "shield_block", ()) or getattr(hand, "shield_block", ())
    patch.q_policy = deepcopy({**proposed, **original})
    patch.q_hold = {**(getattr(keys, "q_hold", {}) or {}), **(getattr(hand, "q_hold", {}) or {})}
    return patch


class CombatReport:
    """Record observations once per sample. No inference of damage from missing bars."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.started = self.last_sample = None
        self.confirmed = Counter()
        self.adjusted = self.switches = self.comparisons = self.drops = 0
        self.last_slot = self.candidate = self.last_action = None
        self.attempts = Counter()
        self.latest = {}
        self.first_boss = self.last_boss = None
        self.decisions = Counter()
        self._lit = {}
        self._opportunities = {}
        # Keep separate clocks for asynchronous HP frames and input events.
        self.simulation = None
        self._health = deque(maxlen=128)
        self._shield = deque(maxlen=128)
        self.shield_epoch = 0
        self._events = deque(maxlen=256)

    def _trim(self, now):
        for rows in (self._health, self._shield, self._events):
            while rows and rows[0][0] < now - _REVIEW_MS:
                rows.popleft()
        for key, spans in tuple(self._opportunities.items()):
            while spans and spans[0][1] < now - _REVIEW_MS:
                spans.popleft()
            if not spans:
                del self._opportunities[key]

    @property
    def omitted(self):
        # A brief animation can obscure the buttons. Keep completed spans
        # for review, but never add invisible time to a later observation.
        return {key: round(max(end-start for start, end in spans))
                for key, spans in self._opportunities.items()}

    def record_confirmation(self, now, cast):
        key = cast["actor"] + " " + cast["action"]
        self.confirmed[key] += 1
        self._events.append((now, "confirmed", key))
        skill = cast["actor"] + " E" if cast["action"] == "长按E" else key
        self._opportunities.pop(skill, None)
        self._lit.pop(skill, None)

    def observe_available(self, now, party, snapshot, planned, cooldowns):
        """Only report stable unused opportunities. They never authorize input."""
        checks = snapshot.extra.get("checks") or {}
        active = snapshot.active_slot
        if planned is None or any(checks.get(k) for k in ("settling","buttons_dim","dodging")):
            self._lit.clear()
            return
        seen = {}
        for slot, actor in party.items():
            for code in ("E","Q"):
                key = actor + " " + code
                if (actor,code) in planned or cooldowns.get(actor,{}).get(code):
                    self._opportunities.pop(key, None)
                    continue
                if slot == active:
                    ready = snapshot.skill_ready if code == "E" else snapshot.burst_ready
                    if not ready or checks.get(code.lower()+"_cd"):
                        continue
                elif code != "Q" or slot not in (snapshot.burst_ready_slots or ()):
                    continue
                start, last = self._lit.get(key, (now,now))
                if not 0 <= now-last <= 350:
                    start = now
                seen[key] = start, now
                if now-start >= 600:
                    spans = self._opportunities.setdefault(key, deque(maxlen=16))
                    if spans and spans[-1][0] == start:
                        spans[-1] = start, now
                    else:
                        spans.append((start, now))
        self._lit = seen

    def recent(self, now):
        self._trim(now)
        attempts, casts = Counter(), Counter()
        adjusted = 0
        for _, kind, key in self._events:
            if kind == "issued":
                attempts[key] += 1
            elif kind == "confirmed":
                casts[key] += 1
            else:
                adjusted += 1
        samples = [(t, drop) for t, drop, _ in self._health if drop is not None]
        bosses = [hp for _, _, hp in self._health if hp is not None]
        result = dict(window_s=min(_REVIEW_MS, max(0,now-self.started))/1000,
                      issued=dict(attempts), confirmed=dict(casts), adjustments=adjusted,
                      comparable_samples=len(samples),
                      samples_with_hp_loss=sum(drop > 0 for _, drop in samples))
        if samples:
            result.update(last_comparison_ms=round(now-samples[-1][0]),
                          comparison_span_ms=round(samples[-1][0]-samples[0][0]))
        if bosses:
            result.update(boss_first_percent=bosses[0], boss_last_percent=bosses[-1])
        if self._shield and 0 <= now-self._shield[-1][0] <= MAX_GAP_MS:
            result.update(shield_first_percent=self._shield[0][1],
                          shield_last_percent=self._shield[-1][1],
                          shield_span_ms=round(self._shield[-1][0]-self._shield[0][0]))
        return result

    def observe(self, now, slot, cue, reading, action):
        if self.started is None:
            self.started = now
        self._trim(now)
        if slot == self.candidate and slot != self.last_slot:
            self.switches += int(self.last_slot is not None)
            self.last_slot = slot
        self.candidate = slot
        if reading:
            stamp = round(now) - reading["age_ms"]
            if self.last_sample is None or stamp > self.last_sample + 2:
                self.last_sample = stamp
                self.latest = reading
                hp = reading.get("boss_percent")
                shield = reading.get("shield_percent")
                if hp is not None and type(shield) is int and 0 < shield <= 100:
                    if self._shield and stamp-self._shield[-1][0] > MAX_GAP_MS:
                        self._shield.clear()
                    if not self._shield:
                        self.shield_epoch += 1
                    self._shield.append((stamp, shield))
                else:
                    self._shield.clear()
                drop = reading.get("drop_pp") if reading.get("compared_count") else None
                self._health.append((stamp, drop, hp))
                if hp is not None:
                    if self.first_boss is None:
                        self.first_boss = hp
                    self.last_boss = hp
                if reading.get("compared_count") and reading.get("drop_pp") is not None:
                    self.comparisons += 1
                    self.drops += int(reading["drop_pp"] > 0)
        if action and action != self.last_action and action[2] >= self.started-1:
            self.last_action = action
            verb = action[1] if not action[1].isdigit() else "切人"
            self.attempts[verb] += 1
            self._events.append((now, "issued", action[0]+" "+verb))
        if cue.get("confirmed"):
            self.record_confirmation(now, cue["confirmed"])
        if cue.get("adjustment"):
            self._events.append((now, "adjustment", ""))
        self.adjusted += int(bool(cue.get("adjustment")))
        for item in cue.get("decisions", ()):
            self.decisions[item["actor"] + " " + item["decision"]] += 1

    def summary(self, now):
        if self.started is None:
            return {}
        result = dict(recent=self.recent(now), observed_s=round((now-self.started)/1000,1),
                      issued=dict(self.attempts), confirmed=dict(self.confirmed),
                      slot_changes=self.switches, adjustments=self.adjusted,
                      comparable_samples=self.comparisons, samples_with_hp_loss=self.drops)
        if self.last_sample is not None and 0 <= now-self.last_sample <= 750:
            result.update({k:self.latest[k] for k in ("visible_count","lowest_hp") if k in self.latest})
        if self.first_boss is not None:
            result.update(boss_first_percent=self.first_boss, boss_last_percent=self.last_boss)
        if self.simulation:
            result["simulation"] = self.simulation
        if self.decisions:
            result["execution_checks"] = dict(self.decisions)
        if self._opportunities:
            result["unplanned_ready_ms"] = self.omitted
        return result

    def shield_unchanged(self, checks):
        return (checks.get("shield_state") == "present" and bool(self._shield)
                and (checks.get("shield_percent") or 0) >= self._shield[0][1])

    def shield_stalled(self, now):
        if (self.started is None or now-self.started < _REVIEW_MS or not self._shield
                or not 0 <= now-self._shield[-1][0] <= MAX_GAP_MS):
            return False
        start, first = self._shield[0]
        end, last = self._shield[-1]
        if end-start < _REVIEW_MS/2 or last < first:
            return False
        # Ignore casts before the shield appeared and jumps without a strike.
        attempts = sum(1 for stamp, kind, key in self._events if start <= stamp <= end
                       and kind == "issued" and not key.endswith((" 切人", " 起跳")))
        hp = [value for stamp, _, value in self._health if stamp >= start and value is not None]
        return attempts >= 2 and bool(hp) and hp[0]-hp[-1] < 2

    def needs_review(self, now, *, include_omissions=True):
        # Don't interrupt a real-time loop for a single obscured cast or camera pan.
        if self.started is None or now-self.started < _REVIEW_MS:
            return False
        recent = self.recent(now)
        if recent.get("shield_span_ms", 0) >= _REVIEW_MS / 2:
            # Repeated jump attacks are not skill casts. Don't wait for E/Q
            # confirmations (or seek missing bursts) while stripping a shield.
            return self.shield_stalled(now)
        if include_omissions and recent["issued"]:
            # One long charged attack can cover nearly the whole sample.
            # Split spans must each have passed the multi-frame readiness check.
            if any(ms >= 2000 for ms in self.omitted.values()) or any(
                    key.endswith(" Q") and len(spans) >= 2 for key, spans in self._opportunities.items()):
                return True
        if sum(recent["issued"].values()) < 4:
            return False
        casts = sum(recent["confirmed"].values())
        if recent["adjustments"] >= 4 and not casts:
            return True
        progress = recent.get("boss_first_percent", 0) - recent.get("boss_last_percent", 0)
        return (casts >= 2 and recent["comparable_samples"] >= 6
                and recent["comparison_span_ms"] >= _REVIEW_MS / 2
                and recent["last_comparison_ms"] <= MAX_GAP_MS
                and not recent["samples_with_hp_loss"] and progress < 2)


class CombatDirector:
    """One state owner for stable HUD observations, execution, and bounded replanning."""
    def __init__(self, coach, meter, log, orders=None):
        self.orders = orders
        self.coach, self.meter, self.log = coach, meter, log
        self.report = CombatReport()
        self._worker = None
        self._quick_worker = None
        self.reset()

    def reset(self, *, keep_orders=False):
        if self.orders and not keep_orders:
            self.orders.reset()
        self.report.reset()
        self.observer = CombatObserver()
        self._scope = self._last_checks = self._pending = self._condition = None
        self._condition_offer = None
        self._last_override = ""
        self._mail = SimpleQueue()
        self._quick = SimpleQueue()
        self._sent_quick = False
        self._last_press = {}
        self._hint_until = 0
        self._review_requested = False
        self._attempted = False
        self._shield_attempted = False
        self._review_origin = None
        self._shield_review_epoch = None
        self._shield_warning = False
        self._held_opportunities = None
        self._rules = {}
        self._cycle = 0

    def bind(self, names, context, model):
        scope = (names, context.get("act"), tuple(context.get("enemies") or ()),
                 context.get("star_seconds"), context.get("stage_effect"), model,
                 context.get("team_plan"), context.get("builds"))
        if scope == self._scope:
            return
        self.reset(keep_orders=self._scope is not None and self._scope[:3] == scope[:3])
        self._scope = scope
        from .strategy_reference import strategy_conditions
        self._rules = strategy_conditions(list(names))
        from .element_response import counters, target_event
        self._event = target_event(context.get("enemies"), names)
        self._counters = counters(context.get("enemies"), names)
        self.log.emit("combat_bind",team=names,act=context.get("act"),conditions=bool(self._rules))

    def _review(self, analyst, names, context, now, left):
        if self._pending or not self._mail.empty() or (self._worker and self._worker.is_alive()):
            return
        # One correction for each distinct task, never two concurrent edits.
        stalled = self.report.shield_stalled(now) is True
        if (self._shield_attempted if stalled else self._attempted):
            return
        if not context.get("act") or not (self._review_requested or self.report.needs_review(now)):
            return
        # Support setup alone is not evidence of a failed damage rotation.
        if not self._review_requested and self._cycle < 2:
            recent = self.report.recent(now)
            if recent["adjustments"] < 4 and not recent.get("shield_last_percent"):
                return
        if left is not None and left < 1:
            return
        report = self.report.summary(now)
        omitted = report.get("unplanned_ready_ms", {})
        only_bursts = (not self._review_requested and omitted
                       and all(key.endswith(" Q") for key in omitted)
                       and not self.report.needs_review(now, include_omissions=False))
        if only_bursts:
            signature = (id(self.coach.rotation_token), frozenset(omitted))
            if signature == self._held_opportunities:
                return
        from .online_choice import ask_rotation, burst_review_options, review_bursts, review_shield
        report["estimated_cd_ms"] = self.coach.cooldowns(now)
        previous = self.coach.preview(names)
        if not previous:
            return
        mail = self._mail
        report.pop("simulation", None)  # already in the current request context
        data = dict(context,combat_feedback=dict(report,remaining_s=left,plan=previous[:400]))
        hand = self.coach.review_hand(names)
        if getattr(hand, "shield_block", ()):
            data["combat_feedback"]["previous_shield_block"] = hand.shield_block
        if stalled and not hand:
            return
        shield_only = stalled
        self._shield_review_epoch = self.report.shield_epoch if shield_only else None
        options = ([] if report.get("recent", {}).get("shield_last_percent") and not only_bursts
                   else burst_review_options(hand, report))
        if not options and only_bursts:
            # A reserved or unsafe Q alone must not trigger a full rewrite.
            self._held_opportunities = signature
            return
        if shield_only:
            self._shield_attempted = True
            self._review_requested = False
        else:
            self._attempted = True
        self._review_origin = (self.coach.rotation_token, hand, options, report.get("confirmed", {}),
                               now + min(60000, left*1000) if left is not None else now + 60000)
        if options:
            objective = self.meter.objective_snapshot(now)
            data["combat_feedback"].update({k:objective.get(k) for k in ("defeated","total")})
        budget = min(_REVIEW_BUDGET_S, left) if left is not None else _REVIEW_BUDGET_S
        self.log.emit("combat_review", report=report, remaining_s=left, burst_options=options,
                      shield_block=getattr(hand,"shield_block",()),
                      shield_only=shield_only, budget_s=budget)
        def run():
            from .request_time import RequestTime
            timer = RequestTime("战斗复盘", budget_s=budget)
            start = time.monotonic()
            try:
                # Reuse the streaming stage budget, including validation repair.
                # The existing rotation continues on the frame thread.
                if shield_only:
                    keys = timer.run(review_shield,analyst,list(names),data,hand)
                elif options:
                    keys = timer.run(review_bursts,analyst,list(names),data,hand)
                else:
                    keys = timer.run(ask_rotation,analyst,list(names),data)
                if time.monotonic()-start > budget:
                    raise TimeoutError
                mail.put((previous,keys,now))
                self.log.emit("combat_review_ready", trace=timer.trace,rotation=keys,
                              shield_block=getattr(keys,"shield_block",()),
                              elapsed_ms=round((time.monotonic()-start)*1000))
            except Exception as exc:
                self.log.emit("combat_review_error",reason=type(exc).__name__,trace=timer.trace,
                              error_code=_error_code(exc), budget_s=budget,
                              **_validation_detail(exc),
                              elapsed_ms=round((time.monotonic()-start)*1000))
        self._worker = threading.Thread(target=run, name="theater-combat-review",daemon=True)
        self._worker.start()

    def _quick_check(self,analyst,names,context,now,left):
        # One independent, best-effort hint per encounter. It cannot send keys.
        if self._sent_quick or self._quick_worker and self._quick_worker.is_alive():
            return
        report = self.report.summary(now)
        if (not context.get("act") or report.get("observed_s",0)<4
                or not report.get("issued") or (left is not None and left < 1)):
            return
        from .micro_advice import ask_micro
        payload = dict(report,team=names,enemies=context.get("enemies",[]),remaining_s=left)
        self._sent_quick = True
        mail = self._quick
        def run():
            from .request_time import RequestTime, fast_requests
            budget = _REVIEW_MS/1000 if fast_requests(analyst) else 2
            if left is not None:
                budget = min(budget,left)
            timer = RequestTime("战况速评", budget_s=budget)
            started = time.monotonic()
            try:
                result = timer.run(ask_micro,analyst,payload)
                elapsed = round((time.monotonic()-started)*1000)
                fresh = elapsed <= budget * 1000 and (result!="AIM" or elapsed<=2000)
                if fresh:
                    mail.put((now,result))
                self.log.emit("combat_micro",trace=timer.trace,elapsed_ms=elapsed,
                              advice=result if fresh else "expired", budget_s=budget)
            except Exception as exc:
                self.log.emit("combat_micro_error",reason=type(exc).__name__,
                              error_code=_error_code(exc),trace=timer.trace,budget_s=budget,
                              elapsed_ms=round((time.monotonic()-started)*1000))
        self._quick_worker = threading.Thread(target=run,name="theater-quick-advice",daemon=True)
        self._quick_worker.start()

    def _accept_hint(self, now, cue):
        try:
            stamp, result = self._quick.get_nowait()
        except Empty:
            result,stamp = None,now
        if 0<=now-stamp<=2000:
            if result=="AIM":
                self._hint_until=now+1200
            if result=="REVIEW":
                self._review_requested=True
        elif result=="REVIEW" and 2000 < now-stamp <= _REVIEW_MS and self.report.needs_review(now):
            # An older advisory cannot override newer positive evidence.
            self._review_requested=True
        if now<self._hint_until and not cue.get("blocked"):
            cue["summary"] = "留意对准目标 · "+cue["summary"]

    def _receive(self, names, now, cue, permit):
        try:
            self._pending = self._mail.get_nowait()
        except Empty:
            pass
        if not self._pending:
            return False
        previous, keys, started = self._pending
        if self._shield_review_epoch is not None and (
                self.report.shield_epoch != self._shield_review_epoch
                or not self.report.shield_stalled(now)):
            self._pending = None
            self.log.emit("combat_review_discard",reason="盾条已变化或削盾已恢复")
            return False
        inserted = False
        if self._review_origin:
            token, hand, options, counts, deadline = self._review_origin
            if token is not self.coach.rotation_token or now > deadline:
                self._pending = None
                self.log.emit("combat_review_discard",reason="原手法已更换或超过挑战时限")
                return False
            if hand:
                from .rotation_audit import scheduled_bursts
                added = scheduled_bursts(keys) - scheduled_bursts(hand)
                if (added.intersection(getattr(hand, "q_hold", {}) or {}) or
                        (hand.burst_if and (keys[-1:] != hand[-1:] or
                         tuple(getattr(keys, "burst_if", None) or ()) != tuple(hand.burst_if)))):
                    self._pending = None
                    self.log.emit("combat_review_discard",reason="原有保留爆发约束已变化")
                    return False
                extra = {name + " Q" for name in added}
                pure_append = bool(extra) and [key for key in keys if key not in extra] == hand
                if extra and (added.issubset(options) or pure_append):
                    confirmed = cue.get("confirmed") or {}
                    current_counts = self.report.summary(now).get("confirmed", {})
                    if ((confirmed.get("action") == "Q" and confirmed.get("actor") in added)
                            or any(current_counts.get(key, 0) > counts.get(key, 0) for key in extra)):
                        self._pending = None
                        self.log.emit("combat_review_discard",reason="送审后已确认相关爆发")
                        return False
                    if pure_append:
                        # A full replan may also return an unchanged hand plus Q.
                        # Only its newly scheduled actors can have new grants.
                        keys = _preserve_burst_policy(hand, keys, added if not options else set())
                        if keys is None:
                            self._pending = None
                            self.log.emit("combat_review_discard",reason="补充爆发不能改写原有授权条件")
                            return False
                        inserted = added.issubset(options)
        # A regular hand alone cannot replace a live shield response.
        if cue.get("phase") == "shield":
            from .shield_plan import validate_shield_block
            if not validate_shield_block(getattr(keys, "shield_block", ()), names):
                self._pending = None
                self.log.emit("combat_review_discard",reason="有盾时复核缺少有效破盾动作")
                return False
        if self.coach.same_rotation(names,keys):
            self._pending = None
            self.log.emit("combat_review_discard",reason="动作和时长均未变化")
            return False
        if not 0 <= now-started <= 60000 or previous != self.coach.preview(names):
            self._pending = None
            self.log.emit("combat_review_discard",reason="超时或手法已更新")
            return False
        # A validated insertion fixes an omission in the repeating plan. Its
        # trigger can leave the short HP window while waiting for a safe visit.
        # Actual Q readiness is still checked by the coach at execution time.
        if (not inserted and not self._review_requested and self.report.started is not None
                and not self.report.needs_review(now)):
            self._pending = None
            self.log.emit("combat_review_discard",reason="后续实测已不支持本次改轴")
            return False
        command = cue.get("automation")
        if not permit or not command:
            return False
        if not self.coach.at_cycle_start(command):
            if inserted and self.coach.apply_review_at_visit(names, keys, command):
                self._pending = None
                self.log.emit("combat_review_applied",team=names,rotation=keys,at_visit=True)
                return True
            return False
        self._pending = None
        if self.coach.set_online_rotation(list(names),keys):
            self.log.emit("combat_review_applied",team=names,rotation=keys)
            return True
        return False

    def step(self, frame, snapshot, party, now, verified, auto, context, analyst, progress, live=True):
        from .bgi_conditions import evaluate_condition
        active = snapshot.active_slot
        names = tuple(party.get(i) for i in range(1,5))
        checks = {}
        ready = live and active in party and all(names) and len(set(names))==4
        # Sample once before the coach evaluates the next move. The report
        # must describe the same frame, not a newer asynchronous HP reading.
        reading = self.meter.feedback(now) if ready and verified else {}
        if not isinstance(reading, dict):
            reading = {}
        event = {}
        seen = False
        target = {}
        if ready:
            from .request_time import route_model
            self.bind(names, context, route_model(analyst,"rotation"))
            event = getattr(self, "_event", {})
            track = getattr(self.meter, "track_target", None)
            if track:
                label = event.get("label", "") if verified else ""
                seen = track(label, now) is True and verified
                if label:
                    locate = getattr(self.meter, "target_location", None)
                    location = locate(label, now) if locate else None
                    target = dict(location if isinstance(location, dict) else {}, label=label, prompt=seen)
                    if target.get("state") == "suspected" and not seen:
                        target = dict(label=label, prompt=False, state="unknown")
            self.report.simulation = context.get("simulation")
            checks = dict(self.observer.observe(frame,snapshot,now))
            for field in ("shield_state", "shield_percent", "manual_override", "counter_actors"):
                checks.pop(field, None)
            bar = reading.get("element_bar")
            if (isinstance(bar, dict) and type(reading.get("age_ms")) in (int,float)
                    and 0 <= reading["age_ms"] <= 300 and not reading.get("shield_state")):
                checks["counter_actors"] = getattr(self, "_counters", {}).get(bar.get("element"), ())
            if (type(reading.get("age_ms")) in (int, float) and 0 <= reading["age_ms"] <= 300
                    and reading.get("shield_state") in ("present", "absent")):
                checks["shield_state"] = reading["shield_state"]
                if reading.get("shield_percent") is not None:
                    checks["shield_percent"] = reading["shield_percent"]
            checks.pop("target_hp", None)
            if target:
                checks["special_target"] = target
            if (target.get("state") == "located" and event.get("actors")
                    and not checks.get("counter_actors") and checks.get("shield_state")!="present"):
                checks.update(counter_actors=event["actors"], target_event=event["label"])
            target_hp = single_target_hp(reading)
            if target_hp is not None:
                checks["target_hp"] = target_hp
            if self.orders and verified:
                try:
                    self.orders.update(now, names, context, reading, checks, target, snapshot=snapshot)
                except OSError as exc:
                    self.log.emit("battle_order_error", error=type(exc).__name__)
            override = auto.override_label if auto else ""
            if isinstance(override, str) and override:
                checks["manual_override"] = True
            if override == "玩家闪避":
                checks["dodging"] = True
            elif (override != self._last_override and isinstance(override, str)
                  and override in ("手动切人 1", "手动切人 2", "手动切人 3", "手动切人 4")):
                checks["manual_switch"] = int(override[-1])
            self._last_override = override
            snapshot.extra["checks"] = checks
            if (active,checks) != self._last_checks:
                self.log.emit("combat_checks",slot=active,checks=checks)
                self._last_checks = active,checks
        elif ((getattr(snapshot, "extra", None) or {}).get("checks") or {}):
            checks = dict(snapshot.extra["checks"])
            for field in ("target_hp","shield_state","shield_percent","manual_override","counter_actors",
                          "hold_q","hold_reason","target_event","special_target"):
                checks.pop(field, None)
            snapshot.extra["checks"] = checks
        w,h = frame.size
        icon = frame.crop((round(w*2230/2560),round(h*1286/1440),round(w*2302/2560),round(h*1358/1440)))
        left = self.meter.remaining(now)
        cue = self.coach.update(snapshot,party,now,remaining_s=left,skill_icon=icon)
        cast_events = list(cue.get("cast_events", ()))
        for decision in cue.get("decisions", ()):
            self.log.emit("combat_decision", **decision)
        armed = bool(ready and verified and self.coach.has_rotation(list(names)))
        permit = auto and auto.requested and not auto.override_label
        if self._shield_review_epoch is not None:
            # The current sample joins the report below. Never apply older
            # evidence on the very frame that shows progress or hides the bar.
            permit = permit and self.report.shield_unchanged(checks)
        if armed and self._receive(names,now,cue,permit):
            cue = self.coach.update(snapshot,party,now,remaining_s=left,skill_icon=icon)
            cue["review_applied"] = True
            cast_events.extend(cue.get("cast_events", ()))
        for event_result in cast_events:
            self.log.emit("combat_cast_result", **event_result)
            if self.orders:
                self.orders.last_cast = event_result
                self.orders.publish_at = -float("inf")
        if not ready or not cue.get("automation"):
            self._condition_offer = None
        if ready and cue.get("automation"):
            cmd = cue["automation"]
            prev = self._last_press.get((names[cmd["slot"]-1],cmd["action"]))
            conditions = dict(checks,party=party,bgi_conditions=self._rules,
                              t=(now-self.report.started)/1000 if self.report.started is not None else 0,
                              since=(now-prev)/1000 if prev is not None else None)
            why = evaluate_condition(cmd,snapshot,conditions)
            if cmd["action"] == "Q" and checks.get("hold_q") in (0, cmd["slot"]):
                why = checks["hold_reason"]
            # A local conditional action can remain impossible indefinitely.
            # Never waive its predicate. Defer only this unissued occurrence
            # after continuous verified samples, and recheck the next frame.
            token = (cmd["cycle"], cmd["step"], cmd["slot"], cmd["action"], why)
            guarded = self._rules.get("rules", {}).get(party.get(active), {}).get(cmd["action"])
            if not (why and guarded and armed and auto and auto.enabled and not auto.override_label):
                self._condition_offer = None
            elif (not self._condition_offer or self._condition_offer[0] != token
                    or not 0 < now - self._condition_offer[2] < 400):
                self._condition_offer = (token, now, now)
            else:
                start = self._condition_offer[1]
                self._condition_offer = (token, start, now)
                limit = 300 if left is not None and 0 < left <= 3 else 750
                if now - start >= limit and self.coach.defer_condition(cmd):
                    cue["adjustment"] = f"{party[active]} {cmd['action']}条件未满足，本轮暂缓"
                    self._condition_offer = None
            if why:
                self.coach.withdraw_offer()
                cue.update(automation=None,blocked=why,summary=cue.get("adjustment") or why)
                if why != self._condition:
                    self.log.emit("condition_block",reason=why)
            self._condition = why
        if cue.get("adjustment"):
            self.log.emit("rotation_adjust",reason=cue["adjustment"],message=progress)
        if cue.get("confirmed"):
            self.log.emit("skill_confirmed", **cue["confirmed"])
            # A burst may briefly hide the objective. Keep the same team's
            # confirmed cast in the report without re-enabling any input.
            if not armed and ready and self.report.started is not None:
                self.report.record_confirmation(now, cue["confirmed"])
        if auto:
            auto.frame(party,active,cue.get("automation"),now,armed,cue.get("in_progress"))
        if armed:
            self.report.observe(now,active,cue,reading,auto.last_action if auto else None)
            stalled = checks.get("shield_state") == "present" and self.report.shield_stalled(now)
            if stalled:
                cue["summary"] = "敌盾未降 · 请贴近或辅助破盾 · " + cue["summary"]
                if not self._shield_warning:
                    self.log.emit("shield_stalled",recent=self.report.recent(now))
            self._shield_warning = stalled
            self.report.observe_available(now, party, snapshot, self.coach.planned_skills(), self.coach.cooldowns(now))
            if auto and auto.last_action:
                actor,key,stamp = auto.last_action
                self._last_press[actor,key] = stamp
            cmd = cue.get("automation") or {}
            if cmd.get("cycle",0)>self._cycle:
                if self._cycle:
                    self.log.emit("combat_round",cycle=self._cycle,report=self.report.summary(now))
                self._cycle = cmd["cycle"]
            if auto and auto.enabled and not auto.override_label:
                self._quick_check(analyst,names,context,now,left)
                self._accept_hint(now,cue)
                # A star deadline is not the end of the encounter. Budget
                # reviews against the independently verified stage clock.
                objective = self.meter.objective_snapshot(now) if hasattr(self.meter, "objective_snapshot") else {}
                stage_left = objective.get("stage_remaining_s") if isinstance(objective, dict) else None
                self._review(analyst,names,context,now,stage_left if type(stage_left) is int else left)
        if event and verified:
            label = event.get("label")
            actors = event.get("actors", ())
            slots = "/".join(f"{names.index(n)+1}号{n}" for n in actors)
            lead = ""
            if label:
                state = target.get("state")
                if state == "located":
                    lead = f"{label}已定位 {target['x']:.0%}/{target['y']:.0%}"
                elif state == "suspected":
                    points = target["candidates"]
                    side = "、".join(dict.fromkeys("左" if p["x"]<.4 else "右" if p["x"]>.6 else "中" for p in points))
                    lead = f"疑似{label} {target['count']}处 · {side} · 手动核对"
                else:
                    lead = label + ("提示已见" if seen else "待确认")
                    lead += " · 缺模板" if state == "no_template" else " · 未定位"
                if event.get("element"):
                    lead += " · " + (slots or "缺对应元素")
                lead += " · "
            cue["counter_tip"] = lead + event["cue"]
        if (ready and checks.get("counter_actors") and not checks.get("target_event")
                and reading.get("element_bar") and not checks.get("manual_override")
                and not checks.get("buttons_dim") and not checks.get("flight_controls")
                and not checks.get("settling") and not cue.get("in_progress")):
            from .element_response import counter_tip
            tip = counter_tip(reading["element_bar"], checks["counter_actors"], names, active, snapshot,
                              allow_burst=checks.get("hold_q") not in (0, active))
            if not auto or not auto.requested:
                cue.update(summary=tip, steps=[], active=-1, manual_counter=True)
            else:
                cue["counter_tip"] = tip
        return cue
