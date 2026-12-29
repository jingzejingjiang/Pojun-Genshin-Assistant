"""Exercise the disk and pause paths without a game, gateway or player files."""
import json

import pytest

from pojun.games.genshin_theater.online_choice import _rotation_keys
from pojun.games.genshin_theater.rotation_memory import RotationMemory, signature


TEAM = list("甲乙丙丁")
CTX = dict(act=2, enemies=["目标"])


def hand(team=TEAM):
    a, b, c, d = team
    return _rotation_keys(dict(
        blocks=[[a, "E", "Q"], [b, "E"], [c, "E"], [d, "普攻x2", "Q"]],
        guide=["收尾"], burst_if=[30, 5],
        q_policy={a: {"mode": "buff"}, b: {"mode": "damage", "enemy": 45}}), team)


def test_reload_restores_both_grants_and_terminal_condition_without_inserting_q(tmp_path):
    path = tmp_path/"cache.json"
    original = hand()
    RotationMemory(path, 9).remember("m", CTX, TEAM, original)
    other = RotationMemory(path, 9)
    record = dict(parent=9, team=TEAM[::-1], scope=CTX)
    restored = other.reload_candidate(record, "m")[2]
    assert restored.count("乙 Q") == 1
    assert restored == original and restored.q_policy == original.q_policy
    assert restored.burst_if == [30, 5] and restored.guide == original.guide
    # An invalid replacement must not poison the previously approved rotation.
    invalid = hand()
    invalid.q_policy["丙"] = {"mode": "damage"}
    other.remember("m", CTX, TEAM, invalid)
    assert other.lookup("m", CTX, TEAM).q_policy == original.q_policy


@pytest.mark.parametrize("damage", [
    lambda p: p.pop("q_policy"),
    lambda p: p.update(q_policy=None),
    lambda p: p.update(q_policy={}),
    lambda p: p["q_policy"].pop("乙"),
    lambda p: p["q_policy"]["乙"].pop("enemy"),
    lambda p: p["q_policy"]["乙"].update(mode="unknown"),
    lambda p: p["q_policy"]["乙"].update(enemy=True),
    lambda p: p["keys"].remove("乙 Q"),
    lambda p: p.pop("burst_if"),
    lambda p: p.update(burst_if=None),
    lambda p: p.update(burst_policy=1),
    lambda p: p.update(burst_policy=99),
    lambda p: p.pop("burst_policy"),
    lambda p: p.pop("q_scope"),
])
def test_damaged_authorization_never_becomes_unconditional(tmp_path, damage):
    cache = RotationMemory(tmp_path/"cache.json", 9)
    cache.remember("m", CTX, TEAM, hand())
    plans = cache._read()
    damage(plans[signature("m", CTX, TEAM)])
    cache._write(plans)
    assert cache.lookup("m", CTX, TEAM) is None
    assert cache.reload_candidate(dict(parent=9, team=TEAM, scope=CTX), "m") is None


@pytest.mark.parametrize("candidate", [True, False])
def test_secondary_conditions_roundtrip_and_fail_independently(tmp_path, candidate):
    cache = RotationMemory(tmp_path/"cache.json", 9)
    primary = hand()
    if candidate:
        team = list("甲乙戊丁")
        intent = dict(team=team, primary="丁")
        ctx = dict(CTX, team_plan=dict(primary="丁", candidate=intent))
        primary.candidate = dict(**intent, keys=hand(team))
    else:
        ctx = CTX
        team = list("乙甲丙丁")
        primary.alternative = hand(team)
    cache.remember("m", ctx, TEAM, primary)
    restored = cache.lookup("m", ctx, TEAM)
    comparison = restored.candidate["keys"] if candidate else restored.alternative
    assert comparison == hand(team) and comparison.q_policy == hand(team).q_policy
    assert comparison.burst_if == [30, 5]
    plans = cache._read()
    entry = plans[signature("m", ctx, TEAM)]
    secondary = entry["candidate"]["keys"] if candidate else entry["alternative"]
    secondary.pop("q_policy")
    cache._write(plans)
    restored = cache.lookup("m", ctx, TEAM)
    assert restored.q_policy == primary.q_policy
    assert not hasattr(restored, "candidate" if candidate else "alternative")
    if candidate:
        entry["candidate"]["keys"] = secondary["keys"]
    else:
        entry["alternative"] = secondary["keys"]
    cache._write(plans)
    restored = cache.lookup("m", ctx, TEAM)
    assert restored.q_policy == primary.q_policy
    assert not hasattr(restored, "candidate" if candidate else "alternative")


def test_v6_reuses_safe_plans_and_expires_unreviewed_sustained_omission(tmp_path):
    cache = RotationMemory(tmp_path/"cache.json", 9)
    team = ["恰斯卡", "阿蕾奇诺", "伊安珊", "叶洛亚"]
    ctx = dict(CTX, team_plan=dict(primary="恰斯卡"))
    keys = ["阿蕾奇诺 E", "叶洛亚 待命", "伊安珊 E", "伊安珊 Q", "恰斯卡 E", "恰斯卡 重击@7.8"]
    old = json.dumps(["team-build-v6", "m", ctx, sorted(team)], ensure_ascii=False)
    cache._write({old: dict(keys=keys, burst_policy=1)})
    assert cache.lookup("m", ctx, team) is None
    cache._write({old: dict(keys=keys, burst_policy=1, q_hold={"恰斯卡": "留给下一波"})})
    assert cache.lookup("m", ctx, team) == keys
    cache._write({old: dict(keys=keys+["恰斯卡 Q"], burst_policy=1, burst_if=[35, 7])})
    assert cache.lookup("m", ctx, team).burst_if == [35, 7]
