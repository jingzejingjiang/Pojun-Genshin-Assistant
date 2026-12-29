"""Real cache round trips and deterministic delayed responses. No game or network."""
from types import SimpleNamespace
from threading import Event
from unittest.mock import Mock

import pytest

from scripts.replay_combat_dispatch import compare, evidence
from pojun.games.genshin_theater import online_choice
from pojun.games.genshin_theater.account_store import AccountStore
from pojun.games.genshin_theater.live_session import LiveSessionConfig, LiveTheaterSession
from pojun.games.genshin_theater.manual_guide import GuidedRotation
from pojun.games.genshin_theater.rotation_memory import RotationMemory, signature


TEAM = list("甲乙丙丁")
OTHER = list("甲乙丙戊")
BATTLE = dict(act=2, enemies=["目标"], star_seconds=85)
INTENT = dict(primary="甲", candidate=dict(team=OTHER, primary="戊"))


def moves(team):
    return GuidedRotation([n+" E" for n in team], ["起手提示"])


def test_restart_keeps_candidate_without_replacing_main(tmp_path):
    path = tmp_path / "cache.json"
    mem = RotationMemory(path, parent=1)
    ctx = dict(BATTLE, team_plan=INTENT, candidate_builds={"戊":{"等级":80}})
    keys = moves(TEAM)
    keys.candidate = dict(**INTENT["candidate"], keys=moves(OTHER))
    mem.remember("m", ctx, TEAM, keys)
    restored = RotationMemory(path, parent=1)
    scope, team, plan = restored.reload_candidate(dict(parent=1, team=TEAM[::-1], scope=BATTLE), "m")
    assert scope == ctx and team == TEAM[::-1] and plan == keys
    assert plan.guide == keys.guide and plan.candidate == keys.candidate
    assert not restored.lookup("m", dict(ctx, candidate_builds={"戊":{"等级":90}}), TEAM)
    # A damaged secondary plan must not make its way to the simulator or coach.
    for invalid in (dict(team=TEAM), dict(primary="乙"), dict(keys=list(keys)),
                    dict(keys=["甲 E","乙 E","丙 E","戊 待命"]), dict(keys=[{}])):
        damaged = dict(keys=keys, candidate={**keys.candidate, **invalid})
        restored._write({signature("m",ctx,TEAM): damaged})
        result = restored.lookup("m",ctx,TEAM)
        assert result == keys and not hasattr(result,"candidate")


def test_alternate_survives_without_guide_and_legacy_records_still_work(tmp_path):
    mem = RotationMemory(tmp_path / "cache.json", parent=1)
    keys = GuidedRotation(moves(TEAM), [])
    keys.alternative = moves(TEAM[::-1])
    mem.remember("m",BATTLE,TEAM,keys)
    loaded = mem.lookup("m",BATTLE,TEAM)
    assert loaded == keys and loaded.alternative == keys.alternative
    for entry in (list(keys),dict(keys=keys,guide=["提示"])):
        mem._write({signature("m",BATTLE,TEAM):entry})
        assert mem.lookup("m",BATTLE,TEAM) == keys


def test_corrupt_pause_context_cannot_restore_or_mask_valid_hand(tmp_path):
    mem = RotationMemory(tmp_path/"plans.json", parent=2)
    record = dict(parent=2, team=TEAM, scope=BATTLE)
    contexts = [dict(BATTLE,candidate_builds=42), dict(BATTLE,team_plan={"candidate":{}})]
    mem._write({signature("m",ctx,TEAM):moves(TEAM) for ctx in contexts})
    assert not mem.reload_candidate(record,"m")
    mem.remember("m", BATTLE, TEAM, moves(TEAM))
    assert mem.reload_candidate(record,"m")[2] == moves(TEAM)


@pytest.fixture
def session(tmp_path,monkeypatch):
    s = LiveTheaterSession(store=AccountStore(tmp_path/"accounts.db"),
                          config=LiveSessionConfig(blocking_analysis=True),
                          analyst=SimpleNamespace(model="test"))
    s._theater_until = 5000
    s._sim_config = {"cycles":True}
    s._battle_context = dict(BATTLE)
    s.diagnostics.directory = tmp_path
    monkeypatch.setattr(s, "_schedule_simulation", Mock())
    try:
        yield s
    finally:
        s.close_diagnostics()


def test_changed_candidate_gear_prevents_reusing_old_request(session,monkeypatch):
    calls, done = [], Event()
    def ask(_,team,query):
        calls.append(query)
        return moves(team)
    monkeypatch.setattr(online_choice,"ask_rotation",ask)
    session._schedule_simulation.side_effect = lambda *_: done.set()
    for level in (80,90,80):
        session._coach.set_online_rotation([],[])
        session._rotation_for = ()
        session._battle_builds = {"戊":{"等级":level}}
        session._accept_team_plan(TEAM, INTENT)
        done.clear()
        session._ensure_rotation(dict(enumerate(TEAM,1)), 1)
        assert done.wait(2)
    assert [c["candidate_builds"]["戊"]["等级"] for c in calls] == [80,90]


def test_inflight_backup_cannot_overwrite_active_team(session, monkeypatch):
    start, allow, discarded = Event(), Event(), Event()
    session._coach.set_online_rotation(TEAM, moves(TEAM))
    token = session._coach.rotation_token
    def ask(_,team,query):
        start.set()
        assert allow.wait(3)
        return moves(team)
    monkeypatch.setattr(online_choice,"ask_rotation",ask)
    monkeypatch.setattr(session.diagnostics,"emit",
                        lambda name,**_: discarded.set() if name=="rotation_discard" else None)
    try:
        session._ensure_rotation(dict(enumerate(OTHER,1)),1)
        assert start.wait(2)
        session._ensure_rotation(dict(enumerate(TEAM[::-1],1)),2)
    finally:
        allow.set()
    assert discarded.wait(2)
    assert session._coach.rotation_token is token and not session._rotation_bank
    session._schedule_simulation.assert_not_called()


def test_replay_counts_manual_separately_without_inventing_hits():
    summary = {}
    rows = [dict(event="auto_action", actor="甲", action="E", attempt=1,offer_to_down_ms=54),
            dict(event="auto_action", actor="甲", action="E", attempt=2,offer_to_down_ms=800),
            dict(event="auto_yield", reason="手动 E"),
            dict(event="skill_confirmed", actor="甲", action="E", reason="手动补按后冷却反馈"),
            dict(event="skill_confirmed", actor="乙", action="Q", reason="图标变化")]
    assert not compare(evidence(rows, summary))
    assert summary["issued"] == {"甲 E":2}
    assert summary["manual_confirmations"] == {"甲 E":1}
    assert summary["confirmations"] == {"乙 Q":1}
    assert summary["first_offer_to_down_ms"]["E"] == dict(samples=1,median=54,maximum=54)


def test_replay_separates_rebindings_in_one_process():
    summary = {}
    rows = [dict(event="combat_bind",team=TEAM,act=4),dict(event="auto_action",action="E"),
            dict(event="combat_bind",team=OTHER,act=4),dict(event="auto_yield",reason="玩家闪避")]
    assert compare(evidence(rows, summary)) == []
    first, second = summary["bindings"]
    assert first["team"] == TEAM and first["counts"] == {"auto_action":1}
    assert second["team"] == OTHER and second["counts"] == {"auto_yield":1}


@pytest.mark.parametrize("hit", [True,False])
def test_slow_disk_never_holds_capture_or_reissues_after_scope_change(session,monkeypatch,hit):
    entered, release, finished = Event(), Event(), Event()
    session.rotation_memory = Mock()
    def delayed(*args):
        entered.set()
        assert release.wait(2)
        return moves(TEAM) if hit else None
    session.rotation_memory.lookup.side_effect = delayed
    session.rotation_memory.feedback.return_value = None
    network = Mock()
    monkeypatch.setattr(online_choice,"ask_rotation",network)
    from pojun.games.genshin_theater.request_time import RequestTime
    original = RequestTime.run
    def observe(*args):
        try:
            return original(*args)
        finally:
            finished.set()
    monkeypatch.setattr(RequestTime, "run", observe)
    try:
        session._ensure_rotation(dict(enumerate(TEAM,1)),1)
        assert entered.wait(1) and not finished.is_set()
        session._ensure_rotation(dict(enumerate(TEAM[::-1],1)),2)
        session._update_encounter(dict(act=3,enemies=["新目标"]))
    finally:
        release.set()
    assert finished.wait(2)
    assert session.rotation_memory.lookup.call_count == 1
    network.assert_not_called()
    assert not session._coach.has_rotation(TEAM)


def test_broken_disk_cache_falls_back_to_single_online_request(session,monkeypatch):
    done = Event()
    session.rotation_memory = Mock()
    session.rotation_memory.lookup.side_effect = ValueError("invalid cached entry")
    session._schedule_simulation.side_effect = lambda *_: done.set()
    network = Mock(return_value=moves(TEAM))
    monkeypatch.setattr(online_choice,"ask_rotation",network)
    session._ensure_rotation(dict(enumerate(TEAM,1)),1)
    assert done.wait(2)
    network.assert_called_once()
    assert session._coach.has_rotation(TEAM)
