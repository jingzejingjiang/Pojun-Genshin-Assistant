"""Exercise the live session, including concurrency boundaries, without actual input."""
import time
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from pojun.core.resolution_adapter import ResolutionAdapter
from pojun.games.genshin_theater import battle_team, roster_scan, online_choice
from pojun.games.genshin_theater.card_ocr import LightweightCardOcr
from pojun.games.genshin_theater.live_session import AccountStore, LiveSessionConfig, LiveTheaterSession
from pojun.games.genshin_theater.request_time import active_trace
from pojun.games.genshin_theater.runtime_engine import AsyncOverlayRuntime

TEAM = list("甲乙丙丁")
BATTLE = dict(act=3, title="战斗", enemies=["目标"], star_seconds=80)
FACTS = dict(BATTLE, available={n: dict(vigor=1) for n in TEAM})


@pytest.fixture
def live(tmp_path):
    gateway = SimpleNamespace(model="test", set_transport_diagnostics=Mock())
    s = LiveTheaterSession(store=AccountStore(tmp_path/"test.db"), analyst=gateway,
                           config=LiveSessionConfig(blocking_analysis=True))
    s.diagnostics.directory = tmp_path
    s._last_screen_type = "battle_detail"
    s._battle_context = dict(BATTLE)
    s._theater_until = time.monotonic()*1000+30000
    try:
        yield s
    finally:
        s.close_diagnostics()


def test_detail_to_team_single_request_and_ui_pickup(live, monkeypatch):
    s = live
    s.analyst.set_transport_diagnostics.assert_called_once_with(s.diagnostics.emit)
    ready, saved = Event(), Event()
    s.rotation_memory = Mock()
    s.rotation_memory.remember.side_effect = lambda *_: saved.set()
    logs = []
    def record(event, **fields):
        logs.append((event, fields))
        if event in ("error", "decision"):
            ready.set()
    monkeypatch.setattr(s.diagnostics, "emit", record)
    sent = []
    def gateway(*args, **kwargs):
        sent.append(active_trace())
        return dict(team=TEAM, primary="丁", guide=["起手","持续输出","应变"],
                    blocks=[[n,"E"] for n in TEAM])
    monkeypatch.setattr(online_choice, "_ask_json", gateway)
    s._online.submit("配队", dict(FACTS, detail="演出详情"), TEAM, "", dict(battle=BATTLE))
    assert ready.wait(3) and saved.wait(2)
    step = s._pending
    assert len(sent) == 1 and sent[0] == {"trace": step.request_timer.trace}
    assert any(e == "rotation" and data["trace"] == sent[0]["trace"] for e,data in logs)
    assert s._coach.has_rotation(TEAM) and "起手" in step.detail
    assert not s._selected and not s._party_reader.confirmed
    runtime = AsyncOverlayRuntime(grabber=None, session=s)
    runtime._publish(step)
    assert runtime.poll_step() is step and runtime.poll_step() is None
    assert any(e == "ui_pickup" and data["trace"] == sent[0]["trace"] for e,data in logs)
    token = s._coach.rotation_token
    s._last_screen_type = "battle_team"
    s._online.submit("配队", FACTS, TEAM, "", dict(battle=BATTLE))
    s._online.submit("配队", dict(FACTS, flowers=99, reward=90), TEAM, "", dict(battle=BATTLE))
    assert not s._online.busy and s._online.result.squad == TEAM
    for _ in range(2):
        s._track_selected(TEAM[::-1])
        s._prefetch_selected()
    assert len(sent) == 1 and s._coach.rotation_token is token
    assert not s._party_reader.confirmed
    assert s.rotation_memory.remember.call_count == 1


def test_inline_alternative_does_not_replace_main_hand(monkeypatch):
    def gateway(*args, **kwargs):
        return dict(team=TEAM, primary="丁", blocks=[[n,"E"] for n in TEAM],
                    alternative=dict(blocks=[[n,"Q"] for n in TEAM]))
    monkeypatch.setattr(online_choice, "_ask_json", gateway)
    _,_,keys = online_choice.ask_team(None, dict(FACTS, compare_teams=True), inline=True)
    assert keys == [n+" E" for n in TEAM]
    assert keys.alternative == [n+" Q" for n in TEAM]


def test_older_hand_does_not_replace_manual_selection(live):
    live._selected = tuple("甲乙丙戊")
    assert not live._prepare_inline_rotation(TEAM, [n+" E" for n in TEAM])
    assert not live._rotation_for and not live._coach.has_rotation(TEAM)


def test_inflight_hand_cannot_bind_new_enemy_during_roster_scan(live, monkeypatch):
    entered, release = Event(), Event()
    def gateway(*_, **kwargs):
        entered.set()
        assert release.wait(3)
        return dict(team=TEAM, primary="丁", blocks=[[n,"E"] for n in TEAM])
    monkeypatch.setattr(online_choice, "_ask_json", gateway)
    live._last_screen_type = "battle_team"
    live._online.submit("配队", FACTS, TEAM, "", dict(battle=BATTLE))
    assert entered.wait(2)
    worker, = live._online.running
    try:
        live._update_encounter(dict(BATTLE, enemies=["不同目标"]))
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive()
    assert live._pending is None and not live._coach.has_rotation(TEAM)
    assert live._team_plan is None and not live._rotation_bank


@pytest.mark.parametrize("change", [dict(title="另一关"),dict(compare_teams=True),dict(simulation={"ok":1})])
def test_no_cross_encounter_preload(change):
    assert not online_choice._same_battle(dict(FACTS,detail="演出详情"), dict(FACTS, **change))


def test_ocr_startup_single_flight(monkeypatch):
    ocr = LightweightCardOcr()
    entered, release, finished = Event(), Event(), Event()
    calls = []
    def factory(**_):
        calls.append(1)
        entered.set()
        assert release.wait(3)
        return object()
    import sys
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", SimpleNamespace(RapidOCR=factory))
    a = Thread(target=ocr._ensure_rapid)
    b = Thread(target=lambda: (ocr._ensure_rapid(), finished.set()))
    a.start()
    assert entered.wait(2)
    b.start()
    try:
        assert not finished.wait(.04)
    finally:
        release.set()
        a.join(2)
        b.join(2)
    assert finished.is_set() and ocr.is_loaded() and calls == [1]


def test_roster_overlaps_text_and_unconfirmed_scan_is_not_cached(live, monkeypatch):
    started = Event()
    frame = Image.new("RGB", (960,540))
    layout = ResolutionAdapter(*frame.size)
    def read(_, ocr, *, on_panel):
        on_panel()
        assert started.wait(2)
        return None
    monkeypatch.setattr(battle_team,"read_battle_team",read)
    monkeypatch.setattr(roster_scan,"scan_battle_roster",lambda *_: (started.set(), TEAM)[1])
    assert live._read_team_page(frame, layout, False) == (None, [])
    assert not live._battle_roster_cache
