"""Short-lived battle readings. OCR and enemy HP measurement never block the HUD."""
from __future__ import annotations

import threading
import time

from .enemy_tracker import EnemyTracker, MAX_GAP_MS


_INTERVAL_MS = 300
_HEALTH_MS = 100
_GATE_MS = 1100
_HOLD_MS = 1700
_TARGET_MAX_AGE_MS = 3 * _HEALTH_MS


class _StageCountdown:
    """Classify the unsigned MM:SS clock without using it to arm combat."""

    def __init__(self):
        self.last = None
        self.first = self.low = self.high = 0
        self.drops = 0

    def observe(self, stamp, value):
        if value is None or (self.last and stamp <= self.last[0]):
            return
        if not _number(value) or value > 99 * 60 + 59:
            self.last = None
            return
        # Each whole-second display implies a finish time with up to one
        # second of rounding error. Allow 200 ms of additional capture jitter.
        # Check the whole run so rapid one-digit jumps cannot accumulate.
        end = stamp + 1000 * value
        if (not self.last or stamp - self.last[0] > 2500 or value > self.last[1]
                or max(self.high, end) - min(self.low, end) > 1200):
            self.low = self.high = end
            self.first = stamp
            self.drops = 0
        else:
            self.low, self.high = min(self.low, end), max(self.high, end)
            self.drops += int(value < self.last[1])
        self.last = stamp, value

    def sample(self, now):
        # A brief OCR gap may preserve the direction but cannot refresh the
        # measurement. Never interpolate a final second or synthesize zero.
        if (self.last and self.drops >= 2 and self.last[0] - self.first >= 1000
                and 0 <= now - self.last[0] <= _HOLD_MS):
            return self.last
        return None


def _progress(frame):
    from .combat_progress import read_combat_progress
    return read_combat_progress(frame)


def _health(frame):
    from .enemy_health import read_enemy_bars
    from .combat_telemetry import boss_shield_sample, theater_boss
    bars = read_enemy_bars(frame)
    boss = theater_boss(frame)
    if boss is not None:
        scale = min(frame.width / 2560, frame.height / 1440)
        # The stationary top strip is independent from moving overhead labels.
        x, y = round(frame.width/2 - 270*scale), round(109*scale)
        bars = [b for b in bars if abs(b["y"]-y)>15*scale or abs(b["x"]-x)>18*scale]
        bars.insert(0,dict(x=x, y=y, width=round(540*scale), height=round(12*scale), percent=boss, boss=True))
        shield = boss_shield_sample(frame)
        if shield == 0:
            bars[0]["shield_clear"] = True
        elif shield is not None:
            bars[0]["shield_percent"] = shield
    from .enemy_shield import read_enemy_shield
    for bar in bars:
        if not bar.get("boss"):
            bar.update(read_enemy_shield(frame, bar) or {})
    return bars


def _number(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def elemental_sample(rows, stamp):
    if any(r.get("boss") for r in rows):
        return None
    visible = [r for r in rows if r.get("shield_element")]
    if len(visible) != 1:
        return None
    row = visible[0]
    pct, element, track = row.get("shield_percent"), row.get("shield_element"), row.get("track_id")
    if track is not None and isinstance(element, str) and element and _number(pct) and 1 <= pct <= 100:
        return track, element, stamp, pct
    return None


class _BossShield:
    """Only committed health frames count. Unknown evidence breaks the run."""

    def __init__(self):
        self.key = None

    def observe(self, rows, stamp):
        bosses = [row for row in rows if row.get("boss") and row.get("track_id") is not None]
        row = bosses[0] if len(bosses) == 1 else {}
        pct = row.get("shield_percent")
        clear = row.get("shield_clear") is True
        if (clear and "shield_percent" in row) or (not clear and not (_number(pct) and 1 <= pct <= 100)):
            self.key = None
            return {}
        key = row["track_id"], clear
        # Disappearance needs stronger evidence than a visible filled strip.
        gap = _TARGET_MAX_AGE_MS if clear else 5 * _HEALTH_MS
        if self.key != key or not 0 < stamp - self.last <= gap:
            self.key, self.first, self.count = key, stamp, 0
        self.last = stamp
        self.count += 1
        required = 3 if clear else 2
        if self.count < required or stamp - self.first < (required - 1) * _HEALTH_MS:
            return {}
        if clear:
            return dict(shield_state="absent")
        return dict(shield_state="present", shield_percent=pct)


def single_target_hp(reading):
    """One freshly matched bar only. A zero loss is a valid comparison."""
    if not isinstance(reading, dict):
        return None
    age, hp, loss = (reading.get(k) for k in ("age_ms", "lowest_hp", "drop_pp"))
    if (not _number(age) or age > _TARGET_MAX_AGE_MS or not _number(hp) or not 1 <= hp <= 100
            or not _number(loss) or hp + loss > 100):
        return None
    if any(type(reading.get(k)) is not int or reading[k] != 1
           for k in ("visible_count", "compared_count")):
        return None
    if "boss_percent" in reading and (not _number(reading["boss_percent"]) or reading["boss_percent"] != hp):
        return None
    return hp


def _target_prompt(frame, label):
    if not label or not getattr(frame,"width",0):
        return False
    from .roster_scan import _strip, _recognize
    scale = min(frame.width/2560, frame.height/1440)
    w, h = frame.width, frame.height
    strips = [_strip(frame,(round(w/2-600*scale),round(y*h),round(w/2+600*scale),round(y*h+76*scale)))
              for y in (.18,.24,.65)]
    return any(label in "".join(s.split()) for s in _recognize(None,strips).values() if isinstance(s,str))


def _defense(frame, clock):
    """Identify the defense objective and its distinct threshold, never a bare timer."""
    if not _number(clock) or not getattr(frame,"width",0):
        return None
    import re
    from .roster_scan import _strip, _recognize
    scale = min(frame.width/2560, frame.height/1440)
    strips = [_strip(frame,tuple(round(v*scale) for v in box))
              for box in ((103,326,385,378),(200,385,565,427))]
    labels = _recognize(None,strips)
    line, goal = [re.sub(r"\s+", "", labels.get(s,"")) for s in strips]
    current = re.fullmatch(r"守护(?:地脉)?镇石[:：]?(\d{1,3})[%％]",line)
    threshold = re.fullmatch(r"维持(?:地脉)?镇石耐久度不低于(\d{1,3})[%％]",goal)
    if current and threshold and int(current[1])<=100 and 0<int(threshold[1])<=100:
        return (int(current[1]),int(threshold[1]),clock)
    return None


def _readings(raw):
    """Keep valid zeros. A missing count or clock is not evidence of completion."""
    raw = raw if isinstance(raw, dict) else {}
    killed, total = raw.get("defeated"), raw.get("total")
    count = ((killed, total) if _number(killed) and _number(total)
             and 0 <= killed <= total and total > 0 else None)
    left, limit = raw.get("remaining"), raw.get("limit")
    if not (_number(limit) and limit > 0):
        limit = None
    # The general stage clock can remain visible after the star timer vanishes.
    # Do not manufacture challenge evidence by subtracting elapsed from limit.
    clock = (left, limit) if _number(left) and (limit is None or left <= limit) else None
    return count, clock


class BattleMeter:
    """Independent objective and health clocks. Reset invalidates both."""

    def __init__(self, diagnostics, backend=None):
        self._log = diagnostics
        self._lock = threading.Lock()
        self._worker = self._fast = None
        self._epoch = 0
        self._tracker = EnemyTracker(backend)
        # A cold SciPy import can outlast the validity of the first HUD frame.
        # Prepare once during session construction, before capture starts.
        self._tracker.prepare()
        self.reset()

    def reset(self):
        with self._lock:
            self._epoch += 1
            self._target_label = ""
            self._location = self._discovery = None
            self._label_epoch = 0
            self._target_seen = -float("inf")
            self._checked = self._sampled = self._hp_sampled = self._hp_committed = -float("inf")
            self._count_confirmed = self._clock_confirmed = -float("inf")
            self._defense_confirmed = -float("inf")
            self._stone = None
            self._count = self._clock = self._hp = None
            self._stage = _StageCountdown()
            self._shield = _BossShield()
            from .enemy_shield import ElementBreak
            self._element_break = ElementBreak()
            self._element_sample = None
            self._tracker.reset()
            self._feedback = None
            self._done = False

    def track_target(self, label, now):
        with self._lock:
            if label != self._target_label:
                self._target_label = label
                from .target_locator import TargetDiscovery
                self._label_epoch += 1
                self._location = None
                self._discovery = TargetDiscovery() if label else None
                self._target_seen = -float("inf")
            return bool(label and 0 <= now-self._target_seen < 1800)

    def target_location(self, label, now):
        with self._lock:
            if label and label == self._target_label and self._location and 0 <= now-self._location[0] <= 550:
                sample = self._location[1]
                if sample.get("state") == "candidate":
                    return {"state":"candidate"}
                return dict(sample)
            return {"state":"unknown"}

    def active(self, now_ms):
        with self._lock:
            return self._active(now_ms)

    def objective_snapshot(self, now_ms):
        """Expose the last validated reading and its age, without extrapolation."""
        with self._lock:
            def fresh(sample):
                if sample and 0 <= now_ms-sample[0] <= _HOLD_MS:
                    return *sample[1], round(now_ms-sample[0])
                return None, None, None
            defeated, total, count_age = fresh(self._count)
            remaining, limit, clock_age = fresh(self._clock)
            data = dict(defeated=defeated, total=total, count_age_ms=count_age,
                        star_remaining_s=remaining, star_limit_s=limit, star_age_ms=clock_age)
            stage = self._stage.sample(now_ms)
            if stage:
                data.update(stage_remaining_s=stage[1], stage_age_ms=round(now_ms-stage[0]))
            if self._stone and 0 <= now_ms-self._stone[0] <= _HOLD_MS:
                hp, target, left = self._stone[1]
                data.update(monolith_percent=hp,monolith_target=target,defense_remaining_s=left,
                            monolith_age_ms=round(now_ms-self._stone[0]))
            return data

    def remaining(self, now_ms):
        with self._lock:
            if self._clock and 0 <= now_ms-self._clock[0] <= _HOLD_MS:
                if self._clock[1][0] == 0 and not self._done and (stage := self._stage.sample(now_ms)):
                    return stage[1]
                return self._clock[1][0]
            stage = self._stage.sample(now_ms)
            return stage[1] if stage and not self._done else None

    def feedback(self, now_ms) -> dict:
        """Fresh visible evidence only, never the HUD's briefly held health text.

        drop_pp is the largest single comparable loss, not a sum over targets.
        None denotes no reliable comparison. Zero means a comparison was made.
        """
        with self._lock:
            if self._feedback is None:
                return {}
            stamp, data = self._feedback
            age = now_ms - stamp
            if not 0 <= age <= MAX_GAP_MS:
                return {}
            result = dict(data, age_ms=round(age))
            if age > _TARGET_MAX_AGE_MS:
                result.pop("shield_state", None)
                result.pop("shield_percent", None)
                result.pop("element_bar", None)
                result.pop("element_break", None)
            return result

    def _active(self, now):
        confirmed = max(self._count_confirmed, self._clock_confirmed, self._defense_confirmed)
        return not self._done and 0 <= now-confirmed <= _GATE_MS

    def observe(self, frame, now_ms, *, health_only=False):
        with self._lock:
            self._checked = max(now_ms, self._checked)
            # Confirm a newly observed objective promptly. Keep the slower cadence
            # for stable objectives and for views that lack any combat counter.
            first = (any(s and s[0] == self._sampled for s in (self._count, self._clock, self._stone))
                     and not self._active(now_ms))
            interval = _HEALTH_MS if first and not self._done else _INTERVAL_MS
            if (not health_only and frame is not None and now_ms == self._checked and now_ms-self._sampled >= interval
                    and (self._worker is None or not self._worker.is_alive())):
                self._sampled = self._hp_sampled = now_ms
                self._worker = threading.Thread(
                    target=self._read, args=(frame, now_ms, self._epoch),
                    daemon=True, name="theater-battle-meter")
                self._worker.start()
            elif (frame is not None and now_ms == self._checked and now_ms-self._hp_sampled >= _HEALTH_MS
                  and (self._fast is None or not self._fast.is_alive())):
                self._hp_sampled = now_ms
                self._fast = threading.Thread(
                    target=self._read_health, args=(frame, now_ms, self._epoch, [], True),
                    daemon=True, name="theater-enemy-bars")
                self._fast.start()
            return self._text(now_ms)

    def _text(self, now):
        parts = []
        if self._stone and 0 <= now-self._stone[0] <= _HOLD_MS:
            hp, target, left = self._stone[1]
            parts.append(f"镇石 {hp}% · 明星≥{target}% · 剩 {left//60:02}:{left%60:02}")
        if self._count and 0 <= now-self._count[0] <= _HOLD_MS:
            parts.append("击败 %d/%d" % self._count[1])
        if self._clock and 0 <= now-self._clock[0] <= _HOLD_MS:
            if self._clock[1][0] == 0 and not self._done and (stage := self._stage.sample(now)):
                parts.append(f"明星结束 · 本幕剩 {stage[1]}秒")
            else:
                parts.append(f"挑战剩 {self._clock[1][0]}秒")
        elif self._active(now) and (stage := self._stage.sample(now)):
            parts.append(f"本幕剩 {stage[1]}秒")
        if self._hp and 0 <= now-self._hp[0] <= _GATE_MS:
            parts.append("敌血 " + "/".join(f"{p}%" for p in self._hp[1]))
        if self._feedback and 0 <= now-self._feedback[0] <= _TARGET_MAX_AGE_MS:
            shield = self._feedback[1].get("shield_percent")
            element = self._feedback[1].get("element_bar")
            if element:
                parts.append(f"{element['element']}盾 {element['percent']}%")
            elif shield is not None:
                parts.append(f"敌盾 {shield}%")
            elif self._feedback[1].get("shield_state") == "absent":
                parts.append("未见黄盾")
        return " · ".join(parts)

    def _read_health(self, frame, stamp, epoch, errors, fast):
        start = time.monotonic()
        bars = []
        size = getattr(frame, "size", None)
        try:
            # One detector pass supplies the HUD percentages and diagnostic geometry.
            visible = tuple(_health(frame))
            bars = [b for b in visible if isinstance(b, dict)]
            values = (b["percent"] if isinstance(b, dict) else b for b in visible)
            hp = tuple(p for p in values if _number(p) and p <= 100)
            visible_count = len(hp)
            if visible_count != len(visible):
                # Do not infer an isolated target by filtering out a bad bar.
                bars = []
        except Exception as exc:
            errors.append("health:" + type(exc).__name__)
            hp = ()
            bars = []
            visible_count = None
        if bars and self._log and not getattr(self, "_logged_backend", False):
            self._log.emit("enemy_tracker", tracker=self._tracker.backend,
                           fallback=self._tracker.fallback)
            self._logged_backend = True
        with self._lock:
            if (epoch != self._epoch or stamp <= self._hp_committed
                    or not 0 <= self._checked-stamp <= MAX_GAP_MS
                    or time.monotonic()-start > MAX_GAP_MS/1000):
                return {}
            self._hp_committed = stamp
            if hp:
                self._hp = stamp, hp
            previous = self._feedback
            rows = self._tracker.update(bars, stamp, size)
            losses = [row["drop_pp"] for row in rows if row["drop_pp"] is not None]
            metrics = dict(visible_count=visible_count, lowest_hp=min(hp, default=None),
                           drop_pp=max(losses, default=None), compared_count=len(losses))
            if bars and bars[0].get("boss"):
                metrics["boss_percent"] = bars[0]["percent"]
                tracks = [row["track_id"] for row in rows if row.get("boss") and row.get("track_id") is not None]
                if len(tracks) == 1:
                    metrics["boss_track"] = tracks[0]
            metrics.update(self._shield.observe(rows, stamp))
            # An overhead secondary bar is independent of the boss meter.
            current = elemental_sample(rows, stamp)
            old = self._element_sample
            if current and old and current[:2] == old[:2] and 0 < stamp-old[2] <= _TARGET_MAX_AGE_MS:
                metrics["element_bar"] = dict(element=current[1], percent=current[3], track=current[0])
            cleared = self._element_break.observe(frame, rows, stamp, metrics.get("element_bar"))
            if cleared is not None:
                metrics["element_break"] = cleared
            self._element_sample = current
            self._feedback = (stamp, metrics) if visible_count is not None else None
        gap = round(stamp-previous[0]) if previous else None
        fields = dict(frame_size=size, enemy_bars=rows, sample_gap_ms=gap, tracker=self._tracker.backend,
                      health_ms=round((time.monotonic()-start)*1000, 2), sample_ms=round(stamp), **metrics)
        if fast and self._log:
            self._log.emit("enemy_tracker", fast=True, errors=errors, **fields)
        return fields

    def _read(self, frame, stamp, epoch):
        start = time.monotonic()
        errors = []
        fields = self._read_health(frame, stamp, epoch, errors, False)
        with self._lock:
            label, generation = self._target_label, self._label_epoch
            discovery = self._discovery
            prompted = 0 <= stamp-self._target_seen < 1800
        stone = boss_clock = None
        try:
            raw = _progress(frame)
            count, clock = _readings(raw)
            elapsed_clock = raw.get("elapsed") if isinstance(raw, dict) else None
            if "boss_percent" in fields:
                from .combat_telemetry import _stage_clock
                try:
                    boss_clock = _stage_clock(frame)
                except Exception as exc:
                    errors.append("boss_clock:" + type(exc).__name__)
            if not count and not clock and "boss_percent" not in fields:
                stone = _defense(frame, elapsed_clock)
                if stone:
                    elapsed_clock = None
        except Exception as exc:
            errors.append("progress:" + type(exc).__name__)
            count = clock = elapsed_clock = None
        elapsed = round((time.monotonic()-start)*1000)
        with self._lock:
            if (epoch != self._epoch or not 0 <= self._checked-stamp <= _GATE_MS
                    or elapsed > _GATE_MS):
                return
            self._update(stamp, count, clock)
            if stone:
                self._stage = _StageCountdown()
            else:
                self._stage.observe(stamp, boss_clock if "boss_percent" in fields else elapsed_clock)
            stage = self._stage.sample(stamp)
            # The star condition is fixed within a fight. A single bad OCR
            # digit must not replace a confirmed target in the HUD.
            if (stone and self._stone and stamp-self._defense_confirmed <= _GATE_MS
                    and stone[1]!=self._stone[1][1]):
                stone = None
            if stone:
                durability, target, left = stone
                if not durability or not left:
                    self._defense_confirmed = -float("inf")
                elif self._stone and 0 < stamp-self._stone[0] <= _GATE_MS:
                    old, goal, timer = self._stone[1]
                    if target == goal and durability <= old and left <= timer:
                        self._defense_confirmed = stamp
                self._stone = stamp,stone
            text = self._text(stamp)
            confirmed = self._active(stamp)
        if label and "boss_percent" in fields:
            # Read the prompt before advancing the background reference. A
            # target can spawn on the very frame which contains the first hint.
            try:
                if _target_prompt(frame, label):
                    with self._lock:
                        if epoch == self._epoch and generation == self._label_epoch:
                            self._target_seen = stamp
                            prompted = True
                            fields["target_prompt"] = label
            except Exception as exc:
                errors.append("target_prompt:" + type(exc).__name__)
            try:
                from .target_locator import locate, confirm
                result = locate(frame, label)
                if result["state"] == "no_template" and discovery:
                    result = discovery.observe(frame, stamp, prompted) or result
                with self._lock:
                    if epoch == self._epoch and generation == self._label_epoch:
                        self._location = stamp, confirm(self._location, result, stamp)
                        fields["special_target"] = dict(label=label, **self._location[1])
            except Exception as exc:
                errors.append("target_location:" + type(exc).__name__)
        if self._log:
            self._log.emit("battle_meter", message=text, active=confirmed, errors=errors,
                           monolith_percent=stone[0] if stone else None,monolith_target=stone[1] if stone else None,
                           defense_remaining_s=stone[2] if stone else None,
                           elapsed_clock_s=elapsed_clock,
                           boss_clock_s=boss_clock,
                           stage_remaining_s=stage[1] if stage else None,
                           defeated=count[0] if count else None, total=count[1] if count else None,
                           star_remaining_s=clock[0] if clock else None, star_limit_s=clock[1] if clock else None,
                           elapsed_ms=elapsed, **fields)

    def _update(self, now, count, clock):
        # The optional star challenge can time out while combat continues.
        # Only a completed kill counter stops both sources of evidence.
        if count and count[0] == count[1]:
            self._done = True
        if count:
            if self._count and 0 < now-self._count[0] <= _GATE_MS:
                old, total = self._count[1]
                if count[1] == total and count[0] >= old:
                    self._count_confirmed = now
                else:
                    count = None
            if count:
                self._count = now, count
        if clock and clock[0] == 0:
            self._clock_confirmed = -float("inf")
            self._clock = now, clock
        elif clock:
            if self._clock and 0 < now-self._clock[0] <= _GATE_MS:
                old, limit = self._clock[1]
                if (0 <= old-clock[0] <= 2 and
                        (not limit or not clock[1] or limit == clock[1])):
                    self._clock_confirmed = now
                else:
                    clock = None
            if clock:
                self._clock = now, clock
