"""Display-only combat coach with optional, foreground-only acknowledgements.

Visible cooldowns and party slots confirm skills and switches. For attacks
without a HUD indicator the active prompt can accept a single click or hold.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from itertools import groupby
from math import ceil
from pathlib import Path
from types import MappingProxyType
import re
from typing import Any

import numpy as np
from PIL import Image

from ...core.plugin import HudSnapshot
from ...rotation import BUILTIN_ROTATIONS
from .avatar_catalog import AvatarCatalog
from . import burst_window
from .combat_input import CombatInput
from .flight_phase import FlightPhase, LandingRecovery
from .skill_catalog import compact_skills


_NAMES = AvatarCatalog.load_default()
try:
    _DATABASE = AvatarCatalog.load_default(Path(__file__).resolve().parents[3] / "assets/combat_avatar.json")
except (OSError, TypeError, ValueError):
    _DATABASE = _NAMES
if _DATABASE is not _NAMES:
    for _spec in _DATABASE.specs:
        _NAMES.add(_spec)
_MULTI_E = {name for name, note in compact_skills([spec.name for spec in _DATABASE.specs]).items()
            if re.search(r"(?:初始|连放|可用)[2-9]次", note)}
_ACTIONS = {"E": ("E",), "Q": ("Q",), "EQ": ("E", "Q"), "CA": ("重击",), "A": ("普攻",)}
_ONLINE_ACTIONS = {
    **_ACTIONS, "QE": ("Q", "E"), "普攻": ("普攻",), "普通攻击": ("普攻",),
    "重击": ("重击",), "元素战技": ("E",), "元素爆发": ("Q",), "长按E": ("长按E",),
}
_OnlinePlan = tuple[frozenset[str], tuple[tuple[str, str, float], ...], tuple[float | None, ...],
                    tuple[int, int] | None]
_TIMED = {"普攻": 0.2, "重击": 1.2, "长按E": 0.7}
_Y, _X = np.ogrid[-12:12, -12:12]
_ICON_MASK = _X**2 + _Y**2 < 9.5**2


def _icon_signal(icon: Image.Image | None) -> np.ndarray | None:
    """Ignore borders, the keycap and blank animation frames."""
    if not isinstance(icon, Image.Image) or min(icon.size) < 12:
        return None
    signal = np.asarray(icon.convert("L").resize((24, 24)), dtype=np.float32)[_ICON_MASK]
    return signal if signal.std() >= 4 else None


def _name(raw: str) -> str:
    text = raw.strip()
    spec = _NAMES.resolve(text)
    return spec.name if spec else text.casefold()


_TAPS = re.compile(r"普攻x([1-9]|10)")
_ATTACK_SPAN = re.compile(r"(普攻|重击)@([0-9]+(?:\.[0-9]+)?)(?:~([0-9]+(?:\.[0-9]+)?))?")


def normalize_repeated_attacks(keys: list[str]) -> list[str]:
    """Canonicalize adjacent identical model attacks before team validation.

    A pair of short taps is a count. Longer fixed intervals are a continuous
    segment. Never make an invalid interval valid by summing or clamping it.
    """
    if not isinstance(keys, list) or not 1 <= len(keys) <= 64:
        return []
    result = []
    for raw, group in groupby(keys):
        if not isinstance(raw, str) or len(raw) > 160:
            return []
        parts = raw.rsplit(None, 1)
        if len(parts) != 2:
            return []
        name, move = parts
        count = sum(1 for _ in group)
        if count == 1 or not move.startswith(("普攻@", "重击@")):
            result.extend([raw] * count)
            continue
        match = _ATTACK_SPAN.fullmatch(move)
        if not match:
            return []
        action, lower, upper = match.groups()
        if max(len(lower), len(upper or "")) > 20:
            return []
        lo, hi = Decimal(lower), Decimal(upper or lower)
        if not Decimal("0.2") <= lo <= hi <= 10:
            return []
        if upper and (action != "普攻" or lo == hi):
            return []
        if action == "普攻" and hi <= Decimal("0.6"):
            if count > 10:
                return []
            result.append(f"{name} 普攻x{count}")
        elif not upper and hi * count <= 10:
            result.append(f"{name} {action}@{hi * count:f}")
        else:
            return []
    return result


def _tap_position(steps, index):
    first = last = index
    while first and steps[first-1] == steps[index]:
        first -= 1
    while last+1 < len(steps) and steps[last+1] == steps[index]:
        last += 1
    return index-first+1, last-first+1


def _tap_label(steps, index):
    current, total = _tap_position(steps, index)
    return f"点按 {current}/{total}"


def _parse_online(team: list[str], keys: list[str]) -> _OnlinePlan | None:
    """Validate model text before it enters the real-time coach."""
    if not isinstance(team, (tuple, list)) or len(team) != 4:
        return None
    if not isinstance(keys, (tuple, list)) or not 1 <= len(keys) <= 64:
        return None
    names = frozenset(_name(n) for n in team if isinstance(n, str) and n.strip())
    if len(names) != 4:
        return None
    steps = []
    minima = []
    reserved = set()
    consecutive = 0
    for raw in keys:
        parts = raw.rsplit(None, 1) if isinstance(raw, str) else []
        if len(parts) != 2:
            return None
        character = _name(parts[0])
        # A tap is its own acknowledged step, with zero *timed* duration.
        # Timed attacks always have a positive duration. No timer can finish
        # a tap, and both manual and automatic input follow this same cursor.
        taps = _TAPS.fullmatch(parts[1])
        if taps:
            count = int(taps[1])
            consecutive = consecutive + count if steps and steps[-1][0] == character else count
            if character not in names or consecutive > 10:
                return None
            steps.extend([(character, "普攻", 0.0)] * count)
            minima.extend([None] * count)
            continue
        if character in names and parts[1] == "待命":
            if character in reserved:
                return None
            reserved.add(character)
            continue
        consecutive = 0
        code, suffix, seconds = parts[1].upper().partition("@")
        if code in ("E+Q", "Q+E"):
            code = code.replace("+", "")
        actions = _ONLINE_ACTIONS.get(code)
        if character not in names or not actions:
            return None
        minimum = None
        if suffix:
            if "~" in seconds:
                floor, _, seconds = seconds.partition("~")
                if actions != ("普攻",) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", floor):
                    return None
                minimum = float(floor)
            if (len(actions) != 1 or actions[0] not in _TIMED
                    or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", seconds)
                    or not 0.2 <= float(seconds) <= 10
                    or (minimum is not None and not 0.2 <= minimum < float(seconds))):
                return None
        minima.extend([minimum] * len(actions))
        steps.extend((character, action, float(seconds) if suffix else _TIMED.get(action, 0.0))
                     for action in actions)
    if len(steps) > 128:
        return None
    if reserved:
        playing = {step[0] for step in steps}
        if len(playing) < 2 or reserved & playing or reserved | playing != names:
            return None
    if any(m is not None and steps[(i+1) % len(steps)][1] not in ("E","长按E","Q")
           for i,m in enumerate(minima)):
        return None
    window = getattr(keys, "burst_if", None)
    if window is not None:
        # Conditions can only restrict an explicit, terminal Q. They cannot
        # add input, force a swap or remove an earlier prerequisite.
        if (not isinstance(window,(list,tuple)) or len(window)!=2
                or any(type(n) is not int for n in window) or not any(window)
                or not 0 <= window[0] <= 100 or not 0 <= window[1] <= 30
                or len(steps)<2 or steps[-1][1]!="Q" or steps[-2][0]!=steps[-1][0]
                or steps[-2][1] not in ("普攻","重击")):
            return None
        window = tuple(window)
    return names, tuple(steps), tuple(minima), window


def _burst_label(window):
    hp, left = window
    return "或".join(filter(None,(f"血≤{hp}%" if hp else "", f"剩≤{left}秒" if left else "")))


def _attack_requirements(steps, burst_stances):
    """Bind prerequisites to a particular visit, including intervening skills."""
    previous = None
    setup = {}
    required = {}
    for index, (actor, move, _) in enumerate(steps):
        if actor != previous:
            setup.clear()
            previous = actor
        if move in ("E", "长按E"):
            setup["E"] = index
        elif move == "Q" and actor in burst_stances:
            setup["Q"] = index
        elif move in ("普攻", "重击") and setup:
            required[index] = frozenset(setup.values())
    return required


def _ordered_moves(steps):
    """Use the same reviewed cross-visit prerequisites as the static plan check."""
    from .mechanic_review import CATALOG, RULES, _inputs, _normal
    try:
        names, _, _, _, resources, _ = _inputs(CATALOG.stat().st_mtime_ns, RULES.stat().st_mtime_ns)
        result = {}
        for actor, move, _ in steps:
            rule = resources.get(names.get(_normal(actor)), {})
            if rule.get("kind") != "ordered_state":
                continue
            actions = rule["actions"]
            effect = actions.get(move, {})
            # An independent attack can drive an ally. Track only plans
            # explicitly containing a preparation or reset for this actor.
            if effect.get("reset") or (effect.get("grant") and not effect.get("consume")):
                result[actor] = actions
        return result
    except (OSError, TypeError, ValueError, KeyError, AttributeError):
        return {}


def _match_plan(party: tuple[tuple[int, str], ...]) -> tuple[tuple[int, str], ...]:
    """Bind only a fully identified team. A generic role label is not a name."""
    if len(party) != 4:
        return ()
    slots = {}
    for slot, name in party:
        spec = _NAMES.resolve(name)
        if spec:
            slots[spec.name] = slot
    for plan in BUILTIN_ROTATIONS.values():
        if set(plan.team) == set(slots):
            return tuple(
                (slots[step.character], key)
                for step in plan.steps
                for key in _ACTIONS.get(step.action, ())
            )
    return ()


def _policy_plan(team, keys):
    parsed = _parse_online(team, keys)
    if not parsed:
        return None
    from .burst_policy import validate
    try:
        grants = validate(team, keys, getattr(keys, "q_policy", {}), parsed[3])
    except ValueError:
        return None
    from .shield_plan import validate_shield_block
    block = validate_shield_block(getattr(keys, "shield_block", ()), team)
    return (*parsed, MappingProxyType({_name(n): MappingProxyType(dict(rule)) for n, rule in grants.items()}),
            block)


class CombatCoach:
    """Build a small, live rotation hint from the observed party state."""

    def __init__(self, online_only: bool = False, *, switch_confirm_ms=650, burst_switch_guard_ms=800) -> None:
        self.switch_confirm_ms = switch_confirm_ms
        self.burst_switch_guard_ms = burst_switch_guard_ms
        self.guide = ()
        self.online_only = online_only
        self._online = None
        self._source_keys = ()
        self._q_hold = {}
        self._input: CombatInput | None = None
        self.reset()

    def set_input(self, source: CombatInput | None) -> None:
        self.pause_input()
        self._input = source

    def sample_input(self) -> None:
        """Called by the existing UI timer, never by an input hook."""
        if self._input is not None:
            self._input.sample()

    def pause_input(self) -> None:
        # Losing controls during a jump or a held attack invalidates its
        # follow-up. A switch itself may briefly hide the controls.
        if self._shield.sent and self._shield.sent[0] != "切人":
            self._shield.interrupt(self._shield.last_frame or 0)
        self._switch_watch = None
        if self._input is not None:
            self._input.pause()
        self._confirm = None
        self._offer = None
        self._manual_candidate = None
        self._unknown_since = None
        self._clock = None
        self._missing = 0
        self._icon_change_ms = None
        self._clear_probe()
        if not getattr(self, "_issued", False):
            self._seen_ready = False

    def _clear_probe(self) -> None:
        self._still_ready_at = None
        self._early_retry = False
        self._icon_candidate = None
        self._icon_change_ms = None
        self._icon_state = "未知"
        self._icon_corr = None
        self._follow_ready_at = None
        self._probe_at = None
        self._bright = self._dark = 0
        self._dark_since = 0.0

    def _observe_skill(self, ready, now_ms, urgent):
        """Distinguish a missed key edge from a skill already on cooldown."""
        if self._probe_at is not None and now_ms - self._probe_at > 200:
            self._still_ready_at = None
            self._early_retry = False
        if (ready is None or self._probe_at is None
                or not 0 < now_ms - self._probe_at < 1500):
            self._clear_probe()
        if ready is None:
            return None
        self._probe_at = now_ms
        if ready:
            self._bright = 1 if self._dark else self._bright + 1
            self._dark = 0
            return None
        if not self._dark:
            self._dark_since = now_ms
        self._dark += 1
        elapsed = now_ms - self._dark_since
        if self._bright >= 2 and self._dark >= (2 if urgent else 3) and elapsed >= (70 if urgent else 150):
            return "cast"
        if self._dark >= (3 if urgent else 4) and elapsed >= (140 if urgent else 300):
            return "defer"
        return None

    def set_online_rotation(self, team: list[str], keys: list[str]) -> bool:
        """Publish immutable instructions. Pass two empty lists to forget the plan.

        May run on the planner thread. Only update() touches the live cursor and
        binds slots, after all four actual names are available and match.
        """
        plan = _policy_plan(team, keys)
        if plan and (plan[3] or plan[4]) and not self.online_only:
            return False
        self.guide = getattr(keys, "guide", ()) if plan else ()
        self._source_keys = tuple(keys) if plan else ()
        self._q_hold = dict(getattr(keys, "q_hold", {}) or {}) if plan else {}
        self._online = plan
        return plan is not None

    def review_hand(self, team):
        """Freeze the full model hand, including standby slots and conditional Q."""
        from .manual_guide import GuidedRotation
        plan = self._online
        if plan is not None:
            keys = GuidedRotation(self._source_keys, self.guide, plan[3])
            keys.shield_block = plan[5]
            keys.q_hold = dict(self._q_hold)
            keys.q_policy = {n:dict(plan[4][_name(n)]) for n in team if _name(n) in plan[4]}
            if plan == _policy_plan(team, keys):
                return keys

    def has_rotation(self, team: list[str]) -> bool:
        plan = self._online
        return bool(plan and isinstance(team, (list, tuple)) and len(team) == 4
                    and plan[0] == {_name(n) for n in team if isinstance(n, str)})

    @property
    def rotation_token(self):
        """Identity changes on replacement, including another online review."""
        return self._online

    def planned_skills(self):
        if not self._bound or self._bound != self._online:
            return frozenset()
        return frozenset((actor, "E" if action == "长按E" else action)
                         for actor, action, _ in self._bound[1] if action in ("E", "长按E", "Q"))

    def same_rotation(self, team, keys):
        return self._online is not None and self._online == _policy_plan(team, keys)

    def apply_review_at_visit(self, team, keys, command):
        """Splice online-approved Q additions without replaying a completed prefix."""
        old = self._bound
        if (not self.online_only or not old or old != self._online or not command
                or command.get("action") != "切人" or self._offer != (command.get("slot"), "切人")
                or (command.get("cycle"), command.get("step")) != (self._cycle, self._cursor+1)
                or self._attempts or self._issued or self._switch_deadline or self._player_switch
                or self._pickup_route or self._flight.blocked or self._tail_armed or self._failed_steps):
            return False
        revised = _policy_plan(team, keys)
        if not revised or revised[0] != old[0] or revised[3:] != old[3:]:
            return False
        # A Q can only be appended to an existing visit; never before a
        # setup, between attacks, in a reserved slot or on a hold request.
        existing_q = {name for name, move, _ in old[1] if move == "Q"}
        added, positions = set(), []
        for i, (name, move, span) in enumerate(revised[1]):
            j = len(positions)
            if (j < len(old[1]) and revised[1][i] == old[1][j] and revised[2][i] == old[2][j]):
                positions.append(i)
            elif (move == "Q" and not span and name not in existing_q | added
                  and name not in self._q_hold and j and old[1][j-1][0] == name
                  and (j == len(old[1]) or old[1][j][0] != name)):
                added.add(name)
            else:
                return False
        if not added or len(positions) != len(old[1]) or self._online != old:
            return False
        if not self.set_online_rotation(team, keys):
            return False
        self._bound = revised
        self._cursor = positions[self._cursor]
        self._confirmed_setup = {positions[i] for i in self._confirmed_setup}
        self._required = _attack_requirements(revised[1], self._burst_stances)
        self._ordered = _ordered_moves(revised[1])
        self._tail_chain = None
        self._reset_step()
        return True

    def withdraw_offer(self):
        self._shield.offer = None
        self._offer = None
        if self._input:
            self._input.pause()

    def at_cycle_start(self, command):
        if self._shield.active and command.get("phase") == "shield":
            return self._shield.sent is None and not self._flight.blocked and self._bound == self._online
        return (self._online is not None and self._online == self._bound
                and not self._flight.blocked
                and self._cursor == 0 and not self._issued and not self._attempts
                and not self._switch_deadline and command.get("step") == 1
                and command.get("cycle") == self._cycle and self._cycle > 1)

    def preview(self, team: list[str]) -> str:
        """Map contiguous moves to the slot badges currently shown in the HUD."""
        plan = self._online
        slots = {_name(name): str(i) for i,name in enumerate(team,1)}
        if not plan or len(team) != 4 or slots.keys() != plan[0]:
            return ""
        grouped = []
        previous = None
        for index, ((actor, action, duration), floor) in enumerate(zip(plan[1], plan[2])):
            if actor != previous:
                grouped.append(slots[actor])
            if action == "普攻" and duration == 0:
                if not index or plan[1][index-1] != plan[1][index]:
                    _, total = _tap_position(plan[1], index)
                    grouped[-1] += f" 普攻×{total}"
                previous = actor
                continue
            span = f"{floor:g}~" if floor is not None else ""
            grouped[-1] += " " + action + span + (f"{duration:g}秒" if duration else "")
            if plan[3] and index == len(plan[1])-1:
                grouped[-1] += "("+_burst_label(plan[3])+")"
            elif action == "Q" and actor in plan[4]:
                grouped[-1] += "(" + burst_window.label(plan[4][actor]) + ")"
            previous = actor
        main = " → ".join(grouped)
        if plan[5]:
            actor, *moves = plan[5]
            return f"有盾 {slots[_name(actor)]}号 " + " → ".join(moves) + " · 输出 " + main
        return main

    def guide_for(self, team):
        """Use executable order and units for conditional or conflicting guides."""
        plan = self._online
        if not plan:
            return ()
        if plan[5]:
            actor, *moves = plan[5]
            return (f"有盾时 {actor} " + " → ".join(moves), "输出 " + self.preview(team).split(" · 输出 ")[-1],
                    self.guide[-1] if self.guide else "盾条重新出现时再破盾")
        mismatch = (any(action=="普攻" and not seconds for _,action,seconds in plan[1])
                    and not any(action=="普攻" and seconds for _,action,seconds in plan[1])
                    and re.search(r"普攻.{0,4}\d+(?:\.\d+)?秒", "".join(self.guide)))
        if not (plan[3] or plan[4] or self._q_hold or mismatch):
            return self.guide
        preview = self.preview(team)
        if not preview:
            return ()
        body = preview.rsplit(" Q(",1)[0] if plan[3] else preview
        opening, _, end = body.rpartition(" → ")
        lines = [line for line in (opening, end) if line]
        if plan[3]:
            lines.append(f"{end.split()[0]}号Q · {_burst_label(plan[3])}且已就绪")
        elif self._q_hold:
            lines.append(" · ".join(f"{n}留Q：{self._q_hold[n]}" for n in team if n in self._q_hold))
        return tuple(lines)

    def upcoming(self, party, now_ms: float, active: int, cue: dict) -> tuple[dict, ...]:
        """Read-only six-row view, starting at the actual HUD prompt."""
        if cue and cue.get("phase") == "shield":
            return ()
        online = self._bound
        if not online or online != self._online or not cue or not cue.get("steps"):
            return ()
        items = party.items() if isinstance(party, Mapping) else enumerate(party or (), 1)
        names = {int(i): name.strip() for i, name in items
                 if str(i) in ("1", "2", "3", "4") and isinstance(name, str) and name.strip()}
        slots = {_name(name): i for i, name in names.items()}
        if active not in names or slots.keys() != online[0]:
            return ()
        plan = online[1]
        current = cue.get("in_progress") or cue.get("automation") or {}
        index = current.get("step", self._cursor + 1) - 1
        cycle = current.get("cycle", self._cycle)
        if not 0 <= index < len(plan):
            return ()
        actor, key, duration = plan[index]
        slot = slots[actor]
        action = current.get("action") or cue["steps"][0]["action"]
        if current.get("slot", slot) != slot or (action == "切人") == (active == slot):
            return ()
        timers = self.cooldowns(now_ms)

        def cooldown(name, code):
            if code in ("E", "长按E") and name in self._recast:
                return "多段看图标"
            ms = timers.get(name, {}).get("E" if code == "长按E" else code)
            return f"冷却约{ms/1000:.1f}秒" if ms else ""

        rows = []

        def append(move, seconds, note):
            if move == "普攻" and plan[index][1:] == ("普攻", 0):
                note = _tap_label(plan, index)
            if move == "普攻" and seconds and online[2][index] is not None:
                note = "上限"
            rows.append(dict(slot=slot, name=names[slot], action=move, seconds=float(seconds),
                             note=note[:12], cycle=cycle, step=index + 1))

        if action == "切人":
            note = "已按，待切入" if now_ms < self._switch_deadline else f"按{slot}切人"
            append(action, 0, note)
        else:
            if action != key:
                risk = cooldown(actor, key)
                note = f"{key}已按待确认" if self._issued else (key + risk if risk else f"{key}待确认，普攻过渡")
                append(action, 0, note)
            else:
                seconds = current.get("remaining", current.get("duration", duration))
                note = "进行中" if cue.get("in_progress") else ("已按，待确认" if self._issued else "")
                append(action, seconds, note)
            index += 1
        previous = slot
        while len(rows) < 6:
            if index == len(plan):
                cycle += 1
                index = 0
            actor, key, duration = plan[index]
            slot = slots[actor]
            if slot != previous:
                append("切人", 0, f"按{slot}切人")
                previous = slot
                if len(rows) == 6:
                    break
            note = _burst_label(online[3]) if online[3] and index == len(plan)-1 else cooldown(actor,key)
            if key == "Q" and actor in online[4]:
                note = burst_window.label(online[4][actor])
            append(key, duration, note)
            index += 1
        return tuple(rows)

    def reset(self) -> None:
        # Do not lose the pending plan while waiting for the party HUD to appear.
        from .shield_plan import ShieldPhase
        self._shield = ShieldPhase()
        self._redirect_after = 0
        self.pause_input()
        self._bound = None
        self._using_online = False
        self._party: tuple[tuple[int, str], ...] = ()
        self._last_active: int | None = None
        self._last_ready: set[str] = set()
        self._pending: set[str] = set()
        self._recheck: set[str] = set()
        self._reappeared: set[str] = set()
        self._plan: tuple[tuple[int, str], ...] = ()
        self._cursor = 0
        self._shown_index: int | None = None
        self._last_now_ms: float | None = None
        self._completed = set()
        self._cycle = 1
        self._deferred_count = 0
        self._failed_steps = set()
        self._rejected_until = {}
        self._tap_receipt = None
        self._cast_events = []
        self._required = {}
        self._confirmed_setup = set()
        self._on_hit = {}
        self._tap_window = None
        self._tap_setup = None
        self._ordered = {}
        self._prepared = {}
        self._upgrade_at = {}
        self._pickup_route = None
        self._switch_not_before = -1e9
        self._landing = LandingRecovery()
        self._last_cd_sample = None
        self._last_cast_at = -1e9
        self._energy_probe = None
        self._burst_stances = set()
        self._skill_stances = set()
        self._field_followups = set()
        self._flight_exits = {}
        self._flight = FlightPhase()
        self._decisions = []
        self._visible_cd = {}
        self._unavailable_until = {}
        self._last_skill_press = {}
        self._empty_visits = set()
        self._ready_at = {}
        self._cd_start = {}
        self._captured_edges = {}
        self._observed_actor = None
        self._manual_q = None
        self._player_switch = None
        self._manual_confirmed = None
        self._cooldown_until: dict[tuple[str, str], float] = {}
        self._measured_until = {}
        self._timer_samples = {}
        self._timer_recovery = {}
        self._early_burst = {}
        self._icon_guard = set()
        self._tail_armed = False
        self._tail_chain = None
        self._finisher_recovery = 0.
        self._notice = ("", 0)
        self._recast = set()
        self._reset_step()

    def _reset_step(self):
        self._armed_q = None
        self._flight_hold_ended = False
        self._charge_deadline = None
        self._charge_resumed = False
        self._charge_interrupted = False
        self._unknown_since = None
        self._issued = False
        self._cd_probe_start = None
        self._pressed_at = None
        self._released_charge = None
        self._finish_until = None
        self._burst_until = None
        self._icon_before = None
        self._switch_deadline = 0.0
        self._switch_from = None
        self._last_attempt = None
        self._attempts = 0
        self._elapsed = 0.0
        self._arrived = False
        self.pause_input()

    def cooldowns(self, now_ms: float) -> dict[str, dict[str, int]]:
        """Best remaining times in ms. A timer alone never confirms a cast."""
        result = {}
        for (actor, key), until in self._cooldown_until.copy().items():
            if until > now_ms:
                result.setdefault(actor, {})[key] = ceil(until - now_ms)
        return result

    def cooldown_label(self, party, slot, now):
        """Show the active slot first, distinguishing HUD samples from estimates."""
        timers = self.cooldowns(now)
        fields = [self._notice[0]] if now < self._notice[1] else []
        for i in sorted(party, key=lambda i: (i != slot, str(i))):
            if not isinstance(party[i], str):
                continue
            name = _name(party[i])
            for code, ms in timers.get(name, {}).items():
                measured = self._measured_until.get((name,code),0) > now
                if not measured and code == "E" and name in self._recast:
                    continue
                fields.append(f"{i}号{code} {'' if measured else '≈'}{ms/1000:.1f}秒")
                if len(fields) == 2:
                    return " ".join(fields)
        return " ".join(fields)

    def _read_timer(self, pair, now, ms):
        # Require two different, decreasing tenths with consistent deadlines.
        # Recursive cursor advancement on one frame is not a second reading.
        if not isinstance(ms, int) or not 0 < ms <= 120000:
            return
        previous = self._timer_samples.get(pair)
        if previous is None or previous[0] != now:
            self._timer_samples[pair] = now, ms
        if previous is None:
            return
        stamp, old = previous
        if not (0 < now-stamp < 500 and old > ms and abs(old-ms-(now-stamp)) <= 130):
            return
        expiry = now + ms
        self._measured_until[pair] = self._cooldown_until[pair] = expiry
        self._unavailable_until[pair] = expiry

    def _filter_early_bursts(self, slots, active, burst, now):
        # An animation can light a sidebar icon briefly while its Q is on CD.
        # No added delay on first use or if only energy was previously missing.
        for member, slot in slots.items():
            pair = member, "Q"
            if (slot == active or slot not in burst
                    or self._cooldown_until.get(pair, 0) <= now + 500):
                self._early_burst.pop(pair, None)
                continue
            start, last, count = self._early_burst.get(pair, (now, now, 1))
            if not 0 <= now - last <= 250:
                start, count = now, 1
            elif now > last:
                count += 1
            self._early_burst[pair] = start, now, count
            if now - start < 200 or count < 3:
                burst.discard(slot)

    def _release_timer(self, pair):
        for evidence in (self._cooldown_until, self._unavailable_until, self._measured_until,
                         self._timer_samples, self._timer_recovery, self._visible_cd,
                         self._captured_edges, self._last_skill_press):
            evidence.pop(pair, None)
        self._icon_guard.discard(pair)

    def _check_timer_recovery(self, actor, active, skill, burst, now):
        # A reset can beat the last numeric prediction. Ignore isolated flashes.
        for code, slots in (("E",skill), ("Q",burst)):
            pair = actor,code
            if active not in slots or self._measured_until.get(pair, 0) <= now:
                self._timer_recovery.pop(pair,None)
                continue
            since = self._timer_recovery.setdefault(pair, now)
            if 60 <= now-since <= 400:
                self._release_timer(pair)
            else:
                if now-since > 400:
                    self._timer_recovery[pair] = now
                slots.discard(active)

    def _record_cast(self, actor, key, *, observed_at=None):
        spec = _NAMES.resolve(actor)
        if not spec or key not in ("E", "长按E", "Q"):
            return
        code = "Q" if key == "Q" else "E"
        seconds = spec.burst_cd if code == "Q" else spec.skill_cd
        if key == "长按E" and spec.skill_hold_cd:
            seconds = spec.skill_hold_cd
        if seconds <= 0:
            return
        # HUD-only confirmation has no input timestamp. Use the first dark
        # sample rather than the later frame that completed debouncing.
        start = observed_at if observed_at is not None else (
            self._pressed_at if self._issued else self._dark_since)
        pair = actor, code
        sample = self._timer_samples.get(pair)
        if not (sample and sample[0] >= start and self._measured_until.get(pair) == sample[0] + sample[1]):
            self._measured_until.pop(pair, None)
            self._cooldown_until[pair] = start + seconds * 1000
        if (observed_at is None and code == "E" and self._icon_change_ms is not None
                and actor not in self._recast):
            # A transformed icon can stay bright throughout the stance.
            # It is not proof of a charge, reset or second skill.
            self._icon_guard.add(pair)
            self._unavailable_until[pair] = self._cooldown_until[pair]

    def note_manual_burst(self, now_ms: float) -> None:
        """An observed Q alone never consumes a step or proves a cast."""
        self._manual_q = (self._observed_actor, now_ms)

    def _observe_cooldowns(self, actor, snapshot, checks, now):
        """Retain ready -> timer edges across player input and burst animation."""
        if self._observed_actor != actor:
            self._timer_samples.clear()
            self._timer_recovery.clear()
            self._observed_actor = actor
            self._manual_q = None
            self._ready_at.clear()
            self._cd_start.clear()
            self._captured_edges.clear()
        if self._last_cd_sample is None or not 0 <= now - self._last_cd_sample < 500:
            self._cd_start.clear()
            self._missing = 0
        self._last_cd_sample = now
        if not checks or checks.get("settling") or checks.get("buttons_dim") or checks.get("dodging"):
            self._cd_start.clear()
            self._early_burst.clear()
            self._timer_samples.clear()
            self._timer_recovery.clear()
            return
        for code, ready in (("E",snapshot.skill_ready),("Q",snapshot.burst_ready)):
            pair = actor,code
            if not checks.get(code.lower()+"_cd"):
                self._cd_start.pop(pair,None)
                self._timer_samples.pop(pair,None)
                if ready is True:
                    if pair in self._icon_guard and self._cooldown_until.get(pair, 0) > now:
                        continue
                    self._icon_guard.discard(pair)
                    self._captured_edges.pop(pair,None)
                    self._visible_cd.pop(pair,None)
                    self._ready_at[pair] = now
                continue
            start = self._cd_start.setdefault(pair,now)
            self._read_timer(pair, now, checks.get("timers_ms", {}).get(code))
            if now-start<60:
                continue
            self._icon_guard.discard(pair)
            self._visible_cd[pair] = now
            last = self._ready_at.pop(pair,None)
            manual = self._manual_q
            supplemented = bool(code == "Q" and manual and manual[0] == actor
                                and last is not None and 0 <= start - manual[1] <= 4400
                                and last <= start and abs(manual[1] - last) <= 4400)
            if supplemented or (last is not None and 0 <= start-last <= 4400):
                self._captured_edges[pair] = start
                # A player can cast a different skill while the coach is on
                # another step. Preserve this cooldown across the next switch,
                # without consuming the pending step or attributing our key.
                planned, action, _ = self._bound[1][self._cursor]
                if (planned, "E" if action == "长按E" else action) != pair:
                    self._record_cast(actor, code, observed_at=manual[1] if supplemented else start)
                    self._record_preparation(actor, code, now=start)
                    if supplemented:
                        self._manual_confirmed = dict(actor=actor, action=code,
                                                      slot=snapshot.active_slot, reason="手动补按后冷却反馈")
                        self._last_cast_at = now
                if supplemented:
                    self._manual_q = None

    def _record_preparation(self, actor, key, *, interrupted=False, now=None):
        """Record the prerequisite inputs, never inferring hits or resource quantity."""
        effect = self._ordered.get(actor, {}).get(key)
        if not effect:
            return
        history = self._prepared.setdefault(actor, set())
        for code in effect.get("reset_cooldowns", ()):
            self._release_timer((actor, code))
            self._decisions.append(dict(actor=actor, decision=f"{key}确认，重新核对{code}"))
        for resource in effect.get("reset", ()):
            self._upgrade_at.pop((actor,resource), None)
        history.difference_update(effect.get("reset", ()))
        consume = effect.get("consume", ())
        if not history.issuperset(consume):
            return
        history.difference_update(consume)
        for resource in consume:
            deadline = self._upgrade_at.pop((actor,resource), None)
            if deadline and now is not None and now < deadline and not interrupted:
                self._decisions.append(dict(actor=actor, decision=f"{key}早于{resource}预计升级",
                                            early_ms=round(deadline-now)))
        if interrupted:
            # An abbreviated hold proves neither completion nor an unspent
            # preparation. Do not attempt a second hold on the same evidence.
            history.difference_update(effect.get("grant", ()))
        else:
            history.update(effect.get("grant", ()))
            if now is not None and effect.get("upgrade_after_s"):
                for resource in effect.get("grant", ()):
                    self._upgrade_at[actor,resource] = now + effect["upgrade_after_s"] * 1000

    def _use_planned_tap(self, plan, now, left):
        """Spend a later tap before a timed pickup only if already empowered.

        The borrowed index is consumed once. Leave at least one tap after
        collection and never cross a different action or another character.
        """
        index = self._cursor
        actor, move, seconds = plan[index]
        if move != "重击" or self._issued or self._attempts or self._charge_deadline is not None:
            return False
        actions = self._ordered.get(actor, {})
        pickup = actions.get(move, {})
        tap = actions.get("普攻", {})
        if (not set(pickup.get("grant", ())).intersection(tap.get("requires", ()))
                or any(tap.get(field) for field in ("reset","consume","grant","reset_cooldowns"))):
            return False
        deadline = max((self._upgrade_at.get((actor,r),0) for r in pickup.get("consume",())),default=0)
        delay = deadline - now
        if (delay <= seconds*1000 or (left is not None and left*1000 <= delay)
                or self._needs_setup(index)):
            return False
        use = self._pickup_route[1] if self._pickup_route else index+1
        if (plan[use:use+2] != ((actor,"普攻",0.),)*2 or self._needs_setup(use)):
            return False
        self._pickup_route = index, use
        self._cursor = use
        self._reset_step()
        self._decisions.append(dict(actor=actor, decision="准备升级前沿用已授权普攻",
                                    upgrade_in_ms=round(delay), step=use+1))
        return True

    def _missing_preparation(self, index):
        if not self._ordered:
            return False
        actor, move, _ = self._bound[1][index]
        effect = self._ordered.get(actor, {}).get(move, {})
        history = self._prepared.get(actor, set())
        return not (history.issuperset(effect.get("consume", ()))
                    and history.issuperset(effect.get("requires", ())))

    def _needs_setup(self, index):
        if self._bound and self._bound[4]:
            actor, key, _ = self._bound[1][index]
            if key == "Q" and burst_window.optional(self._bound[4].get(actor)):
                return index != self._cursor or self._armed_q is None
        if self._missing_preparation(index):
            return True
        required = self._required.get(index)
        if self._tap_setup is not None and required == {self._tap_setup}:
            if self._cursor <= index <= self._tap_setup+self._on_hit[self._tap_setup][0]:
                return False
        return bool(required and (index < self._cursor or not required <= self._confirmed_setup))

    def _defer_probe(self, actor, code, now, *, visible_timer=False):
        """Schedule a recheck. A failed probe is never a confirmed cast."""
        pair = actor, code
        spec = _NAMES.resolve(actor)
        seconds = (spec.skill_cd if code == "E" else spec.burst_cd) if spec else 0
        # A missed cooldown edge after our input still gives a useful bound.
        # Without a press time, recheck partway through the nominal cooldown.
        due = now + max(2500, min(8000, seconds * 500))
        if visible_timer:
            pressed = self._last_skill_press.get(pair)
            if self._measured_until.get(pair, 0) > now:
                due = self._measured_until[pair]
            elif pressed is not None and pressed + seconds * 1000 > now:
                due = pressed + seconds * 1000
            elif self._cooldown_until.get(pair, 0) > now:
                due = self._cooldown_until[pair]
        self._unavailable_until[pair] = due
        self._empty_visits.add(actor)

    def _fragment_before_ready_skill(self, plan, index, slots, active, burst, skill, now):
        """Avoid detouring for orphaned taps when the next visit is ready.

        Only consider a missing setup in this visit, before switching. Keep
        standalone driver strings, on-field attacks and conditional finishers.
        """
        actor, move, span = plan[index]
        if slots[actor] == active or move != "普攻" or span or actor not in self._ordered:
            return False
        start = index
        while start and plan[start-1] == plan[index]:
            start -= 1
        if not start or plan[start-1][0] != actor or not self._missing_preparation(start-1):
            return False
        following = index + 1
        while following < len(plan) and plan[following] == plan[index]:
            following += 1
        if following == len(plan) or self._needs_setup(following):
            return False
        if self._bound[3] and following == len(plan)-1:
            return False
        other, key, _ = plan[following]
        if other == actor or key not in ("E", "Q", "长按E"):
            return False
        if key == "Q":
            return slots[other] in burst
        if slots[other] == active:
            return slots[other] in skill and not self._flight.blocked
        pair = other, "E"
        return (slots[other] in skill or (self._cooldown_until.get(pair, float("inf")) <= now
                and self._unavailable_until.get(pair, 0) <= now
                and now - self._visible_cd.get(pair, -1e9) >= 1000))

    def _avoid_cooldowns(self, plan, slots, active, burst, skill, now_ms, hold_q=None):
        """Never force a switch for a known cooldown. Observed readiness wins."""
        owner, move, _ = plan[self._cursor]
        held = move == "Q" and hold_q in (0, slots[owner])
        if ((self._issued or (not held and (self._arrived or self._switch_deadline)))
                and not self._missing_preparation(self._cursor)):
            return True
        for offset in range(len(plan)):
            index = (self._cursor + offset) % len(plan)
            if self._bound[3] and index == len(plan)-1 and (offset or not self._tail_armed):
                continue
            actor, key, _ = plan[index]
            if self._needs_setup(index):
                continue
            slot = slots[actor]
            if self._rejected_until.get((actor, key), 0) > now_ms:
                continue
            if key == "Q" and hold_q in (0, slot):
                continue
            if self._fragment_before_ready_skill(plan, index, slots, active, burst, skill, now_ms):
                if index == 0 or plan[index-1] != plan[index]:
                    self._decisions.append(dict(actor=actor, decision="准备未就绪，避免仅为短普攻切入"))
                continue
            code = "E" if key == "长按E" else key
            ready = slot in (burst if code == "Q" else skill)
            if code in ("E", "Q") and not ready:
                # A readable sidebar plus an unavailable setup is negative
                # evidence. Don't leave the field just to poll an unlit burst.
                if (code == "Q" and slot != active and burst - {active}
                        and self._cooldown_until.get((actor, "E"), 0) > now_ms
                        and slot not in skill and actor not in self._recast):
                    continue
                if self._unavailable_until.get((actor, code), 0) > now_ms:
                    continue
                # Never visit a recently unproductive slot just to test its
                # other skill. An actual side-bar ready signal overrides this.
                expired = self._cooldown_until.get((actor,code))
                if slot != active and not (expired and expired <= now_ms) and actor in self._empty_visits and any(
                        a == actor and expiry > now_ms for (a, _), expiry in self._unavailable_until.items()):
                    continue
            observed = (now_ms-self._visible_cd.get((actor,code),-1e9) < 1000
                        or self._unavailable_until.get((actor,code),0)>now_ms)
            if (slot != active and (observed or self._cooldown_until.get((actor, code), 0) > now_ms)
                    and slot not in (burst if code == "Q" else skill)
                    and not (code == "E" and actor in self._recast and not observed)):
                if code == "Q" and actor in self._burst_stances:
                    cd = self._cooldown_until.get((actor, code), 0) - now_ms
                    if not observed and 0 < cd <= 850:
                        # Switch time can overlap the tail of the cooldown.
                        # The active HUD must still show Q ready to fire.
                        if offset:
                            self._seek(index)
                        return True
                    self._decisions.append(dict(actor=actor, decision="爆发不可用，跳过依赖攻击",
                                                cooldown_ms=max(0, round(cd))))
                continue
            if offset:
                if self._missing_preparation(self._cursor):
                    name, move, _ = plan[self._cursor]
                    self._decisions.append(dict(actor=name, decision=f"缺少准备步骤，跳过{move}"))
                elif self._needs_setup(self._cursor):
                    self._decisions.append(dict(actor=plan[self._cursor][0], decision="前置技能未确认，跳过依赖攻击"))
                self._seek(index)
            return True
        return False

    def burst_pending(self, now_ms: float) -> bool:
        """A brief full-screen burst animation may temporarily hide all HUD."""
        return bool(self._issued and self._online == self._bound and self._burst_until is not None
                    and self._burst_until - 4400 <= now_ms < self._burst_until)

    def _skill_changed(self, icon: Image.Image | None, now_ms: float, *, allow_dim=True) -> bool:
        """A stance change may replace or dim the glyph without starting a CD."""
        signal = _icon_signal(icon)
        self._icon_state, self._icon_corr = "未知", None
        if not self._issued:
            self._icon_before = signal
            self._icon_change_ms = None
            self._icon_candidate = None
            return False
        before = self._icon_before
        if signal is not None and before is not None and self._elapsed >= 90:
            old, new = before >= 222, signal >= 222
            white = new.mean()
            corr = float(np.corrcoef(signal, before)[0, 1])
            self._icon_corr = round(corr, 3)
            if 0.04 <= old.mean() <= 0.80:
                if 0.04 <= white <= 0.80:
                    # A replacement can share a bright central motif. Look for
                    # strokes both gained AND lost, not a change in exposure.
                    lost = np.count_nonzero(old & (signal < 175))
                    gained = np.count_nonzero(new & (before < 175))
                    moved = lost >= max(9, old.sum() * .30) and gained >= max(9, new.sum() * .30)
                    if ((abs(corr) < .40 and min(white, old.mean()) >= .07)
                            or (moved and abs(corr) < .70)):
                        self._icon_state = "换形"
                    elif corr >= .82 and not moved:
                        self._icon_state = "原图"
                elif allow_dim and white < .025 and signal.std() < .75 * before.std():
                    self._icon_state = "变暗"
        if self._icon_state not in ("换形", "变暗"):
            self._icon_change_ms = None
            self._icon_candidate = None
            return False
        # Two unrelated transition frames must not add up to a confirmation.
        if (self._icon_change_ms is None or not 0 < now_ms - self._icon_change_ms < 450
                or self._icon_candidate[0] != self._icon_state
                or np.corrcoef(signal, self._icon_candidate[1])[0, 1] < .75):
            self._icon_candidate = (self._icon_state, signal)
            self._icon_change_ms = now_ms
            return False
        return now_ms - self._icon_change_ms >= 60

    def charge_released(self, pressed_at_ms: float, held_ms: float, *, hud_gap=False) -> None:
        """The input timer publishes a receipt. Only update() moves the cursor."""
        self._released_charge = (pressed_at_ms, held_ms, hud_gap)
        if self._flight.owned and self._pressed_at == pressed_at_ms:
            self._flight.released = pressed_at_ms + held_ms

    def manual_flight_input(self):
        self._shield.interrupt(self._shield.last_frame or 0)
        if self._flight.blocked:
            self._flight.retry_cancelled = True
            self._charge_interrupted = True

    def shield_offered(self, slot, action):
        return (self.online_only and self._bound is not None and self._bound == self._online
                and self._shield.active and self._shield.offer == (slot, action))

    def acknowledge_action(self, slot: int, action: str, now_ms: float) -> bool:
        """Consume only a currently offered action. Skill/switch success is visual."""
        if self.shield_offered(slot, action):
            return self._shield.acknowledge(slot, action, now_ms)
        if action == "退出飞行":
            if not self.flight_exit_offered(slot):
                return False
            self._flight.exit_at = now_ms
            self._flight.exit_count += 1
            self._offer = None
            self._decisions.append(dict(actor=self._flight.actor, decision="点按取消飞行",
                                        attempt=self._flight.exit_count))
            return True
        offer = self._offer
        if (not self.online_only or self._online != self._bound or not offer
                or offer != (slot, action) or (self._issued and action != "切人")):
            return False
        self._offer = None
        self._attempts = self._attempts + 1 if offer == self._last_attempt else 1
        self._last_attempt = offer
        if action == "切人":
            if self._attempts == 1:
                self._landing.pressed(slot, now_ms)
            elif self._switch_watch:
                change = self._landing.retry(self._switch_from, slot, now_ms, self.switch_confirm_ms)
                if change:
                    self._decisions.append(change)
            self._switch_deadline = now_ms + 1200
            self._switch_watch = (now_ms, now_ms) if self._attempts == 1 else None
        else:
            self._charge_interrupted = False
            self._issued = True
            self._still_ready_at = None
            self._early_retry = False
            self._pressed_at = now_ms
            self._cd_probe_start = None
            if action=="普攻" and self._cursor-1 in self._on_hit:
                count, duration = self._on_hit[self._cursor-1]
                self._tap_window = self._cursor+count-1, now_ms+duration
            if action == "普攻" and self._bound[3]:
                self._tail_chain = (slot, self._cycle, self._cursor)
            if action in ("E", "长按E", "Q"):
                actor = self._bound[1][self._cursor][0]
                self._last_skill_press[actor, "Q" if action == "Q" else "E"] = now_ms
                self._cast_events.append(dict(actor=actor, action=action, slot=slot, state="pressed",
                                              step=self._cursor+1, cycle=self._cycle, attempt=self._attempts,
                                              at_ms=round(now_ms), hit=None))
            self._burst_until = now_ms + 4400 if action == "Q" else None
            self._elapsed = 0.0
            self._clock = now_ms
        if self._input:
            self._input.pause()
        return True

    def switch_attempts(self, slot):
        if self._offer == self._last_attempt == (slot, "切人"):
            return self._attempts
        return 0

    def flight_exit_offered(self, slot):
        state = self._flight
        return (self.online_only and self._bound is not None and self._bound == self._online
                and self._offer == (slot, "退出飞行") and self._flight_exits.get(state.actor) == "E"
                and state.can_cancel(self._offered_at, self.switch_confirm_ms))

    def _leave_flight(self, active, target, names, checks, snapshot, now):
        state = self._flight
        self.pause_input()
        hint = f"接 {target} 号位"
        if (self._flight_exits.get(state.actor) == "E" and state.can_cancel(now, self.switch_confirm_ms)
                and snapshot.skill_ready is True and checks.get("e_cd") is False
                and not checks.get("hp_drop") and not self._issued and not self._player_switch
                and now >= self._switch_not_before and now-self._last_cast_at >= 180):
            self._offer = active, "退出飞行"
            self._offered_at = now
            verb = "补按" if state.exit_count else "点按"
            return dict(steps=[self._step(active, names[active], "退出飞行", False)],
                        active=0, summary=f"{names[active]} · {verb} E 退出 · {hint}",
                        automation=dict(slot=active, action="退出飞行", duration=0.,
                                        retry_ready=bool(state.exit_count),
                                        cycle=self._cycle, step=self._cursor+1), in_progress=None)
        if state.exit_count or not state.visible:
            return dict(self._frozen("已尝试取消 · " + hint if state.visible else "核对退出 · " + hint),
                        blocked="核对退出")
        return dict(self._frozen("飞行中 · " + hint), blocked="飞行中")

    def _retry_switch(self, active, checks, now, blocked):
        """Only advance the first retry if the original slot never disappeared."""
        if self._switch_watch is None:
            return False
        pressed, last = self._switch_watch
        if (active != self._switch_from or blocked or self._player_switch
                or not 0 < now - last < 200 or now >= self._switch_deadline
                or any(checks.get(flag) is not False for flag in
                       ("settling", "switch_cd", "buttons_dim", "hp_drop"))):
            self._switch_watch = None
            return False
        self._switch_watch = (pressed, now)
        # Recorded successful switches took up to 676 ms to show the new slot.
        return now - pressed >= max(750, self.switch_confirm_ms)

    def _seek(self, index: int) -> None:
        self._pickup_route = None
        self._tail_armed = False
        if self._bound and (index <= self._cursor or
                            self._bound[1][index][0] != self._bound[1][self._cursor][0]):
            self._confirmed_setup.clear()
            self._tap_window = None
            self._tap_setup = None
            self._energy_probe = None
        if index <= self._cursor:
            self._cycle += 1
        self._cursor = index
        self._reset_step()

    def _cast_result(self, actor, key, slot, now, state, reason, *, pending=None):
        start, step, cycle, attempts = pending or (self._pressed_at, self._cursor+1, self._cycle, self._attempts)
        self._cast_events.append(dict(actor=actor, action=key, slot=slot, state=state, reason=reason,
                                      step=step, cycle=cycle, attempt=attempts, at_ms=round(now),
                                      elapsed_ms=round(now-start) if start is not None else None, hit=None))

    def _check_tap_receipt(self, current, checks, now):
        # Some effects start their timer after normal attacks. Keep the E
        # receipt alive across those taps, but never infer a hit from a press.
        if not self._tap_receipt:
            return
        actor, slot, start, step, cycle, attempts, deadline = self._tap_receipt
        pair = actor, "E"
        edge = self._captured_edges.get(pair)
        if (current == actor and cycle == self._cycle and not checks.get("manual_override")
                and checks.get("e_cd") and edge is not None
                and start <= edge <= now <= deadline and self._visible_cd.get(pair) == now):
            self._captured_edges.pop(pair, None)
            self._cast_result(actor, "E", slot, now, "confirmed", "接普攻后冷却反馈",
                              pending=(start, step, cycle, attempts))
            self._confirmed_setup.add(step-1)
            self._manual_confirmed = dict(actor=actor, action="E", slot=slot, reason="接普攻后冷却反馈")
            self._tap_receipt = None
        elif current != actor or now >= deadline or cycle != self._cycle or checks.get("manual_override"):
            self._cast_result(actor, "E", slot, now, "unconfirmed", "未见接普攻后的冷却反馈",
                              pending=(start, step, cycle, attempts))
            self._tap_receipt = None

    def _after_unavailable(self, plan, index):
        following = (index + 1) % len(plan)
        while following != index and self._needs_setup(following):
            following = (following + 1) % len(plan)
        return following

    def defer_condition(self, command) -> bool:
        """A local strategy veto may defer an offer, never authorize it."""
        if (not self.online_only or not self._bound or self._online != self._bound
                or self._issued or command["action"] == "切人"
                or self._offer != (command["slot"], command["action"])
                or (command["cycle"], command["step"]) != (self._cycle, self._cursor + 1)):
            return False
        plan = self._bound[1]
        for offset in range(1, len(plan)):
            index = (self._cursor + offset) % len(plan)
            if not self._needs_setup(index) and index not in self._failed_steps:
                self._failed_steps.add(self._cursor)
                self._seek(index)
                return True
        return False

    def skip_unconfirmed(self, slot: int, action: str, now_ms: float) -> bool:
        """Defer a twice-rejected, currently reoffered action, never declare a cast."""
        if (not self.online_only or not self._bound or self._online != self._bound
                or self._offer != (slot, action) or self._last_attempt != self._offer
                or self._attempts < 2 or not 0 <= now_ms - self._offered_at <= 320):
            return False
        plan = self._bound[1]
        actor, key, _ = plan[self._cursor]
        failed = self._failed_steps | {self._cursor}
        start = self._after_unavailable(plan, self._cursor)
        for offset in range((start - self._cursor) % len(plan) or 1, len(plan)):
            index = (self._cursor + offset) % len(plan)
            other, code, _ = plan[index]
            if self._needs_setup(index) or (other == actor and (action == "切人" or code == key)):
                failed.add(index)
                continue
            if index not in failed:
                self._failed_steps = failed
                if action in ("E", "长按E", "Q"):
                    self._defer_probe(actor, "Q" if action == "Q" else "E", now_ms)
                    self._notice = (f"{slot}号{action}两次未确认", now_ms+1600)
                self._seek(index)
                return True
        return False

    def _frozen(self, summary: str) -> dict[str, Any]:
        self.pause_input()
        return {"steps": [], "active": -1, "summary": summary, "automation": None, "in_progress": None}

    def _strict_update(self, snapshot, party_slots, now_ms, remaining_s, skill_icon):
        # Several legitimate transitions can share one HUD sample. Never walk
        # beyond a whole rotation if every candidate is blocked in this frame.
        depth = getattr(self, "_transition_depth", 0)
        limit = len(self._online[1]) if self._online else 0
        if depth > limit:
            return dict(self._frozen("本轮暂无可执行动作 · 等待新画面"), blocked="同帧已核对整轮")
        self._transition_depth = depth + 1
        try:
            return self._evaluate_step(snapshot, party_slots, now_ms, remaining_s, skill_icon)
        finally:
            self._transition_depth = depth

    def _evaluate_step(self, snapshot, party_slots, now_ms, remaining_s, skill_icon):
        """Follow the plan sequentially unless a stable manual switch intervenes."""
        online = self._online
        if online != self._bound:
            keep = bool(online and self._bound and online[0] == self._bound[0])
            deadlines, measured, guards = self._cooldown_until, self._measured_until, self._icon_guard
            unavailable, presses, visits = self._unavailable_until, self._last_skill_press, self._empty_visits
            self.reset()
            self._bound = online
            if keep:
                self._cooldown_until, self._measured_until, self._icon_guard = deadlines, measured, guards
                self._unavailable_until, self._last_skill_press, self._empty_visits = unavailable, presses, visits
            if online:
                from .mechanic_review import field_requirements, field_skill_followups, flight_exit_actions
                self._flight_exits = flight_exit_actions(online[0])
                from .strategy_guides import burst_stances
                self._burst_stances = burst_stances(online[0])
                self._field_followups = field_skill_followups(online[0])
                self._skill_stances = {name for name, note in field_requirements(online[0]).items()
                                       if note.startswith("E开启")}
                self._required = _attack_requirements(online[1], self._burst_stances)
                from .mechanic_review import on_hit_windows
                self._on_hit = on_hit_windows(online[0],online[1])
                self._ordered = _ordered_moves(online[1])
                # Duplicate E entries in a generated plan do not grant extra uses.
                self._recast = online[0].intersection(_MULTI_E)
        if not online:
            return self._frozen("等待在线规划手法")
        names = {int(i): name.strip() for i, name in party_slots.items()
                 if str(i) in ("1", "2", "3", "4") and isinstance(name, str) and name.strip()}
        slots = {_name(name): i for i, name in names.items()}
        if len(names) != 4 or slots.keys() != online[0]:
            return self._frozen("等待确认实战四人队伍" if len(names) < 4 else "队伍已变化，等待重新规划")
        active = snapshot.active_slot
        if active not in names:
            return self._frozen("等待队伍栏恢复，保留当前步骤")
        checks = snapshot.extra.get("checks",{}) if isinstance(snapshot.extra,Mapping) else {}
        current_actor = _name(names[active])
        flight = self._flight
        if (self._landing.landing and (self._landing.landing[:2] != (current_actor, active)
                or checks.get("manual_switch") or checks.get("dodging") or checks.get("hp_drop")
                or checks.get("flight_controls"))):
            self._landing.clear()
        if not checks.get("settling"):
            cancelled = flight.owned and flight.exit_count and not flight.retry_cancelled
            landed = flight.observe(current_actor, checks, now_ms)
            if landed is not None and current_actor in self._flight_exits:
                if cancelled:
                    self._landing.ground(current_actor, active, landed)
                # The entry glyph stays usable in flight. Its cooldown belongs
                # to the exit edge. A measured timer takes precedence.
                self._record_cast(current_actor, "E", observed_at=landed)
                self._ready_at.pop((current_actor, "E"), None)
                self._captured_edges.pop((current_actor, "E"), None)
                if self._issued and online[1][self._cursor][:2] == (current_actor, "重击"):
                    self._flight_hold_ended = True
                self._decisions.append(dict(actor=current_actor, slot=active, phase="ground",
                                            decision="飞行控件消失，恢复地面步骤"))
        self._observe_cooldowns(_name(names[active]),snapshot,checks,now_ms)
        self._check_tap_receipt(current_actor, checks, now_ms)
        if checks.get("manual_switch") in names:
            self._player_switch = (checks["manual_switch"], now_ms)
        if self._player_switch and not 0 <= now_ms-self._player_switch[1] <= self.switch_confirm_ms:
            self._player_switch = None
        switching = self._player_switch and self._player_switch[0] != active
        if not checks.get("settling"):
            if self._armed_q and self._armed_q != (current_actor, active):
                self._armed_q = None
            if self._tail_chain and self._tail_chain[0] != active:
                self._tail_chain = None
            if self._tail_armed and online[3] and slots[online[1][-1][0]] != active:
                self._tail_armed = False
        if checks.get("dodging"):
            self._charge_interrupted = True
            self._unknown_since = None
        if self._energy_probe and self._energy_probe[0] != _name(names[active]):
            self._energy_probe = None
        if switching or checks.get("settling") or checks.get("dodging") or checks.get("buttons_dim"):
            if switching or checks.get("dodging"):
                self._shield.interrupt(now_ms)
            reason = ("玩家闪避" if checks.get("dodging") else
                      "手动切人中" if switching else
                      "核对上场角色" if checks.get("settling") else "技能动画中")
            self.pause_input()
            actor, key, _ = online[1][self._cursor]
            slot = slots[actor]
            return dict(steps=[self._step(slot,names[slot],"切人" if active!=slot else key,False)],
                        active=0,summary=reason+" · 保留步骤",blocked=reason,automation=None,in_progress=None)
        burst, skill = self._ready_slots(snapshot, tuple(names.items()))
        self._filter_early_bursts(slots, active, burst, now_ms)
        pair = _name(names[active]), "E"
        continuing = pair[0] in self._field_followups and any(
            online[1][i][0] == pair[0] and online[1][i][1] in ("E","长按E")
            for i in self._confirmed_setup)
        if pair in self._icon_guard and self._cooldown_until.get(pair,0) > now_ms and not continuing:
            skill.discard(active)
        if checks.get("e_cd"):
            skill.discard(active)
        if checks.get("q_cd"):
            burst.discard(active)
        self._check_timer_recovery(_name(names[active]), active, skill, burst, now_ms)
        for member, slot in slots.items():
            if slot in burst:
                self._unavailable_until.pop((member,"Q"), None)
            if slot in skill:
                self._unavailable_until.pop((member,"E"), None)
        # A numerical timer on the active skill refutes a speculative second
        # charge. Keep this evidence after swapping out, until ready or expiry.
        actor_now = _name(names[active])
        if (checks.get("e_cd") and self._visible_cd.get((actor_now, "E")) == now_ms
                and self._cooldown_until.get((actor_now, "E"), 0) > now_ms):
            self._unavailable_until[actor_now, "E"] = self._cooldown_until[actor_now, "E"]
        plan = online[1]
        if now_ms < self._finisher_recovery:
            return self._frozen("收尾Q已确认 · 技能收招")
        counters = checks.get("counter_actors")
        if self._tap_setup is not None and current_actor != plan[self._tap_setup][0]:
            self._tap_setup = self._tap_window = None
        if self._tap_setup is not None or self._tap_window and self._cursor <= self._tap_window[0]:
            counters = None
        if (counters and now_ms >= max(self._redirect_after, self._switch_not_before)
                and not (self._shield.active or self._issued or self._switch_deadline or self._pickup_route
                         or self._flight.blocked or self._player_switch or self._tail_chain or self._tail_armed
                         or self._confirmed_setup or any(checks.get(k) for k in
                         ("hp_drop", "manual_override", "switch_cd", "flight_controls")))
                and not self._landing.pending(current_actor, active, now_ms)):
            from .element_response import ready_visit
            index = ready_visit(plan, self._cursor, counters, slots, active, skill, burst,
                                online[4], self._cooldown_until, self._unavailable_until, now_ms,
                                self._visible_cd)
            if (index is not None and not self._needs_setup(index)
                    and not (online[3] and index == len(plan)-1)):
                self._seek(index)
                self._redirect_after = now_ms + self.switch_confirm_ms
                why = checks.get("target_event")
                self._decisions.append(dict(actor=plan[index][0], decision=(
                    f"{why} · 优先就绪的对应元素技能，手动瞄准" if why else "元素盾 · 优先已就绪的破盾技能")))
        if online[5] and (self._shield.active or
                          (not self._issued and not self._switch_deadline and not self._pickup_route
                           and not self._flight.blocked and now_ms >= self._switch_not_before)):
            change = self._shield.observe(checks.get("shield_state"), now_ms)
            if self._shield.probing:
                return self._frozen("核对开场盾条")
            if change:
                self._decisions.append(dict(actor=online[5][0], decision=change,
                                            shield_percent=checks.get("shield_percent")))
                self._reset_step()
                self._confirmed_setup.clear()
                self._tail_chain = None
                self._tail_armed = False
                self._prepared.clear()
                self._cursor = 0
            if self._shield.active:
                if (checks.get("hp_drop") or checks.get("manual_override") or self._flight.blocked
                        or checks.get("flight_controls") or self._player_switch
                        or self._landing.pending(current_actor, active, now_ms)):
                    self._shield.interrupt(now_ms)
                    return self._frozen("破盾 · 核对角色状态")
                return self._shield.cue(online[5], slots[_name(online[5][0])], active, checks, now_ms, self._cycle)
        owner, move, _ = plan[self._cursor]
        grant = online[4].get(owner) if move == "Q" else None
        skip_q = ""
        if burst_window.optional(grant):
            manual = self._manual_q
            skip_q = burst_window.decision(grant, checks, remaining_s,
                armed=self._armed_q == (owner, active) and actor_now == owner,
                ready=active in burst and snapshot.burst_ready is True,
                manual=manual and manual[0] == owner and 0 <= now_ms-manual[1] <= 4400)
            if not self._issued and (skip_q or self._offer != (active, "Q")):
                self._decisions.append(dict(actor=owner, decision="保留Q · "+skip_q if skip_q else "可选Q窗口已满足",
                    policy=dict(grant), hp=checks.get("stable_hp"), target_hp=checks.get("target_hp"),
                    remaining_s=remaining_s, ready=active in burst))
            if skip_q and not self._issued:
                self._notice = (f"{slots[owner]}号保留Q · {skip_q}", now_ms+1200)
                self._seek((self._cursor+1) % len(plan))
        # The clock can enter the model's Q window part-way through a chain.
        # Require a real press on this visit. Never jump a setup, hold or swap.
        if (online[3] and self._tail_chain and not self._pickup_route and remaining_s is not None
                and 0 < remaining_s <= online[3][1] and active in burst
                and snapshot.burst_ready is True and not self._player_switch
                and not self._switch_deadline and self._cursor < len(plan)-1):
            slot, cycle, pressed = self._tail_chain
            actor = plan[-1][0]
            floor = online[2][self._cursor]
            if (slot == active == slots[actor] and cycle == self._cycle
                    and pressed <= self._cursor <= pressed+1
                    and all(move[:2] == (actor,"普攻") for move in plan[pressed:-1])
                    and not any(m is not None for m in online[2][self._cursor+1:-1])
                    and (floor is None or (self._issued and
                         self._elapsed + (now_ms-self._clock if self._clock is not None else 0) >= floor*1000))
                    and not self._needs_setup(len(plan)-1)):
                self._decisions.append(dict(actor=actor, decision="普攻中进入收尾Q窗口",
                                            remaining_s=remaining_s, step=self._cursor+1))
                self._seek(len(plan)-1)
                self._tail_armed = True
                self._tail_chain = None
        if online[3] and self._cursor == len(plan)-1 and not self._issued:
            hp, left = online[3]
            current = checks.get("stable_hp")
            eligible = ((current is not None and 0 < current <= hp)
                        or (remaining_s is not None and 0 < remaining_s <= left))
            if (not self._tail_armed or not eligible or slots[plan[-1][0]] != active
                    or active not in burst or snapshot.burst_ready is not True):
                self._decisions.append(dict(actor=plan[-1][0], decision="收尾Q条件未满足，保留",
                                            hp=current, remaining_s=remaining_s, ready=active in burst))
                self._seek(0)
        # A skill-only cycle can exhaust every probe. Resume on real readiness
        # instead of camping the last uncharged burst or switching in circles.
        if (self._deferred_count >= len(plan)-1 and self._deferred_count
                and not self._issued and not self._switch_deadline):
            for offset in range(len(plan)):
                index = (self._cursor + offset) % len(plan)
                name, move, _ = plan[index]
                if (online[3] and index == len(plan)-1) or self._needs_setup(index):
                    continue
                if move in ("E", "长按E", "Q") and slots[name] in (burst if move=="Q" else skill):
                    if offset:
                        self._seek(index)
                    self._deferred_count = 0
                    break
        hold = checks.get("hold_q")
        owner, move, _ = plan[self._cursor]
        if not self._issued and move == "Q" and hold in (0, slots[owner]):
            reason = checks.get("hold_reason", "本场保留大招")
            self._decisions.append(dict(actor=owner, decision=reason))
            self._notice = (reason, now_ms+1200)
        if not self._avoid_cooldowns(plan, slots, active, burst, skill, now_ms, hold):
            if hold is not None:
                return dict(self._frozen(checks.get("hold_reason", "本场保留大招")), blocked="等待可用动作")
            # Separate a measured cast's nominal deadline from a probe which
            # merely failed. Never turn the latter into a fictional cooldown.
            known = [(until-now_ms, slots[who], move)
                     for (who, move), until in self._cooldown_until.items()
                     if who in slots and until > now_ms]
            summary = "暂无已确认可用技能 · 保持当前角色"
            if known:
                left, member, move = min(known)
                summary = f"保持当前角色 · {member}号 {move} 冷却约{left/1000:.1f}秒"
            return dict(self._frozen(summary), blocked="避免空切")
        actor, key, seconds = plan[self._cursor]
        target = slots[actor]
        if self._player_switch and self._player_switch[0] == active:
            if active != target:
                # A verified player switch takes precedence over our stale
                # switch request. The observer already debounced the new slot.
                for offset in range(1, len(plan)):
                    index = (self._cursor + offset) % len(plan)
                    if slots[plan[index][0]] == active:
                        self._player_switch = None
                        self._failed_steps.clear()
                        self._deferred_count = 0
                        self._seek(index)
                        return self._strict_update(snapshot, party_slots, now_ms, remaining_s, skill_icon)
            else:
                self._player_switch = None
        if (active == target and key == "重击" and not checks.get("hp_drop")
                and self._use_planned_tap(plan,now_ms,remaining_s)):
            actor, key, seconds = plan[self._cursor]
        displayed = key
        executable = False
        finished = False
        deferred = False
        interrupted = key == "重击" and self._charge_interrupted
        remaining = 0.0
        adjustment = ""
        blocked = ""
        flight_entry = key == "E" and actor in self._flight_exits
        if active != target:
            if flight.blocked:
                if (remaining_s is not None and 0 < remaining_s * 1000 <= 2*self.switch_confirm_ms
                        and not flight.exit_count):
                    return dict(self._frozen("剩余时间不足以退出再换人 · 保持当前角色"), blocked="临近结束")
                return self._leave_flight(active, target, names, checks, snapshot, now_ms)
            self._unknown_since = None
            self._icon_change_ms = None
            self._clear_probe()
            self._clock = None
            self._missing = 0
            if not self._issued:
                self._seen_ready = False
            if self._input:
                self._input.pause()
            if self._switch_from is None:
                self._switch_from = active
            if (self._arrived or active != self._switch_from) and now_ms >= self._switch_deadline:
                # Never redirect on a transient slot or the original actor
                # simply staying on field while a planned switch is pending.
                candidate = self._manual_candidate
                if not candidate or candidate[0] != active or not 0 < now_ms - candidate[1] <= 650:
                    cue = self._frozen("正在确认当前角色")
                    self._manual_candidate = (active, now_ms)
                    return cue
                self._manual_candidate = (active, now_ms)
                for offset in range(1, len(plan)):
                    index = (self._cursor + offset) % len(plan)
                    if slots[plan[index][0]] == active:
                        self._failed_steps.clear()
                        self._deferred_count = 0
                        self._seek(index)
                        return self._strict_update(snapshot, party_slots, now_ms, remaining_s, skill_icon)
            displayed = "切人"
            if checks.get("switch_cd"):
                blocked = "切人冷却"
            elif self._landing.pending(current_actor, active, now_ms):
                blocked = "落地收招"
            elif checks.get("hp_drop"):
                blocked = "掉血后复核"
            elif checks and (now_ms-self._last_cast_at < 180
                             or (now_ms < self._switch_not_before
                                 and (checks.get("q_cd") or snapshot.burst_ready is not True))):
                blocked = "技能收招"
            retry_switch = self._retry_switch(active, checks, now_ms, blocked)
            executable = (now_ms >= self._switch_deadline or retry_switch) and not blocked
            hint = ("切到" if executable else "切换中") + f" {target} 号位 {names[target]}"
            if blocked:
                hint = blocked + f" · 接下来 {target} 号位"
        else:
            self._arrived = True
            self._switch_watch = None
            self._manual_candidate = None
            self._switch_deadline = 0.0
            if self._input and not self._issued:
                edge = self._input.take(active)
                if edge == (active, key, self._cursor):
                    self.acknowledge_action(active, key, now_ms)
            if self._issued:
                if self._clock is not None:
                    self._elapsed += max(0.0, now_ms - self._clock)
                self._clock = max(self._clock, now_ms) if self._clock is not None else now_ms
            remaining = max(0.0, seconds - self._elapsed / 1000)
            if flight_entry:
                # This glyph is also the cancel key. A cooldown can only
                # describe the end of the stance, never authorize a shot.
                probe = snapshot.skill_ready
                ready = active in skill and probe is True and not checks.get("e_cd")
                state = self._observe_skill(ready, now_ms, bool(remaining_s))
                if flight.stable(now_ms) and not checks.get("e_cd") and not flight.exit_count:
                    finished = True
                    flight.owned = self._issued
                    self._decisions.append(dict(actor=actor, slot=active, phase="airborne", decision="飞行控件确认",
                                                issued=self._issued, elapsed_ms=round(self._elapsed)))
                elif flight.blocked:
                    hint = blocked = "核对飞行状态"
                elif self._issued:
                    hint = blocked = "核对起飞"
                    deferred = finished = self._elapsed >= 1200 and (bool(checks) or len(plan)>1)
                elif ready and checks.get("flight_controls") is False:
                    executable = True
                    hint = "点按 E 起飞"
                else:
                    hint = blocked = "核对战技与飞行控件"
                    deferred = finished = state == "defer" and len(plan)>1 and self._deferred_count+1 < len(plan)
            elif key in ("普攻", "重击"):
                if (actor in self._flight_exits and self._required.get(self._cursor)
                        and not self._issued and not flight.stable(now_ms)):
                    if flight.blocked:
                        return dict(self._frozen("核对飞行状态"), blocked="核对飞行状态")
                    self._confirmed_setup.difference_update(self._required[self._cursor])
                    # The slot has arrived, but the airborne prerequisite no
                    # longer holds. Re-entering at the same step would bypass
                    # setup checks and recurse indefinitely on this HUD frame.
                    following = self._after_unavailable(plan, self._cursor)
                    if following == self._cursor:
                        return dict(self._frozen("核对动作前提"), blocked="缺少可执行动作")
                    self._decisions.append(dict(actor=actor, decision="飞行结束，跳过依赖飞行的后续攻击"))
                    self._seek(following)
                    return self._strict_update(snapshot, party_slots, now_ms, remaining_s, skill_icon)
                finished = self._issued and remaining <= 0
                if (key=="普攻" and self._tap_window and self._cursor==self._tap_window[0]
                        and now_ms < self._tap_window[1]):
                    finished = False
                release = self._released_charge
                if key == "重击" and self._issued and release and release[0] == self._pressed_at:
                    finished = True
                    interrupted = release[1] + 20 < seconds * 1000
                    if interrupted:
                        adjustment = f"重击中断，实按{release[1]/1000:.2f}秒"
                    # Resume only a verified sustained stance, on its original
                    # clock. A paused flight needs fresh HUD evidence again.
                    deadline = self._pressed_at + seconds * 1000
                    can_resume = (release[2] and not self._charge_resumed and not self._charge_interrupted
                                  and 0 <= round(now_ms-self._pressed_at-release[1], 3) <= 1400
                                  and deadline-now_ms >= 650 and not checks.get("hp_drop"))
                    flying = (actor in self._flight_exits and flight.owned and not flight.exit_count
                              and not checks.get("e_cd") and flight.visible is True)
                    burst_mode = (actor in self._burst_stances and self._cursor > 0
                                  and plan[self._cursor-1][:2] == (actor, "Q") and checks.get("q_cd"))
                    if can_resume and flying and not flight.stable(now_ms):
                        return dict(self._frozen("核对飞行，保留剩余重击"), blocked="核对飞行")
                    if can_resume and (flying or burst_mode):
                        self._charge_deadline = deadline
                        self._charge_resumed = True
                        self._released_charge = None
                        self._issued = finished = False
                        self._elapsed = 0.
                        self._decisions.append(dict(actor=actor, decision="重击恢复核对",
                                                    remaining_ms=round(deadline-now_ms)))
                if self._charge_deadline is not None:
                    remaining = max(0., (self._charge_deadline-now_ms)/1000)
                    seconds = remaining if not self._issued else (self._charge_deadline-self._pressed_at)/1000
                    phase_ok = (flight.stable(now_ms) and flight.owned and not checks.get("e_cd")
                                if actor in self._flight_exits else checks.get("q_cd"))
                    finished |= remaining <= 0 or (not self._issued and (
                        self._charge_interrupted or remaining < .25 or not phase_ok))
                floor = online[2][self._cursor]
                if floor is not None and not finished:
                    nxt, code, _ = plan[(self._cursor + 1) % len(plan)]
                    # A non-active slot needs its own positive HUD signal.
                    if slots[nxt] not in (burst if code == "Q" else skill):
                        self._follow_ready_at = None
                    elif self._follow_ready_at is None or not 0 < now_ms - self._follow_ready_at < 600:
                        self._follow_ready_at = now_ms
                    elif self._issued and self._elapsed >= floor * 1000:
                        finished = True
                        adjustment = f"{nxt} {code}就绪，提前结束普攻{remaining:.1f}秒"
                # A fresh support rotation cannot fit into the final seconds.
                # Continue only the existing on-field normal attack. A fixed
                # deadline prevents a stale OCR reading extending it forever.
                if (finished and key == "普攻" and seconds and self._cursor == len(plan) - 1
                        and plan[0][0] != actor and remaining_s is not None and 0 < remaining_s <= 3):
                    if self._finish_until is None:
                        self._finish_until = now_ms + remaining_s * 1000
                    if now_ms < self._finish_until:
                        remaining = min(remaining_s, (self._finish_until - now_ms) / 1000)
                        finished = False
                executable = not self._issued
                hint = key if seconds else f"普攻 · {_tap_label(plan, self._cursor)}"
                if self._charge_resumed:
                    hint = "接续重击"
                if self._finish_until is not None and not finished:
                    hint = f"收尾普攻 剩余 {remaining:.1f} 秒"
                elif seconds:
                    hint += (" 最多 " if floor is not None else " 剩余 " if self._issued else " 持续 ") + f"{remaining:.1f} 秒"
            else:
                probe = snapshot.burst_ready if key == "Q" else snapshot.skill_ready
                if checks.get("q_cd" if key == "Q" else "e_cd"):
                    probe = False
                ready = active in (burst if key == "Q" else skill)
                urgent = remaining_s is not None and remaining_s > 0
                state = self._observe_skill(None if probe is None else ready and probe, now_ms, urgent)
                if probe is None and checks and urgent and not self._issued:
                    if self._unknown_since is None:
                        self._unknown_since = now_ms
                    elif now_ms - self._unknown_since >= 550:
                        state = "defer"
                else:
                    self._unknown_since = None
                # Dark Q after E can mean particles are still in flight. A timer
                # or readiness ends this short probe immediately. Never infer a hit.
                checking_energy = False
                if key == "Q" and self._energy_probe and not self._issued:
                    _, start = self._energy_probe
                    age = now_ms - start
                    window = 220 if remaining_s is not None and 0 < remaining_s <= 3 else 850
                    checking_energy = (not ready and not checks.get("q_cd") and 0 <= age < window
                                       and (remaining_s is None or remaining_s > 1))
                    if not checking_energy:
                        status = "Q已亮" if ready else "Q冷却" if checks.get("q_cd") else "未见Q就绪"
                        self._decisions.append(dict(actor=actor, decision=status, since_e_confirm_ms=round(age)))
                        self._energy_probe = None
                if ready and probe is True:
                    self._seen_ready = True
                    self._missing = 0
                    if key != "Q":
                        # Dimming alone can be hitstun or a camera flash. A
                        # single-use setup needs a glyph change or timer.
                        allow_dim = not checks or actor in self._skill_stances or actor in self._recast
                        actual = None if checks.get("hp_drop") else skill_icon
                        finished = self._skill_changed(actual, now_ms, allow_dim=allow_dim) and remaining <= 0
                    # Some skills need hits before their cooldown is visible.
                    # An acknowledged input permits only the already planned
                    # counted taps. Never fabricate cast, CD or hit confirmation.
                    if (key=="E" and not finished and self._issued and self._cursor in self._on_hit
                            and 250 <= now_ms-self._pressed_at <= 800 and self._bright>=2
                            and self._icon_state == "未知" and self._icon_change_ms is None
                            and self._icon_before is None
                            and checks.get("e_cd") is False and not any(checks.get(k) for k in
                            ("hp_drop","manual_override","flight_controls","dodging","buttons_dim"))):
                        self._decisions.append(dict(actor=actor,decision="E已发，按计划接普攻，命中待核"))
                        self._cast_result(actor, key, target, now_ms, "pending_effect", "按计划接普攻，待核对冷却")
                        self._tap_receipt = (actor, target, self._pressed_at, self._cursor+1,
                                             self._cycle, self._attempts, now_ms+self._on_hit[self._cursor][1]+850)
                        self._tap_setup = self._cursor
                        self._seek(self._cursor+1)
                        cue = self._strict_update(snapshot, party_slots, now_ms, remaining_s, skill_icon)
                        cue["adjustment"] = f"{actor} E已发 · 接普攻，命中待核"
                        return cue
                    # Retry a tap only while repeated, unobstructed post-input
                    # samples still show the same usable key. No hold or recast.
                    probe_tap = (key == "Q" and self._attempts == 1 or
                                 key == "E" and self._attempts in (1, 2)
                                 and actor not in self._recast and self._icon_state == "原图")
                    can_probe = (self._issued and probe_tap and checks and not checks.get("hp_drop")
                                 and checks.get(key.lower()+"_cd") is False
                                 and self._icon_change_ms is None and self._bright >= 2)
                    if not can_probe:
                        self._still_ready_at = None
                    elif self._still_ready_at is None:
                        self._still_ready_at = now_ms
                    elif (now_ms-self._still_ready_at >= 380 and self._elapsed >= 550
                          and self._bright >= 5):
                        self._early_retry = True
                    timeout = self._elapsed >= seconds * 1000 + 1200
                    # A first changed frame at the deadline still needs a
                    # second sample. Bound the grace period even if it flickers.
                    verifying_icon = self._icon_change_ms is not None and self._elapsed < seconds * 1000 + 1380
                    if (self._issued and checks and not finished and not verifying_icon
                            and (timeout and (key != "Q" or self._bright >= 2 or self._elapsed >= 1380)
                                 or self._early_retry and self._attempts >= 2)):
                        # A glowing button alone cannot authorize another tap.
                        # Never promote a failed probe to a cast or unlock its combo.
                        deferred = finished = True
                        self._early_retry = False
                    elif (self._issued and self._icon_change_ms is None
                            and not (key == "Q" and checks and self._bright < 2 and self._elapsed < 1380)
                            and (self._early_retry or timeout)):
                        # A rejected key may be retried, never counted as a cast.
                        if checks:
                            self._cast_result(actor, key, target, now_ms, "retry", "原技能持续就绪，允许补按一次")
                        self._issued = False
                        self._icon_before = _icon_signal(skill_icon) if key != "Q" else None
                    if key == "E" and checks and (finished or can_probe and self._early_retry):
                        self._decisions.append(dict(actor=actor, decision="E暂缓" if deferred else
                                                    "E图标确认" if finished else "E补按核对",
                                                    icon_state=self._icon_state, icon_corr=self._icon_corr,
                                                    attempts=self._attempts, elapsed_ms=round(self._elapsed)))
                    executable = not self._issued
                    hint = f"释放 {key}" if executable else f"确认 {key} 释放"
                    if seconds and remaining > 0:
                        hint = f"{key} {remaining:.1f} 秒"
                else:
                    self._early_retry = False
                    self._still_ready_at = None
                    self._icon_change_ms = None
                    # Use the same stable timer as manual casts. Two adjacent
                    # samples can be duplicates of a single animation flash.
                    code = "Q" if key == "Q" else "E"
                    evidence = checks.get(code.lower() + "_cd", not checks)
                    self._missing = self._missing + 1 if self._issued and self._seen_ready and probe is False and evidence else 0
                    if self._issued:
                        stable = not checks or self._visible_cd.get((actor, code)) == now_ms
                        finished = self._missing >= 2 and stable and remaining <= 0
                        # Q can first darken just before the retry timeout.
                        # Give this edge one short debounce window, not a
                        # fresh timeout, and never equate dimming with a cast.
                        recent_edge = (key == "Q" and checks and probe is False and self._bright
                                       and self._elapsed < 1380 and now_ms - self._dark_since < 180)
                        # A flickering timer must not keep an unconfirmed press alive forever.
                        if evidence and self._cd_probe_start is None:
                            self._cd_probe_start = now_ms
                        # After a full-screen animation, let the first returned
                        # timer debounce once even when the press was long ago.
                        expired = (self._elapsed >= seconds*1000+1380
                                   and (self._cd_probe_start is None or now_ms-self._cd_probe_start >= 300))
                        if not finished and (expired or (
                                self._elapsed >= seconds*1000+1200 and not evidence and not recent_edge)):
                            deferred = finished = bool(checks) or len(plan)>1
                    else:
                        # Do not cycle through a whole team of unusable skills
                        # over and over. Hold the last one with an attack hint.
                        cd_tail = self._cooldown_until.get((actor, "Q"), 0) - now_ms
                        checking_tail = (key == "Q" and actor in self._burst_stances
                                         and 0 < cd_tail <= 500 and checks.get("q_cd"))
                        deferred = (not checking_energy and not checking_tail and state == "defer"
                                    and self._deferred_count + 1 < len(plan))
                        if state == "cast" and not evidence and not checking_energy:
                            deferred = self._deferred_count + 1 < len(plan)
                        # In live mode a single decimal-shaped flash after
                        # dimming is insufficient. Require the observed CD edge.
                        finished = (not checks and state == "cast" and evidence) or deferred
                        edge = self._captured_edges.get((actor, code))
                        if evidence and edge is not None and 0 <= now_ms-edge <= 1500:
                            self._dark_since = edge
                            finished, deferred = True, False
                    displayed = "普攻"
                    hint = f"普攻过渡 · {key}未就绪" if probe is not None else f"普攻过渡 · 确认{key}状态"
                    if checks:
                        displayed = key
                        blocked = "核对释放" if self._issued else "技能未就绪"
                        hint = f"{key} · {blocked}"
                        if checking_energy:
                            hint = "E 后核对充能 · Q 亮即放"
                    if self._issued and remaining > 0:
                        displayed = key
                        hint = f"{key} 剩余 {remaining:.1f} 秒"
        if self._online != online:
            return self._frozen("正在更新在线规划")
        if skip_q and executable and key == "Q" and actor == owner and not finished:
            self._seek((self._cursor+1) % len(plan))
            return self._strict_update(snapshot, party_slots, now_ms, remaining_s, skill_icon)
        if finished:
            self._deferred_count = self._deferred_count + 1 if deferred else 0
            confirmed = None
            self._captured_edges.pop((actor,"E" if key=="长按E" else key),None)
            if not deferred:
                self._empty_visits.discard(actor)
                if not flight_entry:
                    self._record_cast(actor, key)
                # Start the resource clock on the confirmed input, not the
                # later frame that completed visual debouncing.
                start = self._pressed_at if self._issued and key == "E" else now_ms
                self._record_preparation(actor, key, interrupted=interrupted, now=start)
                if key in ("E","长按E","Q"):
                    self._confirmed_setup.add(self._cursor)
                    self._last_cast_at = now_ms
                    if key == "Q" and self._issued:
                        # A cooldown can appear during the burst wind-up. Only
                        # absorb the remaining startup, never add to a long cutscene.
                        self._switch_not_before = self._pressed_at + self.burst_switch_guard_ms
                        if online[3] and self._cursor == len(plan)-1:
                            self._finisher_recovery = self._switch_not_before
                    confirmed = dict(actor=actor,action=key,slot=target,
                                     reason="飞行控件" if flight_entry else
                                     "图标变化" if self._icon_change_ms is not None else "冷却反馈")
                    self._rejected_until.pop((actor, key), None)
                    self._cast_result(actor, key, target, now_ms, "confirmed", confirmed["reason"])
                self._failed_steps.clear()
            following = (self._cursor + 1) % len(plan)
            if (not deferred and key in ("E", "长按E") and following > self._cursor
                    and plan[following][:2] == (actor, "Q") and checks):
                self._energy_probe = (actor, now_ms)
            if deferred:
                # A recent negative observation is useful even if we don't know
                # when the cooldown began. Any new ready signal wins immediately.
                if checks and (probe is not True or key == "E" and self._issued):
                    code = "Q" if key=="Q" else "E"
                    self._defer_probe(actor, code, now_ms, visible_timer=checks.get(code.lower()+"_cd"))
                adjustment = f"{actor} {key}按下未确认" if self._issued else f"{actor} {key}未就绪，未发键"
                if self._issued:
                    self._notice = (f"{target}号{key}未确认", now_ms+1600)
                    # A lit icon must not immediately recycle a failed input.
                    # This is a short retry backoff, never a cooldown estimate.
                    self._rejected_until[actor, key] = now_ms + self.switch_confirm_ms
                    self._cast_result(actor, key, target, now_ms, "unconfirmed", adjustment)
                candidate = self._after_unavailable(plan, self._cursor)
                if candidate not in (self._cursor, following):
                    if self._missing_preparation(following):
                        owner, move, _ = plan[following]
                        self._decisions.append(dict(actor=owner, decision=f"缺少准备步骤，跳过{move}"))
                        adjustment += f" · {owner}跳过{move}"
                    else:
                        adjustment = f"{actor} {key}未就绪，跳过后续攻击"
                    following = candidate
            arm = bool(online[3] and self._cursor == len(plan)-2 and not deferred and not interrupted)
            arm_q = (not self._pickup_route and not deferred and not interrupted
                     and following == self._cursor+1 and plan[following][:2] == (actor, "Q")
                     and burst_window.optional(online[4].get(actor)))
            if self._pickup_route and key == "普攻" and not deferred:
                # Same visit, not a new cycle. Re-evaluate the resource at each
                # acknowledged press, preserving the remaining normal attacks.
                index, used = self._pickup_route
                self._cursor = index
                self._pickup_route = index, used+1
                self._tail_chain = None
                self._reset_step()
            else:
                if self._pickup_route and key == "重击":
                    following = self._pickup_route[1]
                self._seek(following)
            self._tail_armed = arm
            if arm_q:
                self._armed_q = actor, target
            cue = self._strict_update(snapshot, party_slots, now_ms, remaining_s, skill_icon)
            if confirmed:
                cue["confirmed"] = confirmed
                if not (arm_q and "保留Q" in self._notice[0]):
                    self._notice = (f"{target}号{key}已确认", now_ms+750)
            if adjustment:
                cue["adjustment"] = adjustment
            if deferred and checks:
                next_step = cue.get("automation") or {}
                self._decisions.append(dict(actor=actor, decision="重排剩余手法", action=key,
                                            reason=adjustment, next_actor=plan[self._cursor][0],
                                            next_action=plan[self._cursor][1], next_step=self._cursor+1,
                                            offered=next_step.get("action"), blocked=cue.get("blocked")))
            return cue
        if self._input:
            if executable and active == target:
                self._input.prompt(active, key, self._cursor)
            else:
                self._input.pause()
        self._offer = (target, displayed) if executable else None
        self._offered_at = now_ms
        command = None
        running = None
        if executable:
            command = dict(slot=target, action=displayed, step=self._cursor + 1, cycle=self._cycle,
                           duration=0.0 if displayed == "切人" else seconds)
            if displayed == "普攻" and key == "普攻" and seconds == 0:
                command["count"] = 1
            if self._early_retry and displayed in ("E","Q"):
                command["retry_ready"] = True
            if displayed == "切人" and retry_switch:
                command["retry_ready"] = True
        elif active == target and self._issued and remaining > 0:
            running = dict(slot=target, action=key, step=self._cursor + 1, cycle=self._cycle,
                           duration=seconds, remaining=remaining)
            if self._flight_hold_ended:
                running["landed"] = True
        steps = [self._step(target, names[target], displayed, target in burst)]
        if active == target and displayed == key:
            for index,(nxt, next_key, _) in enumerate(plan[self._cursor+1:self._cursor+5],self._cursor+1):
                if (online[3] and index == len(plan)-1) or (
                        next_key == "Q" and burst_window.optional(online[4].get(nxt))):
                    break
                i = slots[nxt]
                if i != active:
                    steps.append(self._step(i, names[i], "切人", i in burst))
                    break
                if next_key not in ("普攻", "重击") and i not in (burst if next_key == "Q" else skill):
                    break
                steps.append(self._step(i, names[i], next_key, i in burst))
        if self._pickup_route and key == "普攻":
            hint += " · 随后重击回收"
        if key == "Q" and actor in online[4]:
            hint += " · " + burst_window.label(online[4][actor])
        summary = f"在线 · {self._cycle}轮 {self._cursor+1}/{len(plan)} · {names[active]} · {hint}"
        return {"steps": steps, "summary": summary, "active": 0, "automation": command,
                "in_progress": running, "blocked": blocked}

    def _find(self, slot: int, key: str | None = None) -> int | None:
        for offset in range(len(self._plan)):
            i = (self._cursor + offset) % len(self._plan)
            target, action = self._plan[i]
            if target == slot and (key is None or key == action):
                return i
        return None

    def _observe(self, slot: int, ready: set[str], known: set[str], now_ms: float) -> None:
        # A break in capture, switch, or missing probe provides no evidence of use.
        continuous = (slot == self._last_active and self._last_now_ms is not None
                      and 0 < now_ms - self._last_now_ms < 600)
        if not continuous:
            self._pending.clear()
            self._recheck.clear()
            self._reappeared.clear()
            opening = self._using_online and self._last_now_ms is None
            if self._plan and self._last_active != slot and not opening:
                # Rejoin the actual player's position, even after a manual switch.
                index = self._find(slot)
                if index is not None:
                    self._cursor = index
        else:
            # A one-frame white flash just after the cooldown starts must not
            # put the spent action back into the queue.
            self._recheck.difference_update(ready & self._reappeared)
            self._reappeared = ready & self._recheck
            ready.difference_update(self._recheck)
            confirmed = (self._pending & known) - ready
            self._pending = (self._last_ready & known) - ready
            if confirmed:
                self._recheck.update(confirmed)
                self._completed.add(slot)
                if len(self._completed) == 4 and not self._using_online:
                    self._cycle += 1
                    self._completed.clear()
                if self._plan and not self._using_online:
                    # Accept only one move per observation. Never infer that an
                    # entire EQ chain fired just because both buttons went dim.
                    choices = [i for key in confirmed if (i := self._find(slot, key)) is not None]
                    if "E" in confirmed:
                        hold = self._find(slot, "长按E")
                        if hold is not None:
                            choices.append(hold)
                    if choices:
                        n = len(self._plan)
                        index = min(choices, key=lambda i: (i - self._cursor) % n)
                        self._cursor = (index + 1) % n
                elif self._plan:
                    # An unrelated skill going dark must not jump over an
                    # expected attack, a character switch or an entire cycle.
                    index = self._shown_index
                    if index is not None:
                        actor, key = self._plan[index]
                        if actor == slot and ("E" if key == "长按E" else key) in confirmed:
                            self._advance(index)
        self._last_active = slot
        self._last_now_ms = now_ms
        self._last_ready = ready

    def _advance(self, index: int) -> None:
        self._cursor = (index + 1) % len(self._plan)
        if not self._cursor and self._using_online:
            self._cycle += 1

    def _acknowledge(self, slot: int, ready: set[str], now_ms: float) -> None:
        if not self._input:
            return
        cue = self._input.take(slot)
        if cue:
            _, action, index = cue
            if action in ("普攻", "重击") and self._plan and index == self._shown_index:
                if self._plan[index] == (slot, action):
                    self._advance(index)
                    self._input.pause()
            elif action in ("E", "长按E", "Q"):
                # A pressed key can be refused by the game. Only the HUD
                # transition in _observe can actually commit the skill.
                self._confirm = (slot, "E" if action == "长按E" else action, now_ms + 850)
        if self._confirm:
            actor, key, deadline = self._confirm
            if actor != slot or key not in ready or now_ms > deadline:
                self._confirm = None

    def _planned_queue(self, active: int, available: dict[str, set[int]]) -> list[tuple[int, str]]:
        """Preview a named plan, ending at the next unverified character switch."""
        queue = []
        for i in range(len(self._plan)):
            slot, key = self._plan[(self._cursor + i) % len(self._plan)]
            ready = slot in available.get("E" if key == "长按E" else key, ())
            if slot != active:
                queue.append((slot, "切人"))
                # No speculative off-field E. Re-evaluate it after the switch.
                if ready:
                    queue.append((slot, key))
                break
            if key in ("重击", "普攻") or ready:
                if (slot, key) in queue and key not in ("普攻", "重击"):
                    break
                queue.append((slot, key))
        return queue

    @staticmethod
    def _mapping(extra: Mapping[str, Any], *names: str) -> Mapping[Any, Any] | None:
        for name in names:
            value = extra.get(name)
            if isinstance(value, Mapping):
                return value
        return None

    @staticmethod
    def _slots_from_extra(extra: Mapping[str, Any], *names: str) -> set[int]:
        for name in names:
            value = extra.get(name)
            if isinstance(value, Mapping):
                return {int(k) for k, ready in value.items() if ready is True and str(k) in ("1", "2", "3", "4")}
            if isinstance(value, (list, tuple, set, frozenset)):
                return {int(k) for k in value if str(k) in ("1", "2", "3", "4")}
        return set()

    @staticmethod
    def _suppress_cooldowns(slots: set[int], remaining: Mapping | None) -> None:
        for slot in tuple(slots):
            if not remaining:
                return
            value = remaining.get(slot, remaining.get(str(slot)))
            try:
                if value is not None and float(value) > 0:
                    slots.discard(slot)
            except (ValueError, TypeError):
                # Ignore malformed supplemental OCR fields, retain the HUD probe.
                continue

    @classmethod
    def _ready_slots(cls, snapshot: HudSnapshot, party: tuple[tuple[int, str], ...]) -> tuple[set[int], set[int]]:
        extra = snapshot.extra if isinstance(snapshot.extra, Mapping) else {}
        known = {slot for slot, _ in party}

        burst = {int(slot) for slot in snapshot.burst_ready_slots if str(slot) in ("1", "2", "3", "4")}
        burst.update(cls._slots_from_extra(extra, "burst_ready_slots", "burst_ready_by_slot"))
        if snapshot.burst_ready and snapshot.active_slot in known:
            burst.add(int(snapshot.active_slot))

        skill = cls._slots_from_extra(extra, "skill_ready_slots", "skill_ready_by_slot", "e_ready_slots")
        if snapshot.skill_ready and snapshot.active_slot in known:
            skill.add(int(snapshot.active_slot))

        # A positive remaining cooldown is authoritative and suppresses a
        # stale ready pixel.  Zero/negative values are not treated as ready;
        # the HUD must still report readiness.
        cooldowns = cls._mapping(extra, "skill_cooldowns", "cooldowns", "cooldown_remaining_ms")
        cls._suppress_cooldowns(skill, cooldowns)
        burst_cooldowns = cls._mapping(extra, "burst_cooldowns", "q_cooldowns")
        cls._suppress_cooldowns(burst, burst_cooldowns)
        return burst & known, skill & known

    @staticmethod
    def _step(slot: int, name: str, action: str, burst_ready: bool) -> dict[str, Any]:
        return {
            "name": f"{slot} {name}",
            "action": action,
            "element": "",
            "burst_ready": bool(burst_ready),
        }

    def update(self, snapshot: HudSnapshot, party_slots: dict[int, str], now_ms: float,
               remaining_s: float | None = None, skill_icon: Image.Image | None = None) -> dict[str, Any]:
        if self.online_only:
            if getattr(snapshot, "scene", "") != "combat":
                return self._frozen("等待战斗画面，保留当前步骤")
            cue = self._strict_update(snapshot, party_slots, now_ms, remaining_s, skill_icon)
            if (self._bound and not self._bound[5] and
                    ((getattr(snapshot, "extra", None) or {}).get("checks") or {}).get("shield_state") == "present"):
                cue["summary"] = "未规划破盾 · 请辅助破盾 · " + cue["summary"]
            if now_ms < self._notice[1]:
                cue["receipt"] = self._notice[0]
            if self._decisions:
                cue["decisions"], self._decisions = self._decisions, []
            if self._cast_events:
                cue["cast_events"], self._cast_events = self._cast_events, []
            if self._manual_confirmed:
                cue.setdefault("confirmed", self._manual_confirmed)
                self._manual_confirmed = None
            return cue
        if getattr(snapshot, "scene", "") != "combat":
            self.reset()
            return {"steps": [], "active": 0, "summary": "非战斗，已重置"}

        party = tuple(sorted((int(slot), str(name).strip()) for slot, name in party_slots.items()
                             if name and str(name).strip() and str(slot) in ("1", "2", "3", "4")))
        online = self._online
        if party != self._party or online != self._bound:
            self.reset()
            self._party = party
            self._bound = online
            slots = {_name(name): slot for slot, name in party}
            if online and online[0] == slots.keys():
                self._using_online = True
                self._plan = tuple((slots[name], key) for name, key, _ in online[1])
            else:
                self._plan = _match_plan(party)
        # A visible slot suffices for coaching while name OCR warms up.
        names = {i: f"{i}号位" for i in range(1, 5)}
        names.update(party)
        slot = snapshot.active_slot
        if slot not in names:
            self.pause_input()
            self._pending.clear()
            self._last_active = None
            return {"steps": [], "active": -1, "summary": "等待确认当前出战角色", "automation": None}

        burst, skill = self._ready_slots(snapshot, tuple(names.items()))
        available = {"E": skill, "Q": burst}
        ready = {key for key, slots in available.items() if slot in slots}
        known = {key for key, flag in (("E", snapshot.skill_ready), ("Q", snapshot.burst_ready))
                 if flag is not None}
        if self._last_active != slot or self._last_now_ms is None or now_ms - self._last_now_ms >= 600:
            self.pause_input()
        previous = self._cursor
        self._observe(slot, ready, known, now_ms)
        if previous != self._cursor:
            self.pause_input()
        self._acknowledge(slot, ready, now_ms)
        for key in self._recheck:
            available[key].discard(slot)

        if self._pending and (not ready or self._plan):
            # A transient dark frame must not immediately send the user to
            # another slot. Also avoid recommending an unverified ability.
            queue = [(slot, "等待")]
        elif self._plan:
            queue = self._planned_queue(slot, available)
        else:
            # No guessed roles. Use the observed skill before the burst and
            # put unspent, visibly ready teammates first in cyclic order.
            queue = [(slot, key) for key in available if key in ready]
            order = sorted((burst | skill) - {slot},
                           key=lambda i: (i in self._completed, (i - slot) % 4))
            for target in order:
                if len(queue) + 2 > 5:
                    break
                queue.extend(((target, "切人"), (target, "E" if target in skill else "Q")))
        if not queue:
            queue = [(slot, "普攻")]
        target, action = queue[0]
        if action != "等待":
            self._shown_index = self._find(target, action) if self._plan else None
        if self._input:
            if target == slot and (self._shown_index is not None or action in ("E", "Q", "长按E")):
                self._input.prompt(slot, action, self._shown_index if self._shown_index is not None else -1)
            else:
                self._input.pause()
        if action == "切人":
            hint = f"切 {target} 号位" + (f" {names[target]}" if target in dict(party) else "")
        elif action == "普攻":
            hint = "普攻" if self._using_online else "普攻，等待技能就绪"
        elif action == "重击":
            hint = "长按普攻打重击"
        elif action == "等待":
            hint = "等待技能状态确认"
        elif action == "长按E":
            hint = "长按 E"
        else:
            hint = f"释放 {action}"
        if self._confirm:
            hint = "等待技能冷却确认"
        summary = f"第 {self._cycle} 轮 · 当前：{names[slot]} · {hint}"
        if self._using_online:
            index = self._shown_index if self._shown_index is not None else self._cursor
            summary = f"在线 · {index + 1}/{len(self._plan)} · " + summary
        steps = [self._step(i, names[i], key, i in burst) for i, key in queue[:5]]
        return {"steps": steps, "active": 0, "summary": summary, "automation": None}
