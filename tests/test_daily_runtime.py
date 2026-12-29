"""Daily encounter replay with mocked input and the real party/health gates."""
from types import SimpleNamespace
from unittest.mock import Mock
import time

import pytest
from PIL import Image, ImageDraw

from pojun.games.genshin_theater import live_session, online_choice
from pojun.games.genshin_theater.auto_battle import AutoBattle
from pojun.games.genshin_theater.runtime_engine import live_step_to_overlay_state

TEAM = dict(enumerate(["行秋", "班尼特", "香菱", "芙宁娜"], 1))


def frame(enemy=True, icons=True):
    image = Image.new("RGB", (2560, 1440), "#7dabbe")
    draw = ImageDraw.Draw(image)
    if icons:
        for x in (80, 2470, 2360, 2250, 2140, 2030):
            draw.rectangle((x-22, 46, x+22, 86), fill="white")
    if enemy:
        draw.polygon([(900, 366), (906, 360), (1122, 360), (1128, 366),
                      (1122, 372), (906, 372)], fill="#ff5a5a")
        draw.text((1014, 344), "Lv.85", fill="#d0d0d0", anchor="mm", font_size=27)
    return image


@pytest.fixture
def live(tmp_path):
    s = live_session.LiveTheaterSession(
        store=live_session.AccountStore(tmp_path / "db"),
        analyst=SimpleNamespace(model="test"))
    s.diagnostics.directory = tmp_path
    s.ensure_account = Mock()
    s._sample_combat = Mock()
    s.adapter.analyze_hud = Mock(return_value=SimpleNamespace(scene="combat", active_slot=1,
        skill_ready=True, burst_ready=False, burst_ready_slots=(), extra={}))
    reader = s._party_reader
    reader.submit = Mock(side_effect=lambda *args, **kwargs: reader._merge(reader._state, {}, TEAM))
    s.auto = AutoBattle(Mock(), s._coach, Mock())
    s.auto.backend.ready.return_value = True
    s.auto.backend.override_key.return_value = ""
    s._battle_context = dict(act=5, enemies=["上场敌人"], star_seconds=75)
    s._theater_until = time.monotonic()*1000 + 20000
    try:
        yield s
    finally:
        s.close_diagnostics()


def test_world_with_f8_and_two_fresh_targets_only(live, monkeypatch):
    s, team = live, list(TEAM.values())
    ask = Mock(return_value=[n+" E" for n in team])
    monkeypatch.setattr(online_choice, "ask_rotation", ask)
    # Captures must be strictly increasing, even on a coarse Windows clock.
    step_fn = s.step
    timestamps = iter(range(160, 0, -8))
    s.step = lambda im: step_fn(im, time.monotonic()*1000 - next(timestamps))
    target, road = frame(), frame(False)
    assert not live_session._world_shortcuts(frame(icons=False))
    for _ in range(4):
        step = s.step(target)
        assert not step.in_combat and not step.rotation_steps
    assert step.squad == team
    ask.assert_not_called()
    s.auto.tick(toggle=True)
    assert not s.step(road).in_combat
    assert not s.step(target).in_combat
    ask.assert_not_called()
    s.world_capture_gap(time.monotonic())
    s.step(target)
    for _ in range(60):
        if s._coach.has_rotation(team):
            break
        time.sleep(.01)
    ask.assert_called_once_with(s.analyst, team, {"mode":"overworld"})
    s.step(target)
    step = s.step(target)
    assert step.in_combat
    assert live_step_to_overlay_state(step).stage_label == "日常战斗"
    assert not s._in_active_combat_act and not s._combat_frames_streak
    assert s.auto.party
    s.auto.tick()
    assert s.auto.enabled
    s.auto.hold = "E"
    lost = s.step(road)
    assert not lost.in_combat and not lost.rotation_steps and not lost.rotation_panel
    assert s.auto.requested and not s.auto.enabled and not s.auto.party
    s.auto.backend.release_all.assert_called()
    assert s.auto.hold is None
    assert not s.step(target).in_combat
    assert s.step(target).in_combat
    ask.assert_called_once()
    token = s._coach.rotation_token
    s.adapter.analyze_hud.return_value.scene = "unknown"
    assert not s.step(road).in_combat
    assert s._world_active and not s.auto.party
    assert s._coach.rotation_token is token
    s.adapter.analyze_hud.return_value.scene = "combat"
    assert not s.step(target).in_combat
    assert s.step(target).in_combat
    ask.assert_called_once()
    s.world_capture_gap(time.monotonic()+1)
    assert not s.auto.party
    assert not s.step(target).in_combat
    s.auto.tick(toggle=True)
    assert not s.step(target).in_combat
    assert not s._world_engaged


def test_theater_uses_meter_unmodified_and_never_reuses_world_plan(live):
    s = live
    s._ensure_rotation = Mock()
    s.meter.observe = Mock(return_value="挑战剩 60秒")
    s.meter.active = Mock(return_value=True)
    s.step(frame(False))
    s._coach.set_online_rotation(list(TEAM.values()), [n+" E" for n in TEAM.values()])
    s._world_last_seen = -1e9
    s.step(frame(icons=False))
    s.step(frame(icons=False))
    assert not s._world_active
    assert not s._coach.has_rotation(list(TEAM.values()))
    assert s.meter.active.called
    assert s._ensure_rotation.called


def test_hidden_party_member_not_allowed(live):
    r = live._party_reader
    r.remember(list(TEAM.values()))
    for _ in range(2):
        r._merge(r._state, {}, {i:n for i,n in TEAM.items() if i != 4})
    assert r.confirmed == TEAM
    assert not r.visible_party


def test_daily_fast_prompt_is_not_a_theater_plan(monkeypatch):
    request = Mock()
    monkeypatch.setattr(online_choice, "compact_request", request)
    online_choice._stream_rotation(None, dict(team=list(TEAM.values()), context={"mode":"overworld"}), 12)
    text = request.call_args.args[1]
    assert "日常遇敌" in text and "剧诗" not in text and "镇石" not in text
