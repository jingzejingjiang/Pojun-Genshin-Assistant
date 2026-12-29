"""Replay changing hand status while the team page itself stays still."""
from types import SimpleNamespace

from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.hud_theme import build_genshin_hud_view_model
from pojun.games.genshin_theater.live_session import LiveStep
from pojun.games.genshin_theater.manual_guide import GuidedRotation, SessionGuide
from pojun.games.genshin_theater.request_time import RequestTime
from pojun.games.genshin_theater.runtime_engine import AsyncOverlayRuntime, live_step_to_overlay_state


def scene(tmp_path):
    team = tuple("甲乙丙丁")
    first, hand = RequestTime(), RequestTime()
    first.state = (83.8, None)
    hand.state = (0., 200.)
    s = SimpleNamespace(_coach=CombatCoach(online_only=True), _battle_context={},
                        _rotation_for=team, _rotation_timer=(team, hand),
                        _rotation_error="", _guide_preview=None)
    step = LiveStep(False, "planning", "四人建议", squad=list(team), stage_label="配队",
                    request_timer=first, source="在线规划")
    runtime = AsyncOverlayRuntime(session=s, grabber=None)
    runtime._publish(step)
    guide = SessionGuide(tmp_path/"absent")
    def poll():
        item = runtime.poll_step()
        state = live_step_to_overlay_state(item)
        state.manual_guide = guide.lines(item, s)
        return build_genshin_hud_view_model(state)
    return s, runtime, step, hand, poll


def test_serial_time_and_draft_update_without_new_ocr_or_cache_mutation(tmp_path, monkeypatch):
    s, runtime, step, hand, poll = scene(tmp_path)
    monkeypatch.setattr("pojun.games.genshin_theater.manual_guide.time.monotonic", lambda: 201.5)
    vm = poll()
    assert vm.status_text == "补手法中 · 共85.3秒" and vm.inferring
    assert runtime.poll_step() is None
    s._guide_preview = (s._rotation_for, ("参考思路",))
    vm = poll()
    assert "草案未校验" in vm.status_text and vm.manual_guide == ("参考思路",)
    assert not s._coach.has_rotation(step.squad)
    hand.state = (85.03, None)
    assert s._coach.set_online_rotation(step.squad, GuidedRotation(["甲 E"], ["已通过"]))
    vm = poll()
    assert vm.status_text == "手法可用 · 共168.8秒" and not vm.inferring
    assert vm.manual_guide == ("已通过",)
    assert step.request_timer.state == (83.8, None)
    assert runtime.poll_step() is None
    runtime._publish(LiveStep(False, "planning", "起手", stage_label="已选阵容",
                              source="在线规划", squad=step.squad[::-1]))
    assert poll().status_text == vm.status_text


def test_error_replaces_preview_and_old_failure_cannot_follow_new_team(tmp_path):
    s, runtime, step, hand, poll = scene(tmp_path)
    s._guide_preview = (s._rotation_for, ("先用战技",))
    assert "草案" in poll().status_text
    s._rotation_error = "在线手法超时 · F9 重试"
    hand.state = (12., None)
    vm = poll()
    assert vm.status_tone == "warn" and vm.status_text == "手法超时 · 共95.8秒"
    assert not vm.manual_guide and not vm.inferring
    s._rotation_for = tuple("甲乙丙戊")
    assert "超时" not in poll().status_text
    assert runtime.poll_step() is None


def test_selected_party_hand_timing_without_previous_team_request(tmp_path):
    s, runtime, step, hand, poll = scene(tmp_path)
    runtime._publish(LiveStep(False, "planning", "手法待返回", stage_label="已选阵容",
                              source="在线规划", squad=step.squad))
    hand.state = (12.5, None)
    s._rotation_error = "在线手法未通过校验 · F9 重试"
    vm = poll()
    assert "手法未通过校验 F9 · 共12.5秒" in vm.status_text


def test_inline_hand_spends_only_team_request_time(tmp_path):
    s, _, step, _, poll = scene(tmp_path)
    s._rotation_timer = None
    assert s._coach.set_online_rotation(step.squad, ["甲 E"])
    assert poll().status_text == "手法可用 · 共83.8秒"


def test_selected_screen_can_replace_unread_team_result(tmp_path):
    s, runtime, step, hand, poll = scene(tmp_path)
    hand.team_timer = step.request_timer
    hand.state = (85.03, None)
    assert s._coach.set_online_rotation(step.squad, ["甲 E"])
    runtime._publish(LiveStep(False, "planning", "起手", stage_label="已选阵容",
                              source="在线规划", squad=step.squad[::-1]))
    assert poll().status_text == "手法可用 · 共168.8秒"
