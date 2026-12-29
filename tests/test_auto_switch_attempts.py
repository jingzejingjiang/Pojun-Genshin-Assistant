"""A simulated foreground pause must not give a failed switch a new retry budget."""
from unittest.mock import Mock, call

import pytest

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.auto_battle import AutoBattle
from pojun.games.genshin_theater.combat_coach import CombatCoach


class Trial:
    def __init__(self):
        self.party = dict(enumerate("甲乙丙丁", 1))
        self.coach = CombatCoach(online_only=True)
        assert self.coach.set_online_rotation(list(self.party.values()), ["乙 E", "丁 Q"])
        self.backend = Mock(last_error="修饰键保护")
        self.backend.ready.return_value = True
        self.backend.manual_action.return_value = ""
        self.log = Mock()
        self.now = -1
        self.auto = AutoBattle(self.backend, self.coach, self.log, lambda: self.now / 1000)

    def frame(self, ms, *, protected=False, slot=1, manual=""):
        self.now = ms
        self.backend.ready.return_value = not protected
        self.backend.manual_action.return_value = manual
        checks = dict(e_cd=False, q_cd=False, hp_drop=False, buttons_dim=False,
                      switch_cd=False, settling=False)
        hud = HudSnapshot("test", "combat", active_slot=slot, skill_ready=True,
                          burst_ready=True, extra={"checks": checks})
        cue = self.coach.update(hud, self.party, ms, remaining_s=45)
        self.auto.frame(self.party, slot, cue.get("automation"), ms, True)
        self.auto.tick(toggle=ms == 0)
        return cue

    def presses(self):
        return [(entry.kwargs["slot"], entry.kwargs["attempt"])
                for entry in self.log.emit.call_args_list if entry.args[0] == "auto_action"]


@pytest.mark.parametrize("pause_at", [300, 1000])
def test_pause_after_first_or_second_press_limits_total_switch_attempts(pause_at):
    run = Trial()
    for ms in range(0, 3200, 50):
        run.frame(ms, protected=pause_at <= ms < pause_at+500)
    assert run.presses()[:2] == [(2, 1), (2, 2)]
    assert run.backend.down.call_args_list.count(call("2")) == 2
    assert any(c.args[0] == "auto_skip" and c.kwargs["slot"] == 2
               for c in run.log.emit.call_args_list)
    assert (4, 1) in run.presses()


def test_completed_switch_during_pause_does_not_replay_or_skip_the_new_skill():
    run = Trial()
    for ms in range(0, 1200, 50):
        run.frame(ms, protected=300 <= ms < 800, slot=1 if ms < 500 else 2)
    assert run.backend.down.call_args_list == [call("2"), call("E")]
    assert run.presses() == [(2, 1), (2, 1)]


def test_manual_intervention_cannot_advance_the_retry_deadline():
    run = Trial()
    for ms in range(0, 1300, 50):
        run.frame(ms, manual="SHIFT" if 400 <= ms <= 550 else "")
    run.backend.down.assert_called_once_with("2")
    for ms in range(1300, 1700, 50):
        run.frame(ms)
    assert run.presses() == [(2, 1), (2, 2)]


@pytest.mark.parametrize("unknown", [None, True, -1, "2", Mock()])
def test_unrecognized_coach_result_keeps_first_attempt(unknown):
    run = Trial()
    run.coach.switch_attempts = Mock(return_value=unknown)
    for ms in range(0, 400, 50):
        run.frame(ms)
    run.backend.down.assert_called_once_with("2")
    assert run.presses() == [(2, 1)]
