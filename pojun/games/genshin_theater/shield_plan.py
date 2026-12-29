"""Validated online shield branch. The HUD authorizes each physical input separately."""
from __future__ import annotations

import re


def validate_shield_block(raw, team):
    if (not isinstance(raw, (tuple, list)) or not 2 <= len(raw) <= 4
            or not isinstance(raw[0], str) or not raw[0] or raw[0] not in team):
        return ()
    for action in raw[1:]:
        if not isinstance(action, str):
            return ()
        if action == "下落攻击":
            continue
        match = re.fullmatch(r"(?:普攻|重击)@((?:[0-9]|10)(?:\.[0-9]{1,2})?)", action)
        if not match or not .2 <= float(match[1]) <= 10:
            return ()
    return tuple(raw)


class ShieldPhase:
    """Transient cursor separate from the main hand and cooldown accounting.

    'present' and 'absent' are debounced by the meter. Missing frames cannot
    authorize a plunge or announce a break. A key receipt proves dispatch only.
    """
    # Timing bounds in ms. A late mouse click would become a ground attack.
    RISE_MS = 420
    CLICK_LIMIT_MS = 850
    RECOVERY_MS = 580
    GAP_MS = 300
    LOST_MS = 1100

    def __init__(self):
        self.active = False
        self.probing = True
        self.first_frame = None
        self.sequence = 0
        self.last_seen = self.last_frame = None
        self.index = 1
        self.sent = self.offer = None
        self.origin = None
        self.blocked_origin = None
        self.attempts = 0
        self.resume_at = 0

    def _clear(self):
        self.sequence += 1
        self.sent = self.offer = self.origin = None
        self.attempts = 0

    def interrupt(self, now):
        if self.active:
            self._clear()
            self.resume_at = now + self.RECOVERY_MS

    def acknowledge(self, slot, action, now):
        if self.offer != (slot, action):
            return False
        self.offer = None
        self.sent = (action, now)
        self.attempts += 1
        return True

    def observe(self, state, now):
        """Return a transition event, or an empty string if unchanged."""
        self.offer = None
        if self.active and self.last_frame is not None and now-self.last_frame > self.GAP_MS:
            self.interrupt(now)
        self.last_frame = now
        if self.first_frame is None:
            self.first_frame = now
        if state in ("present", "absent") or now-self.first_frame >= self.GAP_MS:
            self.probing = False
        if state == "present":
            self.last_seen = now
            if not self.active:
                self.active = True
                self.blocked_origin = None
                self.index = 1
                self.resume_at = now
                self._clear()
                return "进入破盾"
        elif self.active and (state == "absent" or now-self.last_seen >= self.LOST_MS):
            self.active = False
            self._clear()
            return "盾条消失，进入输出" if state == "absent" else "盾条失去跟踪，恢复常规手法"
        return ""

    def cue(self, block, slot, active, checks, now, cycle):
        actor = block[0]

        def display(label, command=None, running=None):
            return dict(phase="shield", summary=f"破盾 · {slot}号 {actor} · {label}",
                        steps=[dict(name=f"{slot} {actor}", action=label, element="", burst_ready=False)],
                        active=0, automation=command, in_progress=running)

        def command(action, seconds=0.):
            # Negative tokens are local to this phase and never index the main plan.
            return dict(cycle=cycle, step=-self.sequence-1, slot=slot, action=action,
                        duration=seconds, phase="shield")

        def issue(action, seconds=0., retry=False):
            self.offer = slot, action
            cmd = command(action, seconds)
            if retry:
                cmd["retry_ready"] = True
            return display(action, cmd)

        if checks.get("shield_state") != "present":
            if self.sent:
                self.interrupt(now)
            return display("核对盾条")
        if now < self.resume_at:
            return display("核对动作")
        if self.blocked_origin is not None:
            if active == self.blocked_origin:
                return display(f"切换未确认，请手动切到{slot}号")
            self.blocked_origin = None
        action, stamp = self.sent or (None, now)
        elapsed = now-stamp
        if action == "切人":
            if active == slot:
                self._clear()
                return display("已切入")
            if active != self.origin or elapsed > 1250:
                if active == self.origin and self.attempts >= 2:
                    self.blocked_origin = active
                self.interrupt(now)
                return display("切换未确认")
            if self.attempts < 2 and elapsed >= 750 and not checks.get("switch_cd"):
                return issue("切人", retry=True)
            return display("核对切人")
        if active != slot:
            if self.sent:
                self.interrupt(now)
                return display("角色已变化")
            if checks.get("switch_cd"):
                return display("切人冷却")
            self.origin = active
            return issue("切人")

        move, _, duration = block[self.index].partition("@")
        seconds = float(duration or 0)
        if action is None:
            return issue("起跳" if move == "下落攻击" else move, seconds)
        if action == "起跳":
            if elapsed > self.CLICK_LIMIT_MS:
                self.interrupt(now)
                return display("下落窗口已过")
            if elapsed < self.RISE_MS:
                return display("起跳中")
            return issue("下落攻击")
        if action == "下落攻击":
            if elapsed < self.RECOVERY_MS:
                return display("下落后核对盾条")
        elif elapsed < seconds*1000:
            running = command(action, seconds)
            running.update(remaining=seconds-elapsed/1000)
            return display(f"{action} 剩 {running['remaining']:.1f} 秒", running=running)
        self._clear()
        self.index = self.index+1 if self.index+1 < len(block) else 1
        return display("复核削盾进度")
