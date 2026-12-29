"""Offline shield-branch round trips through the real rotation cache entry points."""
from datetime import datetime
import json
import time

import pytest

from pojun.games.genshin_theater.online_choice import _checked_template, _rotation_keys
from pojun.games.genshin_theater.rotation_memory import RotationMemory, signature


TEAM = list("甲乙丙丁")
CTX = dict(act=3, enemies=["目标"], objective="击败所有敌人", team_plan={"primary":"丁"})
BLOCK = ("乙", "下落攻击")


def hand(team=TEAM, block=BLOCK):
    a, b, c, d = team
    return _rotation_keys(dict(
        blocks=[[a,"E","Q"],[b,"E"],[c,"E"],[d,"普攻x3","Q"]],
        q_policy={a:{"mode":"buff"}}, q_hold={b:"留给下一波"}, burst_if=[40,6],
        shield_block=block), team, dict(CTX, enemy_hazards={"shield":["目标"]}))


@pytest.mark.parametrize("block", [BLOCK, ["甲","普攻@1","重击@1"],
                                   ["丁","普攻@0.2","重击@1.25","普攻@10"]])
def test_shield_only_actions_survive_separate_from_main_and_q_policy(tmp_path, block):
    path = tmp_path/"cache.json"
    original = hand(block=block)
    RotationMemory(path, 8).remember("m", CTX, TEAM, original)
    store = RotationMemory(path, 8)
    restored = store.lookup("m", CTX, TEAM[::-1])
    assert restored.shield_block == tuple(block) and restored == original
    assert restored.q_policy == original.q_policy and restored.q_hold == original.q_hold
    assert restored.burst_if == [40,6]
    ref = store.template_reference(TEAM, dict(CTX, act=4), model="m")
    assert ref["actions"] == list(original) and ref["shield_block"] == list(block)
    assert "shield_block" not in _checked_template(TEAM, CTX, ref)
    live = dict(CTX, combat_feedback={"recent":{"shield_last_percent":70}})
    assert _checked_template(TEAM, live, ref)["shield_block"] == list(block)
    assert not store.lookup("m", CTX, list("甲戊丙丁"))


def test_invalid_in_memory_branch_is_not_serialized(tmp_path):
    store = RotationMemory(tmp_path/"cache.json")
    keys = hand()
    keys.shield_block = ["乙","下落攻击","Q"]
    store.remember("m", CTX, TEAM, keys)
    assert "shield_block" not in store._read()[signature("m", CTX, TEAM)]
    assert store.lookup("m", CTX, TEAM).shield_block == ()


@pytest.mark.parametrize("bad", [
    None, [], {}, "甲 下落攻击", ["戊","下落攻击"], ["甲"], ["甲","Q"], ["甲","E"],
    ["甲","普攻x3"], ["甲","切人"], ["甲","普攻@0.19"], ["甲","重击@10.01"],
    ["甲","普攻@1.234"], ["乙","普攻@1","重击@1","下落攻击","普攻@1"], ["甲",None],
])
def test_corrupt_optional_branch_cannot_enter_the_loop_or_history(tmp_path, bad):
    store = RotationMemory(tmp_path/"cache.json")
    original = hand()
    store.remember("m", CTX, TEAM, original)
    rows = store._read()
    rows[signature("m", CTX, TEAM)]["shield_block"] = bad
    store._write(rows)
    restored = store.lookup("m", CTX, TEAM)
    assert restored == original and restored.shield_block == ()
    assert restored.q_policy == original.q_policy and restored.burst_if == [40,6]
    assert "shield_block" not in store.template_reference(TEAM, CTX, model="m")


def test_v7_loop_remains_valid_without_trusting_a_backported_branch(tmp_path):
    store = RotationMemory(tmp_path/"cache.json")
    store.remember("m", CTX, TEAM, hand())
    row = store._read()[signature("m", CTX, TEAM)]
    old = json.dumps(["team-build-v7", "m", CTX, sorted(TEAM)], ensure_ascii=False)
    store._write({old: dict(row, burst_policy=2)})
    restored = store.lookup("m", CTX, TEAM)
    assert restored == hand() and restored.q_policy == hand().q_policy
    assert not restored.shield_block
    assert not store.template_reference(TEAM, CTX, model="m")
    store.remember("m", CTX, TEAM, hand(block=()))
    assert store.lookup("m", CTX, TEAM).shield_block == ()


def test_restart_and_paused_recovery_keep_the_branch_on_a_reordered_party(tmp_path):
    store = RotationMemory(tmp_path/"cache.json", 8)
    store.remember("m", CTX, TEAM, hand())
    bare = {k:v for k,v in CTX.items() if k != "team_plan"}
    stamp = int(time.time()*1000) - 50
    day = datetime.fromtimestamp(stamp/1000).date()
    record = dict(pid=7, ts_ms=stamp, event="publish", scene="等待画面", message="演出菜单", squad=TEAM[::-1])
    (tmp_path/"latest.json").write_text(json.dumps(record), encoding="utf8")
    (tmp_path/f"{day}.jsonl").write_text(json.dumps(dict(pid=7, ts_ms=stamp-10,
        event="battle_ocr", facts=bare)), encoding="utf8")
    assert store.paused_plan(tmp_path, "m")[2].shield_block == BLOCK
    reload = dict(parent=8, scope=bare, team=TEAM[::-1])
    assert store.reload_candidate(reload, "m")[2].shield_block == BLOCK


def test_independent_alternative_and_candidate_shield_actors(tmp_path):
    store = RotationMemory(tmp_path/"cache.json")
    original = hand()
    original.alternative = hand(block=("丙","重击@1"))
    store.remember("m", CTX, TEAM, original)
    result = store.lookup("m", CTX, TEAM)
    assert result.shield_block == BLOCK and result.alternative.shield_block == ("丙","重击@1")
    backup = list("甲戊丙丁")
    intent = dict(team=backup, primary="丁")
    context = dict(CTX, team_plan=dict(primary="丁", candidate=intent))
    secondary = hand(backup, ("戊","普攻@1"))
    original.candidate = dict(**intent, keys=secondary)
    store.remember("m", context, TEAM, original)
    result = store.lookup("m", context, TEAM)
    assert result.shield_block == BLOCK
    assert result.candidate["keys"].shield_block == secondary.shield_block
