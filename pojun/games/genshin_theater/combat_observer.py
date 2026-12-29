"""Small, synchronous HUD checks for frame-to-frame action verification."""
import cv2
import numpy as np
from .switch_probe import read_switch_locked
from .movement_hud import flight_controls


def _tile(frame, box):
    return np.asarray(frame.crop(tuple(round(v * (frame.width/2560 if i%2==0 else frame.height/1440))
                                       for i,v in enumerate(box))).convert("RGB"))


def _countdown(tile):
    # Two or more bright digits and a small decimal point low on the same baseline.
    if min(tile.shape[:2]) < 6:
        return False
    mask = cv2.inRange(tile, (232,232,232), (255,255,255))
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    h, w = mask.shape
    digits, points = [], []
    for x,y,b,d,area in stats[1:]:
        if .39*h <= d <= .93*h and .045*w <= b < .32*w and .5*h < y+d <= .98*h:
            digits.append(x+b/2)
        if .045*h <= d < .27*h and b <= .25*h and y > .48*h and area >= 1:
            points.append(x+b/2)
    return len(digits)>=2 and any(min(digits)<x<max(digits) for x in points)


def _health(frame):
    # The white HP text obscures the middle. Abstain when the endpoint is hidden.
    bar = _tile(frame, (1077,1343,1483,1353))
    if min(bar.shape[:2])<2:
        return None
    r,g,b = bar.astype(np.int16).transpose(2,0,1)
    green = ((g>150)&(g>r+16)&(r>b+40)).mean(axis=0)>.5
    w = len(green)
    red = ((r>=228)&(g>=58)&(g<=115)&(abs(g-b)<18)).mean(axis=0)>.6
    left = max(1,w//80)
    if red[left:left*2].mean()>.7:
        # The red fill starts at the bar origin. Reject red animation flashes.
        off = np.flatnonzero(~red[left:])
        if len(off):
            n = int(off[0])+left
            if n <= .29*w and red[n:].mean()<.06:
                return max(1,round(100*n/w))
    end = np.flatnonzero(green)
    if not len(end) or green[:max(1,w//12)].mean()<.6:
        return None
    n = end[-1]+1
    if .28*w<n<.71*w or green[:n].mean()<.62:
        return None
    return round(100*n/w)


class CombatObserver:
    def __init__(self):
        self.slot = self.hp = self.next_hp = None
        self.last = self.entered = self.hit_until = -1e9

    def observe(self, frame, snapshot, now):
        slot = snapshot.active_slot
        if not slot or min(frame.size)<360:
            return {}
        if slot != self.slot or not 0 < now-self.last < 500:
            self.slot, self.entered, self.hp, self.next_hp = slot, now, None, None
            self.hit_until = -1e9
        self.last = now
        # Require stable repeated samples without spending three 100 ms ticks on a swap.
        if now-self.entered < 80:
            return {"settling": True}
        hp = _health(frame)
        stable_hp = None
        if hp is not None:
            if self.next_hp is not None and abs(hp-self.next_hp)<=1:
                if self.hp is not None and self.hp-hp>=2:
                    self.hit_until = now+220
                self.hp = hp
                stable_hp = hp
            self.next_hp = hp
        else:
            self.hp = self.next_hp = None
        e = _tile(frame,(2228,1306,2304,1340))
        q = _tile(frame,(2370,1274,2480,1324))
        e_cd, q_cd = _countdown(e), _countdown(q)
        from .skill_timer import read_remaining_ms
        timers = {}
        if e_cd:
            snapshot.skill_ready = False
            timers["E"] = read_remaining_ms(e)
        if q_cd:
            snapshot.burst_ready = False
            timers["Q"] = read_remaining_ms(q)
        # During animations both skill glyphs can be suppressed together.
        e_lit = (e.min(axis=2)>211).mean()>.025
        q_lit = (q.min(axis=2)>211).mean()>.025
        blocked = not (e_lit or q_lit or e_cd or q_cd)
        return dict(settling=False, hp=hp, stable_hp=stable_hp, hp_drop=now<self.hit_until,
                    low_hp=bool(self.hp and hp and max(self.hp,hp)<=29),
                    switch_cd=read_switch_locked(frame,slot), flight_controls=flight_controls(frame),
                    e_cd=e_cd,q_cd=q_cd,buttons_dim=blocked,
                    timers_ms={k:v for k,v in timers.items() if v is not None})
