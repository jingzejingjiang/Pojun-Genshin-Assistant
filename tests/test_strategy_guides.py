import json
import re
from unittest.mock import patch

import pytest

from pojun.games.genshin_theater import strategy_guides as guides


def test_sources_cover_all_catalogued_pyro_hydro_geo_units():
    catalog, roles, checks = guides._load()
    expected = {s.name for s in catalog.specs if s.element in ("Pyro", "Hydro", "Geo")}
    assert expected <= roles.keys()
    for name, entry in roles.items():
        assert re.fullmatch(r"https://keqingmains\.com/(q/[a-z-]+-quickguide|xinyan)/", entry["source"])
        assert guides._plain(name) and guides._plain(entry["role"]) and guides._plain(entry["note"])
    for rule in checks:
        assert guides._plain(rule["note"])
        assert set(rule["requires"] + rule.get("one_of", [])) <= roles.keys()


def test_pool_does_not_guess_a_party_or_expose_input():
    names = ["行秋", "班尼特", "希诺宁", "阿蕾奇诺", "娜维娅", "unknown", "https://secret", "123456789"]
    payload = guides.guide_facts(names)
    assert "checks" not in payload
    assert set(payload["roles"]) == set(names[:5])
    text = json.dumps(payload, ensure_ascii=False)
    assert not re.search(r"https?:|secret|unknown|[0-9]{5,}", text)
    assert len(text) < 160


def test_team_checks_consider_element_counts_not_identity_of_player():
    geo = guides.guide_facts(["希诺宁", "兹白", "叶洛亚", "娜维娅"])
    assert any("不足" in c for c in geo["checks"])
    assert any("无水" in c for c in geo["checks"])
    mixed = guides.guide_facts(["希诺宁", "兹白", "叶洛亚", "行秋"])
    assert not any("无水" in c for c in mixed["checks"])
    assert any("后台水" in c for c in mixed["checks"])
    party = guides.guide_facts(["希诺宁", "芙宁娜", "班尼特", "香菱"])
    assert any("满足" in c for c in party["checks"])
    assert any("锁定" in c for c in party["checks"])
    assert len(json.dumps(party, ensure_ascii=False)) < 350


@pytest.mark.parametrize("last", ["", "不存在", None, "钟离"])
def test_missing_or_duplicate_slots_do_not_trigger_team_rules(last):
    assert "checks" not in guides.guide_facts(["兹白", "莉奈娅", "钟离", last])


def test_optional_sources_and_unrecognized_names():
    assert not guides.guide_facts(["未知角色", "12345678", 1])
    with patch.object(guides, "_load", side_effect=FileNotFoundError):
        assert not guides.guide_facts(["兹白"])


@pytest.mark.parametrize("mode", ["team", "rotation", "combined"])
def test_guides_in_planning_requests_only(mode):
    from pojun.games.genshin_theater import online_choice as planner
    team = ["娜维娅", "希诺宁", "行秋", "班尼特"]
    facts = {"available": {n: {"vigor": int(n != "香菱")} for n in team + ["香菱"]}}
    reply = {"team": team, "keys": [n + " E" for n in team]}
    with (patch.object(planner, "_ask_json", return_value=reply) as request,
          patch.object(planner, "_review_rotation", return_value={}),
          patch("pojun.games.genshin_theater.strategy_reference.strategy_reference", return_value={})):
        if mode == "team":
            planner.ask_team(None, facts)
        elif mode == "rotation":
            planner.ask_rotation(None, team, {})
        else:
            planner.ask_choice(None, "配队", facts, team=True)
        request.assert_called_once()
        _, prompt, payload, *_ = request.call_args.args
        assert "协同条件" in prompt
        if mode != "team":
            assert "切换形态" in prompt and "重击" in prompt
        assert set(payload["kqm"]["roles"]) == set(team)
        assert not re.search(r"https?://|[0-9]{8,}", json.dumps(payload["kqm"], ensure_ascii=False))
        assert "香菱" not in payload.get("available", {})


def test_repair_drops_pool_notes_and_uses_real_four():
    from pojun.games.genshin_theater import online_choice as planner
    team = ["兹白", "叶洛亚", "哥伦比娅", "钟离"]
    facts = {"available": dict.fromkeys(team + ["香菱"])}
    reply = {"team": team, "keys": [n + " E" for n in team]}
    with (patch.object(planner, "_ask_json", return_value=reply) as request,
          patch.object(planner, "_review_rotation", side_effect=[{"risks": ["复核"]}, {}])):
        planner.ask_choice(None, "配队", facts, team=True)
        first, repair = [call.args[2] for call in request.call_args_list]
        assert "checks" not in first["kqm"]
        assert "kqm" not in repair["context"]
        assert "香菱" not in repair["kqm"]["roles"]
        assert "checks" in repair["kqm"]


def test_card_request_unchanged():
    from pojun.games.genshin_theater import online_choice as planner
    with patch.object(planner, "_ask_json", return_value={"pick": 1}) as request:
        planner.ask_choice(None, "选卡", {"options": ["战斗", "伙伴"]})
        assert "kqm" not in request.call_args.args[2]


def test_repeating_form_switch_wrong_attack_and_buff_order_repair_once():
    from pojun.games.genshin_theater import online_choice as planner
    team = ["芙宁娜", "班尼特", "玛薇卡", "钟离"]
    old = ["芙宁娜 EQ", "芙宁娜 重击@0.7", "钟离 长按E@0.8",
           "玛薇卡 Q", "玛薇卡 普攻@6.8", "班尼特 EQ"]
    replacement = ["芙宁娜 EQ", "钟离 长按E@0.8", "班尼特 EQ", "玛薇卡 Q", "玛薇卡 重击@6.8"]
    with (patch.object(planner, "_ask_json", side_effect=[{"keys": old}, {"keys": replacement}]) as ask,
          patch("pojun.games.genshin_theater.strategy_reference.strategy_reference", return_value={})):
        assert planner.ask_rotation(None, team, {}) == replacement
        assert ask.call_count == 2
        repair = ask.call_args.args[2]
        assert repair["previous"] == old
        assert "禁止无条件切换形态" in ask.call_args.args[1]
        assert all(any(reason in risk for risk in repair["risks"])
                   for reason in ("切换荒芒", "6.8秒只有普攻", "12秒增益"))
        assert ask.call_args.kwargs["timeout"] == 8


def test_rotation_keeps_trigger_actions_and_detects_known_delay():
    team = ["芙宁娜", "班尼特", "玛薇卡", "钟离"]
    setup = ["芙宁娜 EQ", "钟离 长按E@0.8", "班尼特 Q", "玛薇卡 Q"]
    assert not guides.review_guide_moves(team, setup + ["玛薇卡 普攻@0.7", "玛薇卡 重击@5"])
    assert not guides.review_guide_moves(team, setup + ["玛薇卡 普攻@0.2~6.8", "玛薇卡 E"])
    delay = ["班尼特 Q", "芙宁娜 EQ", "钟离 普攻@6", "玛薇卡 Q", "玛薇卡 重击@6.8"]
    assert "6秒前置" in guides.review_guide_moves(team, delay)["risks"][0]
    # No real timing information for an intervening cast, so do not force a retry.
    delay[2] = "钟离 长按E@0.7"
    assert set(guides.review_guide_moves(team, delay)) == {"hints"}


@pytest.mark.parametrize("duration, valid", [("0.2", True), ("6.8", True), ("10", True),
                                            ("10.1", False), ("1~6", False)])
def test_charged_duration_contract(duration, valid):
    from pojun.games.genshin_theater import online_choice as planner
    team = ["芙宁娜", "班尼特", "玛薇卡", "钟离"]
    keys = ["芙宁娜 EQ", "钟离 长按E@0.8", "班尼特 Q", "玛薇卡 Q", "玛薇卡 重击@" + duration]
    assert planner._valid_rotation(team, keys) is valid


def test_attack_preference_is_ability_specific():
    team = ["宵宫", "行秋", "班尼特", "钟离"]
    setup = ["行秋 EQ", "钟离 长按E@0.8", "班尼特 Q", "宵宫 E"]
    assert not guides.review_guide_moves(team, setup + ["宵宫 普攻@6.8"])
    assert "普攻为主" in guides.review_guide_moves(team, setup + ["宵宫 重击@6.8"])["risks"][0]


def test_hold_skill_cannot_replace_stance_attack_in_live_or_cached_plan():
    from pojun.games.genshin_theater.rotation_memory import RotationMemory, signature
    team = ["玛薇卡", "芙宁娜", "班尼特", "希诺宁"]
    setup = ["希诺宁 E", "希诺宁 普攻@1", "希诺宁 普攻@1", "班尼特 E", "班尼特 Q",
             "芙宁娜 E", "芙宁娜 Q", "玛薇卡 Q"]
    wrong = setup + ["玛薇卡 长按E@7"]
    assert "长按E" in guides.review_guide_moves(team, wrong)["risks"][0]
    assert "risks" not in guides.review_guide_moves(team, setup + ["玛薇卡 重击@7"])
    context = {"act": 3, "enemies": ["测试"]}
    storage = {signature("test", context, team): dict(keys=wrong, guide=["Q后重击"])}
    with patch.object(RotationMemory, "_read", return_value=storage):
        assert RotationMemory(None).lookup("test", context, team) is None


def test_recheck_previously_cached_loop_without_modifying_cache():
    from pojun.games.genshin_theater.rotation_memory import RotationMemory, signature
    team = ["芙宁娜", "班尼特", "玛薇卡", "钟离"]
    context = {"act": 2, "enemies": ["测试"]}
    entry = ["芙宁娜 EQ", "芙宁娜 重击@0.7", "钟离 长按E@0.8",
             "班尼特 Q", "玛薇卡 Q", "玛薇卡 普攻@6.8"]
    storage = {signature("test", context, team): entry}
    with patch.object(RotationMemory, "_read", return_value=storage):
        assert RotationMemory(None).lookup("test", context, team) is None
    assert entry[-1] == "玛薇卡 普攻@6.8"
