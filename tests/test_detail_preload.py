"""Verify the detail → team handoff without contacting a model or the game."""
import time
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater import online_choice
from pojun.games.genshin_theater.live_session import AccountStore, LiveSessionConfig, LiveTheaterSession


NAMES = list("甲乙丙丁戊")


def pages():
    battle = dict(act=5, title="战斗·普通", objective="击败所有敌人", star_seconds=85,
                  star_challenge="85秒内击败所有敌人", advantage="护盾优势", reward=90, enemies=[""])
    cards = {n: dict(name=n, vigor=2, level=80) for n in NAMES}
    detail = dict(battle, detail="演出详情", available=cards, flowers=140)
    ready = dict(battle, available={n: dict(cards[n]) for n in reversed(NAMES)},
                 blessing_level=8, blessing_levels=[0, 1, 0], blessing_effect="生命值提升")
    cards[NAMES[0]].pop("level")
    return detail, ready


@pytest.mark.parametrize("phase", ["ready", "team_pending", "rotation_pending"])
def test_preload_survives_blank_icon_and_new_blessing(tmp_path, monkeypatch, phase):
    gateway = SimpleNamespace(model="test", set_transport_diagnostics=Mock())
    s = LiveTheaterSession(store=AccountStore(tmp_path/"test.db"), analyst=gateway,
                           config=LiveSessionConfig(blocking_analysis=True))
    s.diagnostics.directory = tmp_path
    s._last_screen_type = "battle_detail"
    s._theater_until = time.monotonic()*1000 + 30000
    s.rotation_memory = None
    entered, release, decided, rotated = Event(), Event(), Event(), Event()
    events = []
    def record(event, **fields):
        events.append(event)
        if event in ("decision", "error"):
            decided.set()
        if event == "rotation":
            rotated.set()
    def reply(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return dict(team=NAMES[:4], primary=NAMES[3], guide=["起手", "持续输出", "应变"],
                    blocks=[[n, "E"] for n in NAMES[:4]])
    monkeypatch.setattr(s.diagnostics, "emit", record)
    ask = Mock(side_effect=reply)
    monkeypatch.setattr(online_choice, "_ask_json", ask)
    if phase == "rotation_pending":
        def hand(*args, **kwargs):
            entered.set()
            assert release.wait(3)
            return [n + " E" for n in NAMES[:4]]
        ask = Mock(return_value=(NAMES[:4], "已配队", []))
        monkeypatch.setattr(online_choice, "ask_team", ask)
        monkeypatch.setattr(online_choice, "ask_rotation", Mock(side_effect=hand))
        monkeypatch.setattr(s, "_complete_burst_plan", Mock())
    detail, team = pages()
    try:
        s._update_encounter(detail)
        s._online.submit("配队", detail, NAMES, "", dict(battle=detail))
        assert entered.wait(3)
        if phase == "ready":
            release.set()
            assert decided.wait(3)
            assert s._coach.has_rotation(NAMES[:4])
            token = s._coach.rotation_token
        elif phase == "rotation_pending":
            assert decided.wait(3)
        s._online.leave()  # animation between menus
        s._update_encounter(team, team_roster=list(team["available"].values()))
        s._last_screen_type = "battle_team"
        s._online.submit("配队", team, NAMES, "队伍", dict(battle=team))
        release.set()
        assert decided.wait(3)
        assert "team_preload_hit" in events
        assert ("choice_join" if phase == "team_pending" else "choice_cache") in events
        assert s._online.result.squad == NAMES[:4]
        assert s._online.result.boss_counter_tip == "队伍"
        assert s._battle_context["blessing_level"] == team["blessing_level"]
        assert rotated.wait(3) and s._coach.has_rotation(NAMES[:4])
        if phase == "ready":
            assert s._coach.rotation_token is token
        if phase == "rotation_pending":
            assert online_choice.ask_rotation.call_count == 1
        assert ask.call_count == 1
    finally:
        release.set()
        s.close_diagnostics()


@pytest.mark.parametrize("changes", [
    dict(act=6), dict(title="战斗·守护桥段"), dict(objective="守护目标"), dict(star_seconds=75),
    dict(enemies=["敌人"]), dict(enemies=["", ""]), dict(advantage="火元素角色优势"),
    dict(stage_effect="敌人增益"), dict(guest_roles={"甲":"试用"}),
])
def test_conflicting_team_page_never_adopts_detail(changes):
    detail, team = pages()
    assert not online_choice._same_battle(detail, dict(team, **changes))


def test_unknown_enemy_with_sparse_or_contradictory_evidence_is_not_a_match():
    detail, team = pages()
    assert not online_choice._same_battle(dict(detail, blessing_level=6), team)
    assert not online_choice._same_battle(dict(detail, objective=""), dict(team, objective=""))
    assert not online_choice._same_battle(dict(detail, detail=""), team)
    for field, value in [("vigor", 1), ("level", 70)]:
        _, team = pages()
        team["available"][NAMES[1]][field] = value
        assert not online_choice._same_battle(detail, team)
    del team["available"][NAMES[1]]
    assert not online_choice._same_battle(detail, team)
