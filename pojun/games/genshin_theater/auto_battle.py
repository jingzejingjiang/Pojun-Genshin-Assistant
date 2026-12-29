"""F8 controls user intent. Only fresh, validated combat frames permit input."""
from __future__ import annotations

import math
import threading
import time

_OVERRIDES = {
    "SPACE": "手动跳跃",
    "SHIFT": "玩家闪避", "RMB": "玩家闪避", "LMB": "手动普攻",
    "E": "手动 E", "Q": "手动 Q",
    **{str(slot): f"手动切人 {slot}" for slot in range(1, 5)},
}


class AutoBattle:
    def __init__(self, backend, coach, diagnostics, clock=time.monotonic):
        self.backend, self.coach, self.diag = backend, coach, diagnostics
        self.clock = clock
        self.lock = threading.RLock()
        self.enabled = False
        self.requested = False
        self.status = "F8 自动战斗"
        self.seen = -math.inf
        self.party = ()
        self.hold = None
        self._attack = None
        self._down_at = 0.
        self._clear()

    def _clear(self):
        self._shield_hold = False
        self.previous = None
        self.since = self.next_at = self.until = 0.
        self.attempts = 0
        self.order = None
        self.repeat = False
        self.through = 0.
        self.started = 0.
        self.burst_until = 0.
        self.suspended = False
        self.resume_until = 0.
        self.manual_until = 0.
        self.mouse_until = 0.
        self.override_label = ""
        self._manual_key = ""
        self.skips = 0
        self.last_action = None
        self._stable_slot = None
        self._stable_at = -math.inf
        self._switch_origin = None

    def gap_summary(self, now_ms):
        with self.lock:
            if not self.enabled or not self.last_action:
                return ""
            actor, action, issued = self.last_action
            if not 0 <= now_ms - issued <= 4500:
                return ""
            detail = "核对剩余动作" if action in ("普攻", "重击") or action.isdigit() else "核对冷却"
            return f"{actor} · 已按{action} · {detail}"

    def _end_attack(self, reason):
        """Report actual successful button-downs, not estimated hits."""
        if self._attack is not None and self.hold != "LMB":
            attack, self._attack = self._attack, None
            self.diag.emit("auto_attack_segment", reason=reason, **attack)

    def _yield_to_user(self, now):
        read = getattr(self.backend, "manual_action", None)
        key = read() if read else ""
        if isinstance(key, str) and key in _OVERRIDES:
            self._switch_origin = None
            self.override_label = _OVERRIDES[key]
            release_hold = bool(self.hold and (key != "LMB" or self.hold == "LMB"))
            if key != self._manual_key:
                note = getattr(self.coach, "manual_flight_input", None)
                if callable(note):
                    note()
                released_key = self.hold if release_hold else ""
                self.diag.emit("auto_yield", reason=self.override_label, key=key,
                               released=released_key)
                if key == "Q":
                    self.coach.note_manual_burst(now * 1000)
            self._manual_key = key
            if key == "LMB":
                # A player tapping attack owns the mouse. Resume keyboard moves
                # in a gap without cancelling an existing dodge or skill grace.
                self.mouse_until = now+.35
                self.manual_until = max(self.manual_until,now+.025)
            else:
                self.manual_until = now + (.30 if key in ("SHIFT", "RMB") else .55)
            if key == "Q":
                self.burst_until = now + 4.4
            self.repeat = False
            if release_hold and not self._release():
                return True
        elif self._manual_key:
            if self._manual_key!="LMB":
                self.manual_until = max(self.manual_until, now + .20)
            self._manual_key = ""
        if now < self.manual_until:
            self.status = self.override_label + " · 自动接续"
            return True
        if self.manual_until:
            self.diag.emit("auto_yield_end", reason=self.override_label)
            self.manual_until = 0.
            self.override_label = ""
            self.status = "核对队伍 · F8 停" if self.suspended else "自动中 · F8 停"
        return False

    def _release(self, *, hud_gap=False):
        try:
            self.backend.release_all()
        except Exception:
            self.requested = False
            self.enabled = False
            self.repeat = False
            self.override_label = ""
            self.status = "请松开按键 · 自动已停"
            self.diag.emit("auto_stop", reason="按键释放失败")
            return False
        key, self.hold = self.hold, None
        self._shield_hold = False
        if key == "LMB" and self._attack is not None:
            held = max(0., (self.clock() - self._down_at) * 1000)
            self._attack["held_ms"] += round(held)
            if self._attack["action"] == "重击":
                if hud_gap:
                    self.coach.charge_released(self._down_at * 1000, held, hud_gap=True)
                    self.previous = None
                else:
                    self.coach.charge_released(self._down_at * 1000, held)
                self._end_attack("队伍栏暂隐" if hud_gap else "松开重击")
            elif self.previous != (self._attack["cycle"], self._attack["step"], self._attack["slot"], "普攻"):
                self._end_attack("连击结束")
        return True

    def stop(self, reason="", *, capture_gap=False):
        with self.lock:
            if self.previous and self.previous[1] < 0:
                self.coach.manual_flight_input()
            self.enabled = False
            self.party = ()
            self.seen = -math.inf
            self.status = (("自动已开 · " + (reason or "暂缓输入")) if self.requested
                           else ("已停 · " + reason) if reason else "F8 自动战斗")
            self._clear()
            released = self._release(hud_gap=capture_gap)
            self._end_attack(reason or "暂停输入")
            if released:
                self.diag.emit("auto_pause" if self.requested else "auto_stop", reason=reason or "暂停输入")

    def tick(self, toggle=False, visible=True, cancel=False):
        """UI timer owns the stop switch and key release, even on a stalled grab."""
        with self.lock:
            now = self.clock()
            if toggle and self.requested:
                self.requested = False
                self.stop()
                self.diag.emit("auto_switch", active=False)
                return
            if toggle and visible and not cancel:
                self.requested = True
                self.status = "自动已开 · 核对战斗"
                self.diag.emit("auto_switch", active=True)
            if cancel or not visible:
                if self.enabled or self.hold:
                    self.stop()
                self.party = ()
                self.seen = -math.inf
                return
            if self.hold and (not self.enabled or now >= self.until):
                if not self._release():
                    return
            if self.requested and not self.enabled:
                if now - self.seen > .32 or not self.party:
                    return
                if not self.backend.ready():
                    self.stop(self.backend.last_error or "检查前台权限")
                    return
                self._clear()
                self.order = self.party
                self.enabled = True
                self.started = now
                self.status = "自动中 · F8 停"
                self.diag.emit("auto_start")
            if not self.enabled:
                return
            if now - self.seen > .40:
                self.stop("核对新画面", capture_gap=True)
            elif not self.backend.ready():
                self.stop(self.backend.last_error or "失焦")
            elif self._yield_to_user(now) or self.suspended:
                return
            elif self.repeat and not self.hold and now >= max(self.next_at,self.mouse_until) and now < self.through:
                if self._press("LMB", now, .05):
                    if self._attack is not None:
                        self._attack["presses"] += 1
                    self.next_at = self._down_at + .18

    def _press(self, key, now, duration):
        try:
            self.backend.down(key)
            self.hold = key
            self._down_at = self.clock()
            self.until = self._down_at + duration
            return True
        except Exception as exc:
            reason = getattr(self.backend, "last_error", "") or "输入失败"
            if self.backend.ready() and self._yield_to_user(self.clock()):
                return False
            self.stop(reason)
            self.diag.emit("auto_error", reason=type(exc).__name__)
            return False

    def frame(self, party, active, cue, now_ms, verified, running=None):
        """Called only on the capture thread, immediately after coach.update()."""
        with self.lock:
            now = self.clock()
            frame_ms = now_ms
            fresh = 0 <= now - now_ms / 1000. < .32
            valid = (verified and set(party) == {1,2,3,4} and len(set(party.values())) == 4
                     and active in party and fresh)
            self.party = tuple(sorted(party.items())) if valid else ()
            same_attack = bool(running and running.get("action") == "普攻"
                               and running.get("slot") == active and self.attempts
                               and not (self._attack and self._attack.get("count"))
                               and self.previous == (running.get("cycle"), running.get("step"), active, "普攻"))
            # A meter dropout can leave the HUD and current attack visible.
            # Stop all input immediately but retain this exact verified segment
            # for the same bounded recovery window as a transient HUD gap.
            if (self.enabled and not verified and fresh and same_attack
                    and tuple(sorted(party.items())) == self.order):
                self.coach.pause_input()
                self.lost(animation=True)
                return
            if (self.enabled and verified and active not in party
                    and tuple(sorted(party.items())) == self.order and 0 <= now - now_ms/1000 < .32):
                self.lost(animation=True)
                return
            if self.enabled and self.suspended and now < self.resume_until and not valid:
                self.seen = now
                return
            if not valid or (self.enabled and self.order != self.party):
                if self.enabled:
                    self.stop("战斗信息变化")
                return
            self.seen = now
            if not self.enabled:
                return
            stable = self._stable_slot == active and 0 < now-self._stable_at < .20
            self._stable_slot, self._stable_at = active, now
            if self.suspended:
                if now >= self.resume_until:
                    self.stop("战斗画面中断")
                    return
                self.suspended = False
                self.diag.emit("auto_resume", slot=active)
                self.status = "自动中 · F8 停"
                self.next_at = now + .07
                return
            if not self.backend.ready():
                self.stop(self.backend.last_error or "失焦")
                return
            if self._yield_to_user(now):
                self._stable_slot = None
                return
            if self._shield_hold and not (running and running.get("phase") == "shield"
                                          and running.get("slot") == active):
                self.repeat = False
                if not self._release():
                    return
            if (running and running.get("landed") is True and self.hold == "LMB"
                    and running.get("action") == "重击" and running.get("slot") == active
                    and self.previous == (running.get("cycle"), running.get("step"), active, "重击")):
                self._release()
                return
            if self.previous and active != self.previous[2] and self.previous[3] != "切人":
                self.repeat = False
                if self.hold:
                    self._release()
            if self.repeat and (not running or running["slot"] != active or running["action"] != "普攻"
                                or ("step" in running and not same_attack)):
                self.repeat = False
            if (not self.repeat and not self.hold and same_attack
                    and .1 < running.get("remaining",0) <= 10):
                self.repeat = True
            if self.repeat and same_attack and 0 < running.get("remaining",0) <= 10:
                self.through = now_ms / 1000 + running["remaining"]
            if not cue:
                return
            slot, action, span = cue["slot"], cue["action"], cue["duration"]
            if action in ("普攻","重击","起跳","下落攻击") and now<self.mouse_until:
                return
            shield = cue.get("phase") == "shield"
            if shield or action in ("起跳","下落攻击"):
                if (not shield or self.coach.shield_offered(slot, action) is not True
                        or action not in ("起跳","下落攻击","切人","普攻","重击")
                        or (action in ("起跳","下落攻击") and span != 0)):
                    return
            # Counted attacks are expanded by the coach. The executor accepts
            # only one fresh click per step, never a loop supplied by the model.
            tap = (action == "普攻" and type(cue.get("count")) is int
                   and cue["count"] == 1 and span == 0)
            if (slot not in party or action not in ("切人", "E", "Q", "普攻", "重击", "长按E", "退出飞行", "起跳", "下落攻击")
                    or (action == "退出飞行" and (span != 0 or self.coach.flight_exit_offered(slot) is not True))
                    or isinstance(span, bool) or not isinstance(span, (int,float)) or not 0 <= span <= 10
                    or ("count" in cue and not tap)
                    or (action in ("普攻", "重击", "长按E") and span < .2 and not tap)
                    or ((slot == active) == (action == "切人"))):
                self.stop("步骤需复核")
                return
            token = (cue["cycle"], cue["step"], slot, action)
            if tap and self.previous == token and self.attempts:
                return
            switch_retry = action == "切人" and cue.get("retry_ready") is True
            # A retry offer is never a fresh command after a pause, manual
            # override or re-arm. Match the original dispatch and its source.
            if switch_retry and not (self.previous == token and self.attempts == 1
                                     and self._switch_origin == active and stable
                                     and frame_ms - self._down_at * 1000 >= 750):
                return
            chained = False
            if token != self.previous:
                # Only fast-track a verified continuation of our last command.
                chained = (stable and self.previous is not None and self.attempts
                           and self.previous[2] == slot == active and action != "切人" and not self.override_label
                           and self.previous[0] == cue["cycle"]
                           and ((self.previous[3] == "切人" and self.previous[1] == cue["step"])
                                or self.previous[1]+1 == cue["step"]))
                if self.previous and self.attempts:
                    self.skips = 0
                self._end_attack("进入下一步")
                self.previous, self.since, self.attempts = token, now, 0
                if action == "切人":
                    # A foreground pause clears the input state, but the coach
                    # still owns this exact step. Recover its press count only,
                    # never the early-retry authorization or previous key hold.
                    lookup = getattr(self.coach, "switch_attempts", None)
                    count = lookup(slot) if callable(lookup) else None
                    if type(count) is int and count > 0:
                        self.attempts = count
                self.repeat = False
                if not chained:
                    return
            if self.hold or now < self.next_at or (not chained and now-self.since < .040):
                return
            retry = switch_retry or (cue.get("retry_ready") is True and action in ("E","Q","退出飞行") and stable
                     and self.attempts == 1 and now - self._down_at >= .55)
            if self.attempts and ((now < self.through and not retry) or self.repeat):
                return
            if self.attempts >= 2:
                if self.skips < 3 and self.coach.skip_unconfirmed(slot, action, now_ms) is True:
                    self.skips += 1
                    self.previous = None
                    self.diag.emit("auto_skip", slot=slot, action=action, reason="两次未确认，继续下一步")
                    return
                self.stop("未确认动作")
                return
            key = {"切人":str(slot), "普攻":"LMB", "重击":"LMB", "长按E":"E", "退出飞行":"E",
                   "起跳":"SPACE", "下落攻击":"LMB"}.get(action,action)
            seconds = span if action in ("重击", "长按E") else .06
            previous_down = self.last_action[2] / 1000 if self.last_action else None
            if not self._press(key, now, seconds):
                return
            self._shield_hold = shield and action == "重击"
            now = self._down_at
            now_ms = now * 1000
            if key == "LMB":
                self._attack = dict(slot=slot, action=action, cycle=cue["cycle"], step=cue["step"],
                                    duration=span, presses=1, held_ms=0)
                if tap:
                    self._attack["count"] = 1
            self.attempts += 1
            self._switch_origin = active if action == "切人" and self.attempts == 1 else None
            self.last_action = (party[slot], action if action != "切人" else str(slot), round(now*1000))
            self.burst_until = now + 4.4 if action == "Q" else 0.
            self.repeat = action == "普攻" and not tap
            self.through = now + (span if span else 1.25)
            self.next_at = now + (.18 if self.repeat else .24)
            self.diag.emit("auto_action", action=action, slot=slot, duration=span, actor=party[slot],
                           offer_to_down_ms=round((now-self.since)*1000),
                           frame_to_down_ms=round(now_ms-frame_ms),
                           since_previous_ms=round((now-previous_down)*1000) if previous_down else None,
                           retry_ready=retry,
                           cooldown_ms=self.coach.cooldowns(now_ms),
                           cycle=cue["cycle"], step=cue["step"], attempt=self.attempts)
            try:
                if self.coach.acknowledge_action(slot, action, now_ms) is False:
                    self.stop("动作提示已变化")
            except Exception:
                self.stop("动作确认异常")
                raise

    def lost(self, *, animation=False):
        with self.lock:
            self.party = ()
            now = self.clock()
            if animation and self.enabled:
                self._stable_slot = None
                self._switch_origin = None
                if not self.suspended:
                    # A switch or camera motion can briefly hide the party.
                    # Keep the original deadline even as new gap frames arrive.
                    self.resume_until = max(self.burst_until, now + 2.)
                    self.suspended = True
                    self.repeat = False
                    self.status = "核对队伍 · F8 停"
                    self.diag.emit("auto_suspend", reason="队伍栏暂不可见")
                    if not self._release(hud_gap=True):
                        return
                if now < self.resume_until:
                    self.seen = now
                    return
            self.seen = -math.inf
            if self.enabled or self.hold:
                self.stop("战斗画面中断")
