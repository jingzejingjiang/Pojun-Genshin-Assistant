"""Display-only advice. A note cannot become an automatic action."""
import json
import os
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class RotationDisplay:
    """Status for one four-person plan. Timers measure serial gateway calls only."""
    timer: object
    team_timer: object
    phase: str
    error: str = ""

    @property
    def trace(self):
        return self.timer.trace

    @property
    def created(self):
        return self.timer.created

    @property
    def state(self):
        total, start = self.timer.state
        if self.team_timer is not None and self.team_timer is not self.timer:
            previous = self.team_timer.state[0]
            if previous is not None:
                total = previous + (total or 0.)
        return total, start

    def text(self):
        total, start = self.state
        if total is None:
            return self.phase
        if start is not None:
            total += max(0, time.monotonic() - start)
        return f"{self.phase} · 共{total:.1f}秒"


def rotation_display(step, session, previous):
    """Resolve background changes even when the menu OCR mailbox is idle."""
    if (not step.in_combat and step.stage_label not in ("已选阵容", "配队")) or len(step.squad) != 4:
        return None
    rotation = getattr(session, "_rotation_timer", None)
    if not isinstance(rotation, tuple) or rotation[0] is not session._rotation_for:
        # A valid inline hand has only one gateway call.
        if (step.stage_label == "配队" and step.request_timer is not None
                and step.request_timer.state[0] is not None and session._coach.has_rotation(step.squad)):
            return RotationDisplay(step.request_timer, None, "手法可用")
        return None
    names, timer = rotation
    if set(step.squad) != set(names):
        return None
    team_timer = previous.team_timer if previous and previous.timer is timer else getattr(timer, "team_timer", None)
    if step.stage_label == "配队" and step.request_timer is not None:
        team_timer = step.request_timer
    preview = session._guide_preview
    error = session._rotation_error
    if error:
        phase = error.removeprefix("在线").replace(" · F9 重试", "")
        if step.in_combat or step.stage_label == "已选阵容":
            phase += " F9" if "F9" in error else ""
    elif session._coach.has_rotation(step.squad):
        if step.in_combat:
            return None
        phase = "手法可用"
    elif preview and preview[0] is names:
        phase = "草案未校验"
    else:
        phase = "补手法中" if team_timer else "手法规划中"
    return RotationDisplay(timer, team_timer, phase, error)


def clean_lines(lines):
    if not isinstance(lines,(list,tuple)) or not 1 <= len(lines) <= 3:
        return ()
    if not all(isinstance(s,str) and 0 < len(s.strip()) <= 40 and s.isprintable() for s in lines):
        return ()
    return tuple(s.strip() for s in lines)


class GuidedRotation(list):
    def __init__(self, keys, lines, burst_if=None):
        super().__init__(keys)
        self.guide = clean_lines(lines)
        self.burst_if = burst_if
        self.shield_block = ()


class SessionGuide:
    """Optional single-encounter note scoped to this control center."""
    def __init__(self,path):
        self.data = {}
        self.lobby = True
        try:
            d = json.loads(path.read_text("utf-8-sig"))
            if (d.get("parent") == os.getppid() and isinstance(d.get("act"),int)
                    and d["enemies"] and isinstance(d["enemies"],list)
                    and isinstance(d["teams"],list) and isinstance(d["expires"],int)):
                self.data = d
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            pass

    def lines(self, step, session):
        d = self.data
        lobby = step.stage_label == "待命" and self.lobby
        waiting = (step.stage_label in ("在线识图","在线错误") and
                   bool((step.partner or {}).get("battle")) and not step.squad)
        if step.stage_label not in ("待命","等待画面",""):
            self.lobby = False
        if not lobby and not waiting and not step.in_combat and step.stage_label not in ("已选阵容","配队"):
            return ()
        party = step.squad
        ctx = session._battle_context
        if len(party)==4 and session._coach.has_rotation(party):
            render = getattr(type(session._coach), "guide_for", None)
            guide = render(session._coach,party) if render else session._coach.guide
            if guide:
                return guide
        current = getattr(session, "_rotation_for", ())
        if current and set(party) == set(current):
            hint = getattr(session, "_mechanic_hint", None)
            fallback = (hint[1],) if hint and hint[0] is current else ()
            if getattr(session, "_rotation_error", ""):
                return fallback
            preview = getattr(session, "_guide_preview", None)
            if preview and preview[0] is current and not session._coach.has_rotation(party):
                return preview[1]
            if fallback and not session._coach.has_rotation(party):
                return fallback
        plan = getattr(session,"_team_plan",None)
        if (plan and not step.in_combat and plan[0]==frozenset(party) and plan[1].get("strategy")
                and not getattr(session,"_guide_preview",None)):
            return clean_lines([plan[1]["strategy"]])
        if d and time.time()<d["expires"]:
            if lobby:
                return clean_lines(d.get("preview"))
            if (ctx.get("act")==d["act"] and sorted(ctx.get("enemies") or [])==sorted(d["enemies"])):
                if waiting:
                    available = {r.get("name") for r in step.partner.get("roster",[])
                                 if isinstance(r,dict) and r.get("vigor")}
                    recommended = d.get("recommended") or []
                    if len(recommended)==4 and set(recommended)<=available:
                        return clean_lines(d.get("preview"))
                    return ()
                for item in d["teams"]:
                    if isinstance(item,dict) and sorted(party)==sorted(item.get("names") or []):
                        return clean_lines(item.get("lines"))
        if len(party)==4 and session._coach.has_rotation(party):
            return session._coach.guide
        return ()
