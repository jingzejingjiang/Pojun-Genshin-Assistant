"""Closed-loop dispatch using the real hand parser, meter, director and input gate.

Only the clock, visual readings and mouse/keyboard backend are simulated.
No saved strategy, desktop, game client or network is needed.
"""
from unittest.mock import Mock

import pytest
from PIL import Image

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater import battle_meter, strategy_reference
from pojun.games.genshin_theater.auto_battle import AutoBattle
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.combat_director import CombatDirector
from pojun.games.genshin_theater.combat_observer import CombatObserver
from pojun.games.genshin_theater.online_choice import _rotation_keys, _valid_rotation


class CombatRun:
    def __init__(self, monkeypatch, attack="普攻x1", *, left=4, window=4, finisher=1):
        self.party = dict(enumerate("甲乙丙丁", 1))
        self.finisher = finisher
        self.active = next(slot for slot in self.party if slot != finisher)
        self.now = 0
        self.left = left
        self.verified = self.foreground = self.allow_switch = True
        self.cooling = self.sidebar_only = self.manual = self.dodging = False
        self.casts = {}
        self.presses = []
        self.confirmed = []
        self.log = Mock()
        self.image = Image.new("RGB", (1280, 720))
        self.coach = CombatCoach(online_only=True)
        names = list(self.party.values())
        blocks = [[self.party[self.active], "E"]]
        blocks.extend([name, "待命"] for i, name in self.party.items()
                      if i not in (self.active, finisher))
        attacks = [attack] if isinstance(attack, str) else attack
        blocks.append([self.party[finisher], *attacks, "Q"])
        hand = _rotation_keys({"blocks": blocks, "burst_if": [0, window]}, names)
        assert _valid_rotation(names, hand)
        assert self.coach.set_online_rotation(names, hand)
        self.meter = battle_meter.BattleMeter(self.log)
        self.director = CombatDirector(self.coach, self.meter, self.log)
        self.auto = AutoBattle(self, self.coach, self.log, lambda: self.now / 1000)
        self.last_error = "前台不可用"
        monkeypatch.setattr(strategy_reference, "strategy_conditions", lambda _: {})
        monkeypatch.setattr(battle_meter, "_health", lambda frame: [])
        self.progress = Mock()
        monkeypatch.setattr(battle_meter, "_progress", self.progress)
        monkeypatch.setattr(CombatObserver, "observe", lambda *_: dict(
            e_cd=(self.active, "E") in self.casts,
            q_cd=self.cooling or (self.active, "Q") in self.casts,
            settling=False, dodging=self.dodging, hp_drop=False, stable_hp=99,
            switch_cd=False, buttons_dim=False))
        # Establish clock direction before automation starts.
        for stamp in (-2000, -1000):
            self.read_meter(stamp)

    def read_meter(self, stamp):
        seconds = max(0, self.left - stamp // 1000)
        self.progress.return_value = dict(defeated=0, total=4, elapsed=seconds)
        self.meter.observe(self.image, stamp)
        self.meter._worker.join(2)
        assert not self.meter._worker.is_alive()

    # Fake foreground backend. Observe what would actually reach key-down.
    def down(self, key):
        self.presses.append((self.now, self.active, key))
        if key.isdigit():
            if self.allow_switch:
                self.active = int(key)
        elif key in ("E", "Q"):
            self.casts[self.active, key] = self.now

    def manual_action(self):
        return "SHIFT" if self.manual else ""

    def ready(self):
        return self.foreground

    def release_all(self):
        pass

    def frame(self):
        if self.now % 1000 == 0:
            self.read_meter(self.now)
        snapshot = HudSnapshot("test", "combat", active_slot=self.active,
                               skill_ready=(self.active, "E") not in self.casts,
                               burst_ready=(not self.sidebar_only
                                            and (self.active, "Q") not in self.casts),
                               burst_ready_slots=(self.finisher,), extra={})
        cue = self.director.step(self.image, snapshot, self.party, self.now,
                                 self.verified and self.meter.active(self.now),
                                 self.auto, {}, None, "")
        if cue.get("confirmed"):
            self.confirmed.append(cue["confirmed"])
        self.auto.tick(toggle=self.now == 0)
        self.now += 50

    def until(self, deadline):
        while self.now < deadline:
            self.frame()

    def keys(self, key):
        return [(ms, slot) for ms, slot, pressed in self.presses if pressed == key]


@pytest.mark.parametrize("slot", [1, 3, 4])
def test_eligible_finisher_reaches_backend_once_and_needs_cooldown_evidence(monkeypatch, slot):
    run = CombatRun(monkeypatch, finisher=slot)
    run.until(1800)
    assert len(run.keys("Q")) == 1, run.presses
    when, actor = run.keys("Q")[0]
    assert actor == slot and run.keys("LMB")[0][0] < when
    assert [c["slot"] for c in run.confirmed if c["action"] == "Q"] == [slot]


@pytest.mark.parametrize("attack", ["普攻x10", "普攻@6"])
def test_stage_countdown_opens_mid_chain_and_dispatches_before_zero(monkeypatch, attack):
    run = CombatRun(monkeypatch, attack, left=2, window=1)
    while run.now < 2000 and not run.keys("Q"):
        run.frame()
    assert run.keys("LMB") and run.keys("LMB")[0][0] < 1000, run.presses
    assert len(run.keys("Q")) == 1, run.presses
    when, slot = run.keys("Q")[0]
    assert 1000 <= when < 2000 and slot == run.finisher
    assert not run.auto.repeat
    assert not any(c["action"] == "Q" for c in run.confirmed)
    # A fresh cycle may attack after confirmation. It may not race the old
    # mouse-repeat timer against the just-issued burst.
    run.frame()
    assert not any(c["action"] == "Q" for c in run.confirmed)
    assert all(ms < when for ms, _ in run.keys("LMB"))
    run.until(2000)
    assert [c["action"] for c in run.confirmed].count("Q") == 1


def test_finisher_preserves_an_explicit_minimum_attack_duration(monkeypatch):
    run = CombatRun(monkeypatch, "普攻@1.5~5", left=4, window=3)
    run.until(3000)
    start = run.keys("LMB")[0][0]
    assert len(run.keys("Q")) == 1, run.presses
    assert run.keys("Q")[0][0] >= start + 1500


def test_taps_cannot_bypass_the_next_attack_segments_minimum(monkeypatch):
    run = CombatRun(monkeypatch, ("普攻x2", "普攻@1.5~5"), left=4, window=4)
    run.until(3800)
    # The first two clicks are separate steps. The minimum clock starts on
    # the first click of the timed segment, not on the first tap in the chain.
    clicks = run.keys("LMB")
    assert len(run.keys("Q")) == 1, run.presses
    burst = run.keys("Q")[0][0]
    before = [ms for ms, _ in clicks if ms < burst]
    assert len(before) >= 3 and burst - before[2] >= 1500, run.presses


@pytest.mark.parametrize("guard", ["cooling", "sidebar_only", "manual", "dodging",
                                   "unverified", "unfocused", "disabled"])
def test_urgent_window_never_leaks_past_input_guards(monkeypatch, guard):
    run = CombatRun(monkeypatch)
    while run.now < 1500 and not run.keys("LMB"):
        run.frame()
    assert run.keys("LMB"), run.presses
    if guard == "disabled":
        run.auto.tick(toggle=True)
    elif guard == "unverified":
        run.verified = False
    elif guard == "unfocused":
        run.foreground = False
    else:
        setattr(run, guard, True)
    run.until(1800)
    assert not run.keys("Q"), run.presses


def test_failed_switch_must_not_burst_on_previous_slot(monkeypatch):
    run = CombatRun(monkeypatch)
    run.allow_switch = False
    run.until(2000)
    assert run.keys(str(run.finisher))
    assert not run.keys("LMB") and not run.keys("Q")


@pytest.mark.parametrize("guard", ["cooling", "sidebar_only"])
def test_confirm_readiness_while_counted_tail_is_still_running(monkeypatch, guard):
    run = CombatRun(monkeypatch, "普攻x8", left=2, window=2)
    setattr(run, guard, True)
    run.until(1250)
    assert run.keys("LMB") and not run.keys("Q")
    setattr(run, guard, False)
    run.until(2000)
    assert len(run.keys("Q")) == 1, run.presses
    assert run.keys("Q")[0][0] >= 1250


def test_pending_q_loses_eligibility_if_actor_leaves(monkeypatch):
    run = CombatRun(monkeypatch)
    while run.now < 1500 and not run.keys("LMB"):
        run.frame()
    assert run.keys("LMB")
    run.frame()  # Still in the mouse hold. An offer has not become a key press.
    run.active = next(slot for slot in run.party if slot != run.finisher)
    run.allow_switch = False
    run.until(1800)
    assert not run.keys("Q")


def test_returning_from_a_standby_slot_requires_a_new_tap(monkeypatch):
    run = CombatRun(monkeypatch, "普攻x8", left=3, window=2)
    run.until(800)
    assert run.keys("LMB") and not run.keys("Q")
    standby = next(i for i in run.party if i != run.finisher and (i, "E") not in run.casts)
    run.active = standby
    run.manual_action = lambda: str(run.active)
    run.until(1300)
    run.active = run.finisher
    returned = run.now
    run.until(1450)
    run.manual_action = lambda: ""
    run.until(2950)
    assert len(run.keys("Q")) == 1, run.presses
    burst, slot = run.keys("Q")[0]
    assert slot == run.finisher
    assert any(returned <= ms < burst and actor == slot
               for ms, actor in run.keys("LMB")), run.presses


def test_urgent_condition_never_shortens_a_charged_attack(monkeypatch):
    run = CombatRun(monkeypatch, "重击@1.5", left=4, window=3)
    run.until(3000)
    start, actor = run.keys("LMB")[0]
    assert len(run.keys("Q")) == 1, run.presses
    end, target = run.keys("Q")[0]
    assert actor == target == run.finisher and end - start >= 1500


def test_manual_dodge_yields_then_resumes_a_still_valid_window(monkeypatch):
    run = CombatRun(monkeypatch)
    while run.now < 1500 and not run.keys("LMB"):
        run.frame()
    assert run.keys("LMB")
    run.manual = True
    run.until(1300)
    assert not run.keys("Q")
    run.manual = False
    run.until(2400)
    assert len(run.keys("Q")) == 1, run.presses


def test_manual_return_cannot_reuse_previous_visit_for_finisher(monkeypatch):
    run = CombatRun(monkeypatch,"普攻x10",left=5,window=4)
    run.until(800)
    assert run.keys("LMB")
    run.manual = True
    run.active = 3
    run.until(1300)
    run.active = run.finisher
    run.manual = False
    run.until(3200)
    assert run.keys("Q"), run.presses
    assert any(1300 <= t < run.keys("Q")[0][0] for t,_ in run.keys("LMB")), run.presses


@pytest.mark.parametrize("left,window", [(0, 5), (22, 3)])
def test_zero_or_outside_window_keeps_q(monkeypatch, left, window):
    run = CombatRun(monkeypatch, left=left, window=window)
    run.until(1800)
    assert run.keys("LMB") and not run.keys("Q")
