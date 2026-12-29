"""Observe the real coach and executor together, with a fake clock and no desktop input."""
from unittest.mock import Mock, call

import pytest

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.auto_battle import AutoBattle
from pojun.games.genshin_theater.combat_coach import CombatCoach


class SwitchTrial:
    def __init__(self):
        self.party = dict(enumerate("甲乙丙丁", 1))
        self.now = 0.
        self.coach = CombatCoach(online_only=True)
        assert self.coach.set_online_rotation(list(self.party.values()), ["乙 E", "丁 Q"])
        self.backend = Mock(last_error="失焦")
        self.backend.ready.return_value = True
        self.backend.manual_action.return_value = ""
        self.auto = AutoBattle(self.backend, self.coach, Mock(), lambda: self.now)
        self.frame(-100)
        self.auto.tick(toggle=True)
        self.frame(-50)
        self.frame(0)
        self.backend.down.assert_called_once_with("2")

    def frame(self, ms, active=1, **flags):
        self.now = 10 + ms / 1000
        checks = dict(switch_cd=False, hp_drop=False, buttons_dim=False, settling=False,
                      e_cd=False, q_cd=False) | flags
        hud = HudSnapshot("test", "combat", active_slot=active, skill_ready=True,
                          burst_ready=True, extra={"checks": checks})
        cue = self.coach.update(hud, self.party, self.now * 1000, remaining_s=45)
        self.auto.frame(self.party, active, cue.get("automation"), self.now * 1000, True)
        self.auto.tick()
        return cue


def test_unchanged_visible_source_permits_one_early_retry_then_waits_for_new_slot():
    run = SwitchTrial()
    for ms in range(50, 750, 50):
        assert not run.frame(ms)["automation"]
    run.backend.down.assert_called_once_with("2")
    run.frame(750)
    assert run.backend.down.call_args_list == [call("2")] * 2
    for ms in range(800, 1801, 50):
        run.frame(ms)
    assert run.backend.down.call_count == 2
    run.frame(1850, active=2, settling=True)
    run.frame(1950, active=2)
    run.frame(2050, active=2)
    assert run.backend.down.call_args_list == [call("2"), call("2"), call("E")]


@pytest.mark.parametrize("signal", ["switch_cd", "hp_drop", "buttons_dim", "settling",
                                    "dodging", "missing", "manual", "focus", "F8", "gap"])
def test_interrupted_observation_keeps_normal_retry_guard(signal):
    run = SwitchTrial()
    for ms in range(50, 1200, 50):
        if signal == "gap" and 300 <= ms <= 500:
            continue
        if ms == 350:
            if signal == "manual":
                run.backend.manual_action.return_value = "E"
            elif signal == "focus":
                run.backend.ready.return_value = False
            elif signal == "F8":
                run.auto.tick(toggle=True)
            elif signal == "missing":
                run.frame(ms, active=None)
                continue
            else:
                run.frame(ms, **{signal: True})
                continue
        run.frame(ms)
        run.backend.manual_action.return_value = ""
    run.backend.down.assert_called_once_with("2")


def test_successful_slow_switch_never_repeats_key():
    run = SwitchTrial()
    for ms in range(50, 700, 50):
        run.frame(ms)
    run.frame(700, active=2, settling=True)
    run.frame(800, active=2)
    run.frame(900, active=2)
    assert run.backend.down.call_args_list == [call("2"), call("E")]
