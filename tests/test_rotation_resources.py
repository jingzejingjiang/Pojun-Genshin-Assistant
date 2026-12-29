"""Static evidence about resource preparation and counted attacks, independent of network and accounts."""
from unittest.mock import patch

import pytest

from pojun.games.genshin_theater import mechanic_review as review
from pojun.games.genshin_theater.strategy_guides import review_guide_moves


TEAM = ["玛薇卡", "芙宁娜", "班尼特", "希诺宁"]


@pytest.mark.parametrize("actions", [
    ["EQ", "重击@3", "普攻x4", "重击@2", "普攻x3"],
    ["E", "普攻@8~10"],
    ["重击@1", "E", "普攻x2"],
    ["E", "重击@1", "Q", "普攻x3"],
])
def test_ordered_recovery_cannot_skip_or_reuse_consumed_mark(actions):
    team = ["阿蕾奇诺", *TEAM[1:]]
    keys = ["阿蕾奇诺 " + a for a in actions]
    result = review.review_rotation(team, keys)
    assert "生命之契" in result["risks"][0]
    assert "重击" in review.resource_facts(team)["阿蕾奇诺"]


@pytest.mark.parametrize("actions", [
    ["阿蕾奇诺 E", "班尼特 Q", "阿蕾奇诺 重击@1", "阿蕾奇诺 普攻x4"],
    ["阿蕾奇诺 QE", "阿蕾奇诺 重击@1", "阿蕾奇诺 普攻@6", "阿蕾奇诺 Q"],
    ["阿蕾奇诺 EQ", "芙宁娜 普攻x2"],
    ["阿蕾奇诺 Q"],
    ["阿蕾奇诺 E"],
])
def test_ordered_recovery_respects_swaps_and_optional_skills(actions):
    assert "risks" not in review.review_rotation(["阿蕾奇诺", *TEAM[1:]], actions)


def test_notes_follow_catalog_alias_and_hide_nonparty_data():
    notes = review.resource_facts(["Mavuika", "班尼特", "希诺宁", "unlisted", "https://example.invalid"])
    assert set(notes) == {"玛薇卡", "班尼特", "希诺宁"}
    assert "战意" in notes["玛薇卡"] and "产球" in notes["班尼特"]
    assert "有效" in notes["希诺宁"] and "http" not in str(notes)
    assert "蛇之狡谋" in review.resource_facts(["丝柯克"])["丝柯克"]
    with patch.object(review, "RULES", review.RULES.with_name("no-such-data.json")):
        assert not review.resource_facts(TEAM)


def test_only_report_resource_uncertainty_never_force_a_fixed_rotation():
    report = review.review_rotation(TEAM, ["班尼特 QE", "芙宁娜 EQ", "玛薇卡 Q", "玛薇卡 重击@7"])
    assert set(report) == {"hints"}
    assert any("接取" in h for h in report["hints"])
    assert any("战意" in h for h in report["hints"])
    assert any("产球" in h for h in review.review_rotation(TEAM, ["班尼特 Q"])["hints"])
    setup = ["玛薇卡 E", "希诺宁 E", "希诺宁 普攻x2", "芙宁娜 EQ", "班尼特 EQ",
             "希诺宁 E", "希诺宁 普攻x2", "玛薇卡 Q", "玛薇卡 重击@7"]
    assert review.review_rotation(TEAM, setup) == {}
    # Don't let the first visit excuse a second incomplete setup.
    setup[6] = "希诺宁 普攻x1"
    assert "2次有效命中" in review.review_rotation(TEAM, setup)["risks"][0]
    setup[2] = "希诺宁 普攻@0.3~1"
    assert "2次有效命中" in review.review_rotation(TEAM, setup)["risks"][0]


@pytest.mark.parametrize("count", [2, 5, 10])
def test_taps_not_seconds_and_teamwide_trigger_after_burst(count):
    team = ["希诺宁", "娜维娅", "行秋", "夜兰"]
    hands = ["行秋 Q", "希诺宁 E", f"希诺宁 普攻x{count}"]
    assert review.review_rotation(team, hands) == {}
    assert "首轮" in review.review_rotation(team, hands[1:] + hands[:1])["hints"][0]
    low_conversion = ["希诺宁", "娜维娅", "行秋", "兹白"]
    assert "risks" not in review.review_rotation(low_conversion, ["希诺宁 E", "希诺宁 普攻x1"])
    assert "risks" in review.review_rotation(team, ["希诺宁 E", "希诺宁 普攻x1", "夜兰 普攻x2"])


def test_counted_attacks_do_not_hide_wrong_attack_and_buff_order():
    moves = ["希诺宁 E", "希诺宁 普攻x2", "芙宁娜 EQ", "玛薇卡 Q", "玛薇卡 普攻@6", "班尼特 Q"]
    risks = review_guide_moves(TEAM, moves)["risks"]
    assert any("重击" in risk for risk in risks)
    assert any("首轮" in risk for risk in risks)
    good = ["班尼特 Q", "希诺宁 E", "希诺宁 普攻x10", "芙宁娜 EQ", "玛薇卡 Q", "玛薇卡 重击@6"]
    assert "risks" not in review_guide_moves(TEAM, good)
