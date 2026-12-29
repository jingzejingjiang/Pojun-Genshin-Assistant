"""Closed-loop controls use a fake clock and a backend with no OS input."""
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from pojun.games.genshin_theater.auto_battle import AutoBattle


@pytest.fixture
def run():
    r = SimpleNamespace(time=100., active=1, party=dict(enumerate("甲乙丙丁",1)),
                        backend=Mock(last_error="权限不足"), coach=Mock())
    r.backend.ready.return_value = True
    r.auto = AutoBattle(r.backend, r.coach, Mock(), lambda:r.time)
    def frame(action="E", target=1, span=0, verified=True, running=None):
        cue = dict(slot=target,action=action,duration=span,cycle=1,step=1) if action else None
        r.auto.frame(r.party, r.active, cue, r.time*1000, verified, running)
    r.frame = frame
    return r


def test_unarmed_and_unconfirmed(run):
    a = run.auto
    a.tick(True)
    assert not a.enabled
    assert a.requested
    a.tick(True)
    assert not a.requested
    run.frame()
    run.time += .11
    run.frame()
    run.backend.down.assert_not_called()
    run.backend.ready.return_value = False
    a.tick(True)
    assert not a.enabled and "权限不足" in a.status


@pytest.mark.parametrize("gap", [.622, 1.314, 5.0])
def test_latched_after_stall_until_second_f8(run, gap):
    a = run.auto
    run.frame()
    a.tick(True)
    run.frame()
    run.time += .1
    run.frame()
    assert a.hold == "E"
    run.time += gap
    a.tick()
    assert a.requested and not a.enabled and not a.hold
    run.frame(verified=False)
    a.tick()
    assert not a.enabled
    run.frame()
    a.tick()
    assert a.enabled
    a.lost()
    a.tick(cancel=True)
    a.tick(visible=False)
    assert a.requested and not a.enabled
    run.frame()
    a.tick()
    assert a.enabled
    a.tick(visible=False)
    a.tick(True)
    assert not a.requested
    for _ in range(5):
        run.time += .1
        run.frame()
        a.tick()
    assert not a.enabled
    run.backend.down.assert_called_once_with("E")


@pytest.mark.parametrize("action,key,slot,span", [
    ("切人","3",3,0),("E","E",1,0),("Q","Q",1,0),("普攻","LMB",1,1.8),
    ("重击","LMB",1,1.2),("长按E","E",1,.7)])
def test_arm_confirm_cancel(run,action,key,slot,span):
    run.frame()
    run.auto.tick(True)
    run.frame(action,slot,span)
    run.time += .10
    run.frame(action,slot,span)
    run.backend.down.assert_called_once_with(key)
    run.coach.acknowledge_action.assert_called_once_with(slot, action, run.time*1000)
    run.auto.tick(cancel=True)
    assert not run.auto.enabled and not run.auto.hold
    run.backend.release_all.assert_called_once()


def test_repeat_and_loss(run):
    run.frame()
    run.auto.tick(True)
    run.frame("普攻",1,1)
    run.time += .10
    run.frame("普攻",1,1)
    for _ in range(3):
        run.time += .2
        run.frame(None,running=dict(slot=1,action="普攻"))
        run.auto.tick()
    assert run.backend.down.call_count == 4
    run.auto.lost()
    run.auto.tick()
    assert not run.auto.enabled and not run.auto.hold
    assert run.backend.down.call_count == 4


def test_fresh_meter_dropout_suspends_exact_normal_attack_and_resumes(run):
    from pojun.core.plugin import HudSnapshot
    from pojun.games.genshin_theater.combat_coach import CombatCoach
    run.auto.coach = coach = CombatCoach(online_only=True)
    coach.set_online_rotation(list("甲乙丙丁"), ["甲 普攻@1.8", "乙 E"])
    hud = HudSnapshot("test", "combat", active_slot=1)

    def observe(dt, valid=True):
        run.time += dt
        now = run.time * 1000
        cue = coach.update(hud, run.party, now)
        run.auto.frame(run.party, 1, cue["automation"], now, valid, cue["in_progress"])
        run.auto.tick()
        return cue

    observe(0)
    run.auto.tick(True)
    observe(.10)
    observe(.10)
    run.backend.down.assert_called_once_with("LMB")
    remaining = observe(.23, False)["in_progress"]["remaining"]
    for _ in range(5):
        assert observe(.11, False)["in_progress"]["remaining"] == remaining
        assert run.auto.suspended and not run.auto.hold
    assert observe(.11)["in_progress"]["remaining"] == remaining
    run.backend.down.assert_called_once_with("LMB")
    observe(.12)
    assert run.backend.down.call_count == 2
    assert not run.auto.suspended and run.auto.repeat
    observe(.15)
    run.auto.tick(True)
    report = [c.kwargs for c in run.auto.diag.emit.call_args_list if c.args[0] == "auto_attack_segment"]
    assert len(report) == 1 and report[0]["presses"] == 2 and report[0]["held_ms"] > 0


@pytest.mark.parametrize("case", ["slot", "team", "step", "stale", "cycle"])
def test_meter_recovery_never_follows_a_different_or_stale_attack(run, case):
    run.frame()
    run.auto.tick(True)
    run.frame("普攻", span=2)
    run.time += .1
    run.frame("普攻", span=2)
    running = dict(slot=1, action="普攻", step=1, cycle=1, remaining=1.5)
    if case == "team":
        run.party[3] = "戊"
    elif case == "slot":
        run.active = 2
    elif case in ("step", "cycle"):
        running[case] = 2
    now = run.time * 1000 - (330 if case == "stale" else 0)
    run.auto.frame(run.party, run.active, None, now, False, running)
    assert not run.auto.enabled and not run.auto.repeat and not run.auto.hold
    run.backend.down.assert_called_once_with("LMB")


def test_normal_attack_does_not_adopt_a_manual_start(run):
    run.frame()
    run.auto.tick(True)
    run.frame("普攻", span=2)
    run.time += .1
    run.frame(None, running=dict(slot=1, action="普攻", step=1, cycle=1, remaining=1.9))
    run.auto.tick()
    run.backend.down.assert_not_called()


def test_final_seconds_extend_same_auto_attack_without_second_dispatch(run):
    run.frame()
    run.auto.tick(True)
    run.frame("普攻", span=.3)
    run.time += .1
    run.frame("普攻", span=.3)
    run.time += .21
    run.frame(None, running=dict(slot=1, action="普攻", step=1, cycle=1, remaining=.09))
    run.auto.tick()
    run.time += .21
    run.frame(None, running=dict(slot=1, action="普攻", step=1, cycle=1, remaining=.85))
    run.auto.tick()
    assert run.backend.down.call_count == 3
    run.coach.acknowledge_action.assert_called_once()
    run.time += .20
    run.frame("切人", target=2)
    run.auto.tick()
    assert run.backend.down.call_count == 3 and not run.auto.repeat


def test_manual_q_reports_a_single_edge_while_held(run):
    run.frame()
    run.auto.tick(True)
    run.backend.manual_action.return_value = "Q"
    for _ in range(4):
        run.frame("切人", target=2)
        run.auto.tick()
        run.time += .09
    run.coach.note_manual_burst.assert_called_once_with(100000)
    run.backend.down.assert_not_called()


def test_normal_attack_yields_to_manual_mouse_until_release_and_guard(run):
    run.frame()
    run.auto.tick(True)
    run.frame("普攻", span=2)
    run.time += .1
    run.frame("普攻", span=2)
    running = dict(slot=1, action="普攻", step=1, cycle=1, remaining=1.5)
    run.backend.manual_action.return_value = "LMB"
    run.time += .12
    run.auto.tick()
    assert not run.auto.repeat and not run.auto.hold
    run.backend.manual_action.return_value = ""
    run.time += .2
    run.frame(None, running=running)
    run.auto.tick()
    run.backend.down.assert_called_once_with("LMB")
    run.time += .18
    run.frame(None, running=running)
    run.auto.tick()
    assert run.backend.down.call_count == 2
    run.time += .20
    run.frame(None, running=dict(running, cycle=2))
    run.auto.tick()
    assert not run.auto.repeat and run.backend.down.call_count == 2


def test_hold_starts_at_actual_backend_press_not_capture_timestamp(run):
    run.frame()
    run.auto.tick(True)
    run.frame("重击", span=.5)
    run.time += .12
    def slow_press(key):
        run.time += .1
    run.backend.down.side_effect = slow_press
    run.frame("重击", span=.5)
    run.coach.acknowledge_action.assert_called_once_with(1, "重击", run.time*1000)
    assert run.auto.until == pytest.approx(run.time + .5)


def test_charge_receipt_measures_actual_hold_and_does_not_repeat(run):
    run.frame()
    run.auto.tick(True)
    run.frame("重击", span=.5)
    run.time += .1
    run.frame("重击", span=.5)
    started = run.time * 1000
    for _ in range(5):
        run.time += .11
        run.frame(None, running=dict(slot=1, action="重击", step=1, cycle=1, remaining=.4))
        run.auto.tick()
    run.backend.down.assert_called_once_with("LMB")
    run.coach.charge_released.assert_called_once_with(started, pytest.approx(550))
    report = [c.kwargs for c in run.auto.diag.emit.call_args_list if c.args[0] == "auto_attack_segment"]
    assert report[0]["presses"] == 1 and report[0]["held_ms"] == 550


def test_combat_ack_rejection_releases_and_stops_repeats(run):
    run.frame()
    run.auto.tick(True)
    run.coach.acknowledge_action.return_value = False
    run.frame("普攻", span=1.)
    run.time += .1
    run.frame("普攻", span=1.)
    assert not run.auto.enabled and not run.auto.repeat and not run.auto.hold
    run.backend.release_all.assert_called_once()


def test_gap_replays_only_remaining_normal_attack(run):
    run.frame()
    run.auto.tick(True)
    run.frame("普攻",1,2)
    run.time += .1
    run.frame("普攻",1,2)
    assert "甲 · 已按普攻" in run.auto.gap_summary(run.time*1000)
    run.auto.lost(animation=True)
    running = dict(slot=1,action="普攻",cycle=1,step=1,remaining=.45)
    for _ in range(3):
        run.time += .1
        run.frame(None,running=running)
        run.auto.tick()
    assert run.backend.down.call_count==2
    run.auto.stop()
    assert not run.auto.gap_summary(run.time*1000)


def test_yield_to_player_then_continue(run):
    run.frame()
    run.auto.tick(True)
    run.backend.manual_action.return_value = "Q"
    run.frame()
    run.auto.tick()
    assert run.auto.enabled and "手动" in run.auto.status
    run.backend.manual_action.return_value = ""
    for i in range(5):
        run.time += .1
        run.frame()
        run.auto.tick()
    run.backend.down.assert_not_called()
    for _ in range(2):
        run.time += .1
        run.frame()
    run.backend.down.assert_called_once_with("E")


@pytest.mark.parametrize("key", ["SHIFT", "RMB"])
@pytest.mark.parametrize("action,held", [("重击", "LMB"), ("长按E", "E"), ("普攻", "LMB")])
def test_dodge_releases_owned_input_and_resumes_after_grace(run, key, action, held):
    a = run.auto
    run.frame()
    a.tick(True)
    run.frame(action, span=2)
    run.time += .1
    run.frame(action, span=2)
    assert a.hold == held and not a.override_label
    run.backend.manual_action.return_value = key
    a.tick()
    assert not a.hold and not a.repeat and a.override_label == "玩家闪避"
    run.backend.release_all.assert_called_once()
    for _ in range(6):
        run.time += .1
        run.frame("Q")
        a.tick()
    assert a.enabled and a.requested
    run.backend.manual_action.return_value = ""
    for _ in range(2):
        run.time += .1
        run.frame("Q")
        a.tick()
    run.backend.down.assert_called_once_with(held)
    for _ in range(4):
        run.time += .1
        run.frame("Q")
        a.tick()
    assert not a.override_label and a.requested and a.enabled
    assert [c.args for c in run.backend.down.call_args_list] == [(held,), ("Q",)]
    events = [c.args[0] for c in a.diag.emit.call_args_list]
    assert events.count("auto_yield") == events.count("auto_yield_end") == 1


def test_manual_labels_follow_player_and_f8_clears(run):
    run.frame()
    run.auto.tick(True)
    for key, label in [("E", "手动 E"), ("Q", "手动 Q"), ("LMB", "手动普攻"),
                       ("3", "手动切人 3"), ("RMB", "玩家闪避")]:
        run.backend.manual_action.return_value = key
        run.frame()
        assert run.auto.override_label == label and run.auto.enabled
    run.auto.tick(True)
    assert not run.auto.requested and not run.auto.override_label
    run.backend.down.assert_not_called()


def test_manual_click_allows_skill_between_taps_but_no_mouse_conflict(run):
    run.frame()
    run.auto.tick(True)
    run.backend.manual_action.return_value = "LMB"
    run.frame("E")
    run.backend.down.assert_not_called()
    run.backend.manual_action.return_value = ""
    run.time += .05
    run.frame("普攻",span=1)
    run.time += .1
    run.frame("普攻",span=1)
    run.backend.down.assert_not_called()
    run.frame("E")
    run.time += .09
    run.frame("E")
    run.backend.down.assert_called_once_with("E")


def test_switch_camera_gap_and_recovery(run):
    run.frame()
    run.auto.tick(True)
    run.frame("切人",2)
    run.time += .1
    run.frame("切人",2)
    run.time += .35
    run.auto.lost(animation=True)
    run.auto.tick()
    assert run.auto.suspended and run.auto.enabled and not run.auto.hold
    run.active = None
    run.frame(None)
    run.active = 2
    run.frame("E",2)
    run.backend.down.assert_called_once_with("2")
    for _ in range(2):
        run.time += .12
        run.frame("E",2)
    assert run.auto.enabled and not run.auto.suspended
    assert [call.args for call in run.backend.down.call_args_list] == [("2",), ("E",)]


@pytest.mark.parametrize("case", ["timeout","menu","new_team","cancel"])
def test_gap_cannot_rearm(run,case):
    run.frame()
    run.auto.tick(True)
    run.auto.lost(animation=True)
    if case == "timeout":
        for _ in range(24):
            run.time += .1
            run.auto.lost(animation=True)
            run.auto.tick()
    elif case == "menu":
        run.auto.lost()
    elif case == "cancel":
        run.auto.tick(cancel=True)
    else:
        run.party[3] = "戊"
    run.frame()
    assert not run.auto.enabled
    run.backend.down.assert_not_called()


def test_burst_animation_releases_and_rechecks_before_resuming(run):
    run.frame("Q")
    run.auto.tick(True)
    run.frame("Q")
    run.time += .11
    run.frame("Q")
    for _ in range(15):
        run.time += .10
        run.auto.lost(animation=True)
        run.auto.tick()
    assert run.auto.enabled and run.auto.suspended and not run.auto.hold
    run.frame("E",verified=False)
    run.frame("E")
    assert not run.auto.suspended
    run.backend.down.assert_called_once_with("Q")
    run.auto.lost()
    assert not run.auto.enabled


@pytest.mark.parametrize("reason", ["stale","hover","invalid","team","hidden","permission","target","backend"])
def test_interlock(run, reason):
    run.frame()
    run.auto.tick(True)
    run.frame()
    run.time += .11
    if reason == "stale":
        run.time += .5
        run.auto.tick()
    if reason == "hover":
        run.backend.ready.return_value = False
        run.auto.tick()
    if reason == "invalid":
        run.frame("其他")
    if reason == "team":
        run.party[2] = "戊"
        run.frame()
    if reason == "hidden":
        run.auto.tick(visible=False)
    if reason == "permission":
        run.backend.ready.return_value = False
        run.frame()
    if reason == "target":
        run.frame("Q",2)
    if reason == "backend":
        run.backend.down.side_effect = RuntimeError
        run.frame()
    else:
        run.backend.down.assert_not_called()
    assert not run.auto.enabled


def test_release_failure_disarms_and_never_silently_rearms(run):
    a = run.auto
    run.frame()
    a.tick(True)
    run.frame("普攻", span=2)
    run.time += .1
    run.frame("普攻", span=2)
    assert a.hold == "LMB" and a.repeat and a.requested and a.enabled
    run.backend.release_all.side_effect = [RuntimeError("stuck"), None]
    a.stop("失焦")
    assert not a.requested and not a.enabled and not a.repeat and a.hold == "LMB"
    assert a.status == "请松开按键 · 自动已停"
    stop_events = [c for c in a.diag.emit.call_args_list if c.args[0] in ("auto_stop", "auto_pause")]
    assert len(stop_events) == 1 and stop_events[0].args[0] == "auto_stop"
    assert stop_events[0].kwargs["reason"] == "按键释放失败"
    # Retry on next tick releases the key without re-arming.
    run.time += .05
    a.tick()
    assert not a.hold and not a.enabled and not a.requested
    run.frame("E")
    a.tick()
    assert not a.enabled and run.backend.down.call_count == 1


def test_bool_duration_rejected(run):
    run.frame()
    run.auto.tick(True)
    run.frame("重击", span=True)
    run.time += .1
    run.frame("重击", span=True)
    run.backend.down.assert_not_called()
    assert not run.auto.enabled and "步骤需复核" in run.auto.status


def test_manual_lmb_during_skill_hold_does_not_misreport_released(run):
    a = run.auto
    run.frame()
    a.tick(True)
    run.frame("长按E", span=.8)
    run.time += .1
    run.frame("长按E", span=.8)
    assert a.hold == "E"
    run.backend.manual_action.return_value = "LMB"
    a.tick()
    assert a.hold == "E"
    run.backend.release_all.assert_not_called()
    yield_events = [c.kwargs for c in a.diag.emit.call_args_list if c.args[0] == "auto_yield"]
    assert len(yield_events) == 1 and yield_events[0]["key"] == "LMB" and yield_events[0]["released"] == ""
