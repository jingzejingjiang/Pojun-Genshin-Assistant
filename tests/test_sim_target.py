"""Enemy-specific gcsim input and damage accounting, independent of a live account."""
import hashlib
import json
import subprocess

import pytest

from pojun.games.genshin_theater import rotation_sim, sim_target as sim

CFG = dict(target_level=100, resist=.1)


def target(*names, **context):
    return sim.resolve_target(dict(enemies=list(names), **context), CFG)


def score(profile, stats):
    return sim.adjust_damage(dict(dps=100, sd=3, approximate=False, rankable=True), stats, profile)


def test_unknown_names_and_numeric_injection_do_not_enter_script():
    profile = target("unknown; attack\n", enemy_level="1; attack")
    assert profile["mode"] == "neutral" and not profile["rankable"]
    assert profile["line"] == "target lvl=100 resist=0.1 pos=0,2.4 radius=1;"
    assert "attack" not in json.dumps(profile)
    with pytest.raises(ValueError):
        sim.resolve_target({}, dict(CFG, resist="0.2; attack"))


def test_partial_res_and_unknown_slot_remain_distinct(monkeypatch):
    monkeypatch.setattr(sim, "_sources", lambda: ({"甲": {"high_res": {"Physical": 70}}}, {}))
    profile = target("甲", "", "甲", enemy_level=85)
    assert profile["mode"] == "multiple" and not profile["rankable"]
    assert profile["line"].count("target lvl=85") == 2
    assert "physical=0.7" in profile["line"] and "resist=0.1 physical=" not in profile["line"]
    assert "pos=2.1,2.4" in profile["line"] and "\n" not in profile["line"]
    assert target("甲") != target("甲", "")


def test_exact_observed_phase_uses_wiki_state_and_never_generates_text(monkeypatch):
    wiki = {"甲": dict(resistances=dict(Geo=70), res_states=[
        dict(state="护甲", resistances=dict(Geo=120, Pyro=70)),
        dict(state="破甲", resistances=dict(Geo=-60, Pyro=-60))])}
    monkeypatch.setattr(sim, "_sources", lambda: ({"甲": dict(high_res={"Geo": 70})}, wiki))
    assert "geo=0.7" in target("甲")["line"]
    assert "geo=1.2" in target("甲", enemy_state={"甲": "护甲"})["line"]
    result = target("甲", enemy_state="破甲")
    assert "geo=-0.6" in result["line"] and not result["rankable"]
    assert "geo=0.7" in target("甲", enemy_state="护甲; actor")["line"]


def test_element_immunity_corrects_mean_without_fabricating_variance(monkeypatch):
    monkeypatch.setattr(sim, "_sources", lambda: ({"甲": dict(immune=["Pyro"])}, {}))
    t = target("甲")
    stats = dict(dps=dict(mean=100), element_dps=dict(pyro=dict(mean=81), hydro=dict(mean=19)))
    r = score(t, stats)
    assert r["dps"] == 19 and "sd" not in r and r["approximate"] and not r["rankable"]
    assert "dps" not in score(t, {})
    del stats["element_dps"]["pyro"]
    assert "dps" not in score(t, stats)
    assert target("甲", "")["hide_dps"]


def test_distinct_immunities_and_shields_do_not_publish_raw_dps(monkeypatch):
    monkeypatch.setattr(sim, "_sources", lambda: (
        {"甲": dict(immune=["Pyro"]), "乙": dict(immune=["Geo"]),
         "丙": dict(shield="Cryo"), "丁": dict(tags=["shield"])}, {}))
    for profile in (target("甲", "乙"), target("丙"), target("丁")):
        result = score(profile, {})
        assert profile["hide_dps"] and not result["rankable"]
        assert result["approximate"] and "dps" not in result and "sd" not in result
    assert target("丙")["shield"] == {"Cryo": ["丙"]}


@pytest.mark.skipif(not sim._MECHANICS.exists() or not sim._WIKI.exists(), reason="local monster data")
def test_live_gallery_and_wiki_lookup():
    assert target("火史莱姆")["immune"] == {"Pyro": ["火史莱姆"]}
    assert target("火深渊法师")["shield"] == {"Pyro": ["火深渊法师"]}
    assert target("大型冰史莱姆")["hide_dps"]
    assert target("实验性场力发生装置")["resist_pct"] == {"实验性场力发生装置": {"Geo": 70}}
    assert "physical=0.7" in target("遗迹守卫")["line"]
    assert "pyro=1.2" in target("铁甲熔火帝皇", enemy_state="护甲")["line"]
    assert "pyro=0.6" in target("铁甲熔火帝皇")["line"]


@pytest.mark.skipif(not sim._BASE.exists(), reason="optional v2.52.1 target catalog")
def test_installed_profiles_include_freeze_and_never_infer_immunity(monkeypatch):
    names = json.loads(sim._BASE.read_bytes())
    assert len(names) == 351
    monkeypatch.setattr(sim, "_sources", lambda: ({}, {}))
    profile = target("实验性场力发生装置")
    assert "geo=0.7" in profile["line"] and "freeze_resist=1" in profile["line"]
    assert not target("火史莱姆")["rankable"]
    for name in names:
        profile = target(name)
        assert profile["mode"] == "single"
        assert profile["line"].count(";") == 1 and name not in profile["line"]


def test_disputed_data_unranked_and_immune_remains_separate(monkeypatch):
    monkeypatch.setattr(sim, "_sources", lambda: (
        {"甲": dict(high_res={"Anemo": 70}, immune=["Pyro"])},
        {"甲": dict(resistances={"Pyro": 10, "Anemo": 10})}))
    profile = target("甲")
    assert not profile["rankable"] and "anemo=0.7" in profile["line"]
    assert "Pyro" not in profile["resist_pct"]["甲"]
    assert profile["immune"] == {"Pyro":["甲"]}


@pytest.mark.skipif(not rotation_sim.policy() or not sim._MECHANICS.exists(), reason="local gcsim and gallery")
def test_real_cli_pure_pyro_hit_zeroed_and_multi_target_res_read_back(tmp_path):
    assert hashlib.sha256(rotation_sim._EXE.read_bytes()).hexdigest() == rotation_sim._SHA
    for i, profile in enumerate((target("火史莱姆"), target("遗迹守卫", "实验性场力发生装置"))):
        config = f"""options iteration=8 duration=10 swap_delay=12 workers=1;
{profile['line']}
bennett char lvl=80/90 cons=0 talent=6,8,8;
bennett add weapon="favoniussword" refine=1 lvl=80/90;
active bennett;
bennett skill;
wait(6000);
"""
        (tmp_path/f"input{i}.txt").write_text(config, encoding="ascii")
        subprocess.run([str(rotation_sim._EXE), "-nb", "-c", f"input{i}.txt", "-out", f"stats{i}.json"],
                       cwd=tmp_path, check=True, timeout=5, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        obj = json.loads((tmp_path/f"stats{i}.json").read_bytes())
        if i == 0:
            assert obj["statistics"]["dps"]["mean"] > 0
            assert score(profile, obj["statistics"])["dps"] == 0
        else:
            one, two = obj["target_details"]
            assert one["resist"]["physical"] == .7 and two["resist"]["geo"] == .7
