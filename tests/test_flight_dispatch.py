"""Real coach, conditions, and foreground input gate, with synthetic HUD and backend."""
from unittest.mock import Mock

import pytest

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.auto_battle import AutoBattle
from pojun.games.genshin_theater.bgi_conditions import evaluate_condition
from pojun.games.genshin_theater.combat_coach import CombatCoach


class Trial:
    def __init__(self, *, owner="恰斯卡", moves=None):
        self.party = {1: "甲", 2: "乙", 3: owner, 4: "丁"}
        self.coach = CombatCoach(True)
        assert self.coach.set_online_rotation(list(self.party.values()), moves or [
            owner+" E", owner+" 重击@1.5", "甲 Q", "乙 E", "丁 E"])
        self.now = 0
        self.down = []
        self.backend = Mock()
        self.backend.down.side_effect = lambda key: self.down.append((self.now, key))
        self.backend.ready.return_value = True
        self.backend.manual_action.return_value = ""
        self.auto = AutoBattle(self.backend, self.coach, Mock(), lambda: self.now/1000)
        self.confirmed = []

    @property
    def keys(self):
        return [key for _, key in self.down]

    def frame(self, ms, flying, *, cd=False, slot=3, **flags):
        self.now = ms
        self.auto.tick()
        checks = dict(e_cd=cd, q_cd=False, flight_controls=flying, hp_drop=False,
                      switch_cd=False, settling=False, buttons_dim=False)
        checks.update(flags)
        hud = HudSnapshot("test", "combat", active_slot=slot, skill_ready=not cd, burst_ready=True,
                          extra={"checks": checks})
        cue = self.coach.update(hud, self.party, ms, remaining_s=60)
        cmd = cue.get("automation")
        if cmd:
            assert not evaluate_condition(cmd, hud, checks)
        if cue.get("confirmed"):
            self.confirmed.append(cue["confirmed"])
        self.auto.frame(self.party, slot, cmd, ms, True, cue.get("in_progress"))
        if ms == 0:
            self.auto.tick(toggle=True)
        return cue

    def charge(self):
        for ms in range(0, 800, 50):
            self.frame(ms, ms >= 300)
        assert self.keys == ["E", "LMB"]
        assert self.confirmed[0]["reason"] == "飞行控件"
        assert not self.coach.cooldowns(self.now)


@pytest.mark.parametrize("attack", ["普攻@1", "普攻x2"])
def test_early_landing_skips_followups_that_require_flight(attack):
    run = Trial(moves=["恰斯卡 E","恰斯卡 重击@8","恰斯卡 "+attack,"甲 Q","乙 E","丁 E"])
    run.charge()
    for ms in range(800, 1500, 50):
        run.frame(ms, False, cd=True)
    assert run.keys == ["E", "LMB", "1"]


def test_post_cancel_retry_updates_recovery_for_this_actor_only():
    run = Trial()
    run.charge()
    for ms in range(800, 2400, 50):
        run.frame(ms, True)
    for ms in range(2400, 3900, 50):
        run.frame(ms, False, cd=True)
    assert run.keys == ["E", "LMB", "E", "1", "1"]
    assert set(run.coach._landing.guard) == {run.party[3]}
    assert 0 < run.coach._landing.guard[run.party[3]] <= 750


def test_only_one_retry_when_controls_stay_visible_after_cancel():
    run = Trial()
    run.charge()
    for ms in range(800, 4500, 50):
        run.frame(ms, True)
    assert run.keys == ["E", "LMB", "E", "E"]
    assert run.down[2][0] - run.down[1][0] >= 1500 + 240
    assert run.down[3][0] - run.down[2][0] >= run.coach.switch_confirm_ms
    assert len(run.confirmed) == 1
    # A lost frame and a pause cannot cause a third tap or a premature switch.
    run.frame(4500, False)
    run.coach.pause_input()
    for ms in range(4550, 5300, 50):
        run.frame(ms, True)
    assert run.keys == ["E", "LMB", "E", "E"]
    for ms in range(5300, 5900, 50):
        run.frame(ms, False, cd=True)
    assert run.keys == ["E", "LMB", "E", "E", "1"]
    assert len(run.confirmed) == 1
    assert run.coach.cooldowns(run.now)["恰斯卡"]["E"] > 0


def test_landing_before_hold_ends_releases_mouse_and_skips_exit():
    run = Trial()
    run.charge()
    for ms in range(800, 1450, 50):
        run.frame(ms, False, cd=True)
    assert run.keys == ["E", "LMB", "1"]
    assert run.auto.hold is None


def test_cd_without_flight_must_not_authorize_attack():
    run = Trial()
    for ms in range(0, 1700, 50):
        run.frame(ms, False, cd=ms>=300)
    assert run.keys == ["E", "1"]
    assert not run.confirmed


@pytest.mark.parametrize("actor", ["恰斯卡", "未登记角色"])
def test_do_not_cancel_unowned_flight_or_switch_while_airborne(actor):
    run = Trial(owner=actor, moves=["甲 Q", "乙 E"])
    for ms in range(0, 1800, 50):
        run.frame(ms, True)
    assert run.keys == []
    for ms in range(1800, 2600, 50):
        run.frame(ms, False)
    assert run.keys == ["1"]


def test_one_frame_cannot_confirm_flight_or_authorize_repeat_e():
    run = Trial()
    for ms in range(0, 1100, 50):
        run.frame(ms, ms == 300)
    assert run.keys == ["E"]
    assert not run.confirmed


@pytest.mark.parametrize("reason", ["hp_drop", "buttons_dim", "dodging", "settling"])
def test_exit_obeys_visual_guards(reason):
    run = Trial()
    run.charge()
    for ms in range(800, 3000, 50):
        run.frame(ms, True, **{reason: True})
    assert run.keys == ["E", "LMB"]


def test_exit_is_not_an_online_move():
    run = Trial()
    assert not run.coach.set_online_rotation(list(run.party.values()), ["恰斯卡 退出飞行", "甲 Q"])


@pytest.mark.parametrize("case", ["success", "manual", "flicker", "cooldown"])
def test_cancel_needs_new_positive_evidence_for_retry(case):
    run = Trial()
    run.charge()
    for ms in range(800, 3700, 50):
        age = ms - run.down[2][0] if len(run.down)>2 else 0
        run.backend.manual_action.return_value = "E" if case == "manual" and age == 100 else ""
        visible = not ((case == "success" and age >= 200) or (case == "flicker" and age % 200 == 150))
        run.frame(ms, visible, cd=age >= 200 and case in ("success", "cooldown"))
        if run.keys[-1] == "1":
            break
    assert run.keys == ["E", "LMB", "E"] + (["1"] if case == "success" else [])


@pytest.mark.parametrize("pause", [425, 491, 610])
def test_capture_timeout_only_resumes_remaining_flight_hold(pause):
    run = Trial(moves=["恰斯卡 E", "恰斯卡 重击@5.5", "甲 E"])
    run.charge()
    for ms in range(800, 1501, 50):
        run.frame(ms, True)
    end = run.down[1][0] + 5500
    for ms in range(1500+pause, end+500, 50):
        run.frame(ms, True)
    assert run.keys == ["E", "LMB", "LMB", "E"]
    assert end <= run.down[-1][0] <= end+500


def test_online_q_insert_preserves_cursor_and_cooldowns():
    run = Trial(moves=["恰斯卡 E","恰斯卡 重击@1.5","甲 E","乙 E"])
    run.charge()
    for ms in range(800, 1650, 50):
        cue = run.frame(ms, False, cd=True)
        if cue.get("automation"):
            break
    assert cue["automation"]["action"] == "切人"
    team = list(run.party.values())
    keys = ["恰斯卡 E","恰斯卡 重击@1.5","恰斯卡 Q","甲 E","乙 E"]
    before = run.coach.cooldowns(ms)
    assert before and not run.coach.apply_review_at_visit(team, keys[:-1], cue["automation"])
    assert run.coach.apply_review_at_visit(team, keys, cue["automation"])
    assert run.coach.cooldowns(ms) == before
    next_cue = run.frame(ms+50, False, cd=True)
    assert next_cue["automation"]["slot"] == 1 and next_cue["automation"]["step"] == 4
