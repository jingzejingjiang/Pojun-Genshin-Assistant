import json

from pojun.core.plugin import HudSnapshot
from pojun.games.genshin_theater.bgi_conditions import evaluate_condition
from pojun.games.genshin_theater.strategy_reference import strategy_conditions, strategy_reference


def test_new_action_requires_only_corresponding_current_skill_and_slot():
    hud = HudSnapshot("test", "combat", 2, [3], skill_ready=True, burst_ready=False)
    assert not evaluate_condition("长按E", hud, {"q_cd": True})
    assert evaluate_condition("E", hud, {"e_cd": True})
    assert evaluate_condition("Q", hud, {})
    assert not evaluate_condition("普攻", hud, {"switch_cd": True})
    assert evaluate_condition(dict(slot=3, action="普攻"), hud, {})
    assert evaluate_condition(dict(slot=3, action="切人"), hud, {"switch_cd": True})
    assert not evaluate_condition(dict(slot=3, action="切人"), hud, {})


def test_exact_team_conditions_without_script_or_free_text(tmp_path, monkeypatch):
    team = list("甲乙丙丁")
    monkeypatch.setenv("BETTERGI_AUTOFIGHT_DIR", str(tmp_path))
    rows = [dict(index=i, character=name, action=action, condition={"expression": expr})
            for i, (name, action, expr) in enumerate([
                ("甲", "attack", "e-ready && since>12 || low-hp"),
                ("乙", "q", "onfield"), ("丙", "e", "unknown(private)"),
                ("丁", "attack", "q-ready"), ("丁", "attack", "")])]
    (tmp_path/"test.json").write_text(json.dumps({"actions": rows}), encoding="utf8")
    compiled = strategy_conditions(team)
    assert "private" not in json.dumps(compiled)
    assert "rules" not in strategy_reference(team)
    assert set(compiled["rules"]) == {"甲", "乙"}
    assert not strategy_conditions(list("甲乙丙戊"))
    hud = HudSnapshot("test", "combat", 1, skill_ready=True)
    checks = dict(party=dict(enumerate(team, 1)), bgi_conditions=compiled, low_hp=False, since=10)
    assert evaluate_condition("普攻", hud, checks)
    assert not evaluate_condition("普攻", hud, dict(checks, since=13))
    assert not evaluate_condition("普攻", hud, dict(checks, low_hp=True))
    assert not evaluate_condition("普攻", hud, dict(checks, party={1:"甲"}))


def test_multiple_candidates_have_or_semantics_and_do_not_consume_state(tmp_path, monkeypatch):
    team = list("甲乙丙丁")
    monkeypatch.setenv("BETTERGI_AUTOFIGHT_DIR", str(tmp_path))
    actions = [
        dict(index=10, character="甲", action="attack(1)", condition={"expression": "e-ready"}),
        dict(index=20, character="甲", action="attack(1)", condition={"expression": "q-ready"}),
    ]
    doc = {"actions": actions, "info": {"preActions": ["乙 q", "丙 e", "丁 attack"]}}
    (tmp_path/"priority.json").write_text(json.dumps(doc), encoding="utf8")
    checks = dict(party=dict(enumerate(team, 1)), bgi_conditions=strategy_conditions(team))
    hud = HudSnapshot("test", "combat", 1, skill_ready=False, burst_ready=False)
    assert evaluate_condition("普攻", hud, checks)
    hud.burst_ready = True
    assert not evaluate_condition("普攻", hud, checks)
    assert not evaluate_condition("普攻", hud, checks)
