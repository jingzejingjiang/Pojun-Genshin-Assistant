"""Debounce the paired movement controls independently of the rotation cursor."""
from dataclasses import dataclass


class LandingRecovery:
    """Learn only from a bounded retry after our own confirmed flight exit."""

    def __init__(self):
        self.guard = {}
        self.landing = self.first = None

    def ground(self, actor, origin, first_ground_ms):
        self.landing = actor, origin, first_ground_ms
        self.first = None

    def clear(self):
        self.landing = self.first = None

    def pending(self, actor, origin, now):
        if self.landing and self.landing[:2] == (actor, origin):
            return now-self.landing[2] < self.guard.get(actor, 0)
        return False

    def pressed(self, target, now):
        if self.landing and self.first is None:
            self.first = target, now

    def retry(self, origin, target, now, limit):
        # Called only after continuous stable observations of the old slot.
        if not self.landing or not self.first:
            return
        actor, slot, ground = self.landing
        expected, pressed = self.first
        self.clear()
        if slot != origin or target != expected or not 0 <= pressed-ground < limit:
            return
        # Probe between the rejected early press and the normal retry.
        # A later clean first switch keeps this window for the current fight.
        delay = min(limit, (pressed+now)/2-ground)
        self.guard[actor] = delay
        return dict(actor=actor, decision="落地后原槽持续未变，调整下次切人",
                    first_ms=round(pressed-ground), retry_ms=round(now-ground), guard_ms=round(delay))


@dataclass
class FlightPhase:
    actor: str = ""
    blocked: bool = False
    entered: bool = False
    owned: bool = False
    released: float | None = None
    exit_at: float | None = None
    exit_count: int = 0
    retry_cancelled: bool = False
    visible: bool | None = None
    since: float = 0.
    last: float | None = None

    def observe(self, actor, checks, now):
        """Return the first ground sample after sustained flight, once per landing."""
        if self.actor != actor:
            self.__init__(actor)
        if self.last == now:
            return
        visible = checks.get("flight_controls")
        if type(visible) is not bool or checks.get("buttons_dim") or checks.get("dodging"):
            self.visible = None
            return
        if visible != self.visible or self.last is None or not 0 < now-self.last < 500:
            self.since = now
        self.visible, self.last = visible, now
        if visible:
            self.blocked = True
            if now-self.since >= 60:
                self.entered = True
        elif self.blocked and now-self.since >= (180 if checks.get("e_cd") or not self.entered else 450):
            start = self.since if self.entered else None
            self.__init__(actor)
            return start

    def stable(self, now):
        return self.visible is True and self.last == now and now-self.since >= 60

    def can_cancel(self, now, confirmation_ms):
        if not self.owned or not self.stable(now):
            return False
        # The shot release animation can swallow an immediate skill tap.
        # Never repeat on the basis of a timer alone. Require fresh positive
        # observations of both movement controls after the last input.
        if self.exit_count == 0:
            return self.released is None or now - self.released >= 240
        return (self.exit_count == 1 and not self.retry_cancelled
                and now - self.exit_at >= max(550, confirmation_ms)
                and now - max(self.since, self.exit_at) >= 240)
