"""The F9 status must survive a cached recommendation and independent hand timer."""
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

from pojun.games.genshin_theater import manual_vision
from pojun.games.genshin_theater.combat_coach import CombatCoach
from pojun.games.genshin_theater.hud_theme import build_genshin_hud_view_model
from pojun.games.genshin_theater.live_session import LiveStep
from pojun.games.genshin_theater.request_time import RequestTime
from pojun.games.genshin_theater.runtime_engine import AsyncOverlayRuntime, live_step_to_overlay_state


@pytest.fixture
def review(monkeypatch):
    screenshot = manual_vision.ManualVision(SimpleNamespace(model="test"), Mock())
    # Keep the worker pending. No images are sent.
    monkeypatch.setattr(manual_vision, "threading", SimpleNamespace(Thread=Mock()))
    team = tuple("甲乙丙丁")
    first, hand = RequestTime(), RequestTime()
    first.state, hand.state = (52.157, None), (19.48, None)
    coach = CombatCoach(online_only=True)
    assert coach.set_online_rotation(list(team), ["甲 E"])
    session = SimpleNamespace(manual=screenshot, _coach=coach, _rotation_for=team,
                              _rotation_timer=(team, hand), _guide_preview=None, _rotation_error="")
    runtime = AsyncOverlayRuntime(session=session, grabber=None)
    cached = LiveStep(False, "planning", "推荐四人", source="在线规划", stage_label="配队",
                      request_timer=first, squad=list(team), automation_status="F7 选人 · 自动已开 · F8 关",
                      partner={"battle":{"act":5}, "roster":[{"name":n,"vigor":1} for n in team]})
    frame = Image.new("RGB", (80, 45), "white")
    assert screenshot.request() and screenshot.begin(frame, 0)
    runtime._publish(screenshot.resolve(frame, 87, cached))
    return screenshot, runtime, cached, frame


def view(runtime):
    return build_genshin_hud_view_model(live_step_to_overlay_state(runtime.poll_step()))


def test_f9_timer_survives_cached_team_and_late_timeout(review):
    screenshot, runtime, cached, frame = review
    screenshot.timer.state = (2.3, None)
    vm = view(runtime)
    assert vm.status_text.startswith("截图复核中 2.3秒") and vm.inferring
    assert "F8 关" in vm.status_text and "71.6秒" not in vm.status_text
    assert runtime.poll_step() is None
    screenshot.timer.state = (16.082, None)
    screenshot.result = {"error":"识图超时"}
    merged = screenshot.resolve(frame, 16156, None)
    assert merged.squad == cached.squad and merged.request_timer is cached.request_timer
    runtime._publish(merged)
    vm = view(runtime)
    assert vm.status_text.startswith("截图超时 16.1秒 · 沿用原推荐")
    assert vm.status_tone == "warn" and not vm.inferring and "F8 关" in vm.status_text
    assert cached.detail == "" and not hasattr(cached, "screenshot_status")
    assert screenshot.resolve(Image.new("RGB", frame.size), 16220, None) is None
    vm = view(runtime)
    assert vm.status_text.startswith("手法可用 · 共71.6秒")


@pytest.mark.parametrize("valid", [False, True])
def test_scoreboard_status_does_not_replace_or_mutate_the_selected_team(review, valid):
    screenshot, runtime, cached, frame = review
    view(runtime)
    screenshot.timer.state = (3.4, None)
    screenshot.result = {"tip":"另选四人", "team":list("丁丙乙甲" if valid else "甲乙丙戊")}
    merged = screenshot.resolve(frame, 3400, None)
    assert merged.squad == list("甲乙丙丁")
    runtime._publish(merged)
    vm = view(runtime)
    assert vm.status_text.startswith("截图参考 3.4秒" if valid else "截图未通过核对 3.4秒")
    assert "沿用原推荐" in vm.status_text
    assert (vm.status_tone == "warn") is not valid
    runtime._publish(LiveStep(True, "combat", "战斗中", stage_label="战斗中"))
    assert "截图" not in view(runtime).status_text
