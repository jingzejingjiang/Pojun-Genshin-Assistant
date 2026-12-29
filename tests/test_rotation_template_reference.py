"""Read-only history hints must never bypass the live rotation cache key."""
import json

import pytest

from pojun.games.genshin_theater.online_choice import _rotation_keys
from pojun.games.genshin_theater.rotation_memory import RotationMemory, signature


TEAM = list("甲乙丙丁")
PLAN = dict(primary="丁", strategy="先增益再站场")
BASE = dict(act=3, objective="击败所有敌人：两波", enemies=["目标甲", "目标乙"],
            team_plan=PLAN, star_seconds=80, builds={"丁": {"等级": 80}})


def hand(taps=2):
    return _rotation_keys(dict(
        blocks=[["甲", "E", "Q"], ["乙", "E"], ["丙", "E"], ["丁", f"普攻x{taps}", "Q"]],
        guide=["历史提示不应回传"], burst_if=[30, 5], q_hold={"丙": "留给下一波"},
        q_policy={"甲": {"mode": "buff"}, "乙": {"mode": "damage", "enemy": 40}}), TEAM)


def test_reordered_party_history_is_small_and_does_not_become_a_live_hit(tmp_path):
    path = tmp_path/"cache.json"
    cache = RotationMemory(path, 14)
    old = hand()
    cache.remember("model", dict(BASE, combat_feedback={"text": "仅历史"}), TEAM, old)
    before = path.read_bytes()
    current = dict(BASE, builds={}, act=4, enemies=BASE["enemies"][::-1], objective="击败所有敌人:两波")
    hint = cache.template_reference(tuple(TEAM[::-1]), current, model="model")
    assert json.loads(json.dumps(hint)) == dict(
        primary="丁", actions=list(old), q_policy=old.q_policy, burst_if=[30,5], q_hold={"丙":"留给下一波"})
    assert hint == cache.template_reference(TEAM, dict(current, model="model"))
    assert cache.lookup("model", current, TEAM) is None
    assert RotationMemory(path, 15).template_reference(TEAM, current, model="model") is None
    assert before == path.read_bytes()


@pytest.mark.parametrize("change", [
    dict(team_plan={}), dict(team_plan=dict(PLAN, primary="甲")),
    dict(team_plan=dict(PLAN, strategy="换人速切")), dict(team_plan=None),
    dict(act=None), dict(mode="overworld"), dict(objective="守护镇石"), dict(objective=""),
    dict(enemies=["目标甲",""]), dict(enemies=["目标乙"]), dict(enemies=["目标甲","目标丙"]),
])
def test_no_assumed_primary_or_objective_and_no_partial_match(tmp_path, change):
    cache = RotationMemory(tmp_path/"cache.json")
    cache.remember("model", BASE, TEAM, hand())
    assert cache.template_reference(TEAM, dict(BASE, **change), model="model") is None


def test_requires_the_actual_model_approved_version_and_four_members(tmp_path):
    cache = RotationMemory(tmp_path/"cache.json")
    cache.remember("model", BASE, TEAM, hand())
    assert cache.template_reference(TEAM, BASE) is None
    assert cache.template_reference(TEAM, BASE, model="other") is None
    assert cache.template_reference(list("甲乙戊丁"), BASE, model="model") is None
    cache._write({signature("model",BASE,TEAM): dict(keys=list(hand()),burst_policy=1)})
    assert cache.template_reference(TEAM, BASE, model="model") is None


def test_prefer_close_then_newest_and_skip_corrupt_grants(tmp_path):
    cache = RotationMemory(tmp_path/"cache.json")
    same = dict(BASE, candidate_builds={"戊":{}})
    cache.remember("model", BASE, TEAM, hand(2))
    cache.remember("model", same, TEAM, hand(3))
    cache.remember("model", dict(BASE, act=5, builds={}), TEAM, hand(4))
    assert cache.template_reference(TEAM, BASE, model="model")["actions"] == hand(3)
    records = cache._read()
    records[signature("model", same, TEAM)].pop("q_policy")
    cache._write(records)
    assert cache.template_reference(TEAM, BASE, model="model")["actions"] == hand(2)


def test_historical_and_current_enemy_immunity_are_both_reviewed(tmp_path):
    cache = RotationMemory(tmp_path/"cache.json")
    team = ["阿蕾奇诺","行秋","伊安珊","叶洛亚"]
    moves = ["阿蕾奇诺 E","行秋 E","伊安珊 E","叶洛亚 E","阿蕾奇诺 重击@1.0","阿蕾奇诺 普攻x8"]
    safe = dict(BASE, team_plan=dict(primary=team[0]))
    unsafe = dict(safe, enemy_hazards={"immune":{"Pyro":["目标甲"]}})
    cache.remember("model", safe, team, moves)
    assert cache.template_reference(team, safe, model="model")["actions"] == moves
    assert not cache.template_reference(team, unsafe, model="model")
    entry = cache._read()[signature("model", safe, team)]
    cache._write({signature("model", unsafe, team): entry})
    assert not cache.template_reference(team, safe, model="model")
