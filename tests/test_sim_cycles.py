"""Two-cycle execution and readiness checks on the real pinned simulator, no game."""
from __future__ import annotations

import time

import pytest

from pojun.games.genshin_theater import rotation_sim as sim, sim_cycles as cyc
from pojun.games.genshin_theater.sim_target import resolve_target

TEAM = ["行秋", "班尼特", "香菱", "雷电将军"]


@pytest.fixture
def local(tmp_path, monkeypatch):
    cfg = sim.policy()
    if not cfg:
        pytest.skip("local gcsim v2.52.1 required")
    monkeypatch.setattr(sim, "_RUNS", tmp_path)
    return dict(cfg, cycle_iterations=4, cycle_window_s=60)


def _run(cfg, moves, star=None, team=TEAM, enemy="实验性场力发生装置"):
    context = dict(star_seconds=star, enemies=[enemy])
    target = resolve_target(context, cfg)
    names, _, setup = sim._setup(team, {}, cfg, target)
    compiled = sim._compile(team, moves, names, setup)
    return cyc.run_cycles(cfg, compiled, time.monotonic() + 4, context, target)


def test_repeated_skills_retain_cooldowns_and_act_limit(local):
    result = _run(local, [n + " E" for n in TEAM], 85)
    assert result["status"] == "ok", result
    assert result["window_s"] == 85 and result["iterations"] == 4
    assert result["window_source"] == "star_seconds"
    assert result["second_cycle"] and result["min_cast_cycles"] >= 2
    assert 0 < result["sample_first_end_s"] < result["sample_second_end_s"] < 85
    assert result["sample_second_stalls_s"]["xingqiu.skill"] > 0
    assert result["waits"]["xingqiu"]["skill_cd"] > 0
    assert "insufficient_energy" not in result["waits"]["xingqiu"]
    assert result["dps"] > 0 and result["rankable"]


def test_initial_full_energy_cannot_fake_second_burst(local):
    result = _run(local, [n + " Q" for n in TEAM])
    assert result["status"] == "ok", result
    assert result["window_s"] == 60 and result["window_source"] == "reference"
    assert result["dps"] > 0 and result["min_cast_cycles"] == 1
    assert not result["rankable"] and not result["second_cycle"]
    assert result["sample_cycles"] == 1 and result["sample_second_end_s"] is None
    assert result["waits"]["xingqiu"]["insufficient_energy"] > 0
    assert result["sample_second_stalls_s"]["xingqiu.burst"] > 0


def test_partial_first_rotation_never_receives_a_score(local):
    moves = [n + " EQ" for n in TEAM] + ["雷电将军 普攻@10"]
    result = _run(local, moves, 10)
    assert result == {"status": "unavailable", "reason": "限时内首轮未打完"}


def test_immune_damage_is_removed_in_followup_cycles(local):
    team = ["班尼特", "香菱", "迪卢克", "烟绯"]
    moves = [n + " E" for n in team]
    result = _run(local, moves, 60, team, "火史莱姆")
    assert result["status"] == "ok" and result["second_cycle"], result
    assert result["dps"] == 0 and not result["rankable"]
    assert "sd" not in result and result["approximate"]
    shield = _run(local, moves, 60, team, "火深渊法师")
    assert shield["status"] == "ok" and "dps" not in shield and not shield["rankable"]


def test_script_preserves_resistance_line_and_timing_without_idle_tail():
    source = ("options iteration=64 duration=24 swap_delay=12 workers=1;\n"
              "target lvl=95 pyro=0.45 resist=0.1;\nactive xingqiu;\n"
              "xingqiu skill;\nlet t1 = f();\nwhile f() < t1 + 90 { xingqiu attack; }\nwait(6000);\n")
    script = cyc._script(source, 85, 8)
    assert script.startswith("options iteration=8 duration=85 swap_delay=12 workers=1;\n"
                             "target lvl=95 pyro=0.45 resist=0.1;\nactive xingqiu;\nwhile 1 {")
    assert "while f() < t1 + 90" in script and "wait(" not in script
    with pytest.raises(sim.Unavailable):
        cyc._script(source.replace("wait(6000);", "wait(1);"), 85, 8)


def test_timing_limits_reject_bad_input_before_launch(local, monkeypatch):
    monkeypatch.setattr(cyc.subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
    moves = [n + " E" for n in TEAM]
    for invalid in (9, 181, True, 85.5, "85;"):
        assert _run(local, moves, invalid)["status"] == "unavailable"
    assert _run(dict(local, cycle_iterations=10000), moves)["status"] == "unavailable"
    names, _, setup = sim._setup(TEAM, {}, local)
    compiled = sim._compile(TEAM, moves, names, setup)
    assert cyc.run_cycles(local, compiled, 0, {})["reason"] == "多轮模拟超时"


def test_no_ranking_when_invulnerable_phase_not_modeled(local):
    result = _run(local, [n+" E" for n in TEAM], 85, enemy="魔偶剑鬼")
    assert result["status"]=="ok" and result["second_cycle"] and not result["rankable"]
