"""Local request/response fixtures for support claims across the team/rotation split."""
from unittest.mock import Mock

from pojun.games.genshin_theater import online_choice as online, support_review
from pojun.games.genshin_theater.manual_guide import GuidedRotation


TEAM = ["阿蕾奇诺", "行秋", "伊安珊", "哥伦比娅"]
ENEMIES = ["浊水喷吐幻灵", "浊水粉碎幻灵"]
PLAN = dict(primary=TEAM[0], reason="火C避水免疫，行秋减伤，哥伦比娅雷水协同",
            strategy="阿蕾奇诺站场，行秋减伤，伊安珊治疗增攻")
KEYS = ["阿蕾奇诺 E", "行秋 E", "行秋 Q", "伊安珊 E", "伊安珊 Q", "哥伦比娅 待命",
        "阿蕾奇诺 重击@0.5", "阿蕾奇诺 普攻x8"]


def ask(monkeypatch, candidate=None, extras=("恰斯卡", "叶洛亚")):
    gateway = Mock(return_value=dict(PLAN, team=TEAM, candidate=candidate))
    monkeypatch.setattr(online, "_ask_json", gateway)
    facts = dict(available={n: {"vigor": 1} for n in [*TEAM, *extras]},
                 compare_teams=True, enemies=ENEMIES)
    metrics = {}
    answer = online.ask_team(None, facts, metrics)
    assert gateway.call_count == 1
    return answer, metrics, gateway.call_args.args[2]


def test_replay_immune_support_and_non_executed_role(monkeypatch):
    (team, _, _), metrics, request = ask(monkeypatch)
    assert team == TEAM and "哥伦比娅" in metrics["selection_warning"]
    assert request["support_limits"]["self_heal_only"] == ["阿蕾奇诺"]
    assert request["support_limits"]["immune_all"] == {"Hydro": ["行秋", "哥伦比娅"]}
    context = dict(enemies=ENEMIES, team_plan=PLAN)
    keys = GuidedRotation(KEYS, ["先挂标记", "回收后普攻", "视情况调整"])
    notes = online.rotation_warnings(keys, context)
    assert "哥伦比娅本轮待命" in notes[0] and "仅能自疗" in notes[-1]
    assert online._display_checked(keys, context).guide[0] == notes[0]
    assert keys == KEYS


def test_forced_team_retains_advisory_without_auto_hold(monkeypatch):
    (team, _, _), metrics, _ = ask(monkeypatch, extras=())
    assert team == TEAM and metrics["support_warnings"] and "selection_warning" not in metrics


def test_explicit_valid_online_replacement_only(monkeypatch):
    alt = dict(team=TEAM[:3] + ["叶洛亚"], primary=TEAM[0], strategy="行秋减伤，伊安珊增攻")
    assert ask(monkeypatch, alt)[0][0] == TEAM
    (team, reason, keys), metrics, _ = ask(monkeypatch, dict(alt, replace_if_conflict=True))
    assert team == alt["team"] and "在线备队" in reason and not keys
    assert metrics["replaced_warning"] and "selection_warning" not in metrics
    assert ask(monkeypatch, dict(alt, primary="行秋", replace_if_conflict=True))[0][0] == TEAM
    assert ask(monkeypatch, dict(PLAN, team=TEAM[:3]+["希格雯"], replace_if_conflict=True),
               extras=("希格雯", "叶洛亚"))[0][0] == TEAM


def test_only_verified_permanent_attachment_and_unmixed_targets_count():
    assert support_review.permanent_aura({"immune":["Hydro"], "element_type":"水"}) is None
    assert support_review.permanent_aura({"element_aura":"水"}) == "Hydro"
    assert support_review.permanent_aura({"fact":"常驻火元素附着"}) == "Pyro"
    keys = ["甲 E","行秋 Q","乙 待命","丙 E"]
    plan = dict(strategy="行秋挂水，乙待命")
    notes = online.rotation_warnings(keys, dict(enemies=["水史莱姆"], team_plan=plan))
    assert len(notes) == 1 and "重复附着" in notes[0]
    for other in ("火史莱姆", "", None):
        assert not online.rotation_warnings(keys, dict(enemies=["水史莱姆", other], team_plan=plan))


def test_distinct_support_roles_and_optional_reserve():
    limits = dict(immune_all={"Hydro":["甲","乙"]})
    plan = dict(strategy="甲减伤乙治疗，丙待命，丁输出")
    assert not tuple(support_review.warnings(list("甲乙丙丁"), plan, limits, ["丙"]))


def test_future_shields_do_not_justify_current_role():
    team = ["阿蕾奇诺", "伊安珊", "叶洛亚", "希格雯"]
    context = dict(enemies=ENEMIES, team_plan=dict(primary=team[0], reason="伊安珊增攻，叶洛亚破盾，希格雯治疗留后续"))
    keys = [n+" E" for n in team]
    assert "本幕未确认护盾" in online.rotation_warnings(keys, context)[0]
    bounds = {"shield_unconfirmed": True}
    assert support_review.review_team(team, context["team_plan"], team + ["备用"], bounds)[1]
    assert not support_review.review_team(team, context["team_plan"], team, bounds)[1]
    context["team_plan"]["reason"] = "叶洛亚留给后续破盾"
    assert not online.rotation_warnings(keys, context)
    assert not support_review.limits(dict(enemies=["例"], enemy_hazards=dict(shield={"Geo":["例"]})), {}, {})


def test_streaming_keeps_team_strategy_and_resource_constraints(monkeypatch):
    gateway = Mock()
    monkeypatch.setattr(online, "compact_request", gateway)
    online._stream_rotation(None, dict(team=TEAM, context=dict(team_plan=PLAN,
                            support_limits=dict(self_heal_only=[TEAM[0]]))), 8)
    prompt = gateway.call_args.args[1]
    assert PLAN["strategy"] in prompt and "不能依赖队友治疗" in prompt and "强制前置条件" in prompt
