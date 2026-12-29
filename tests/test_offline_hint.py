import pytest

from pojun.games.genshin_theater.offline_hint import suggest


@pytest.mark.parametrize("stage", ["伙伴招募", "演出结算"])
def test_recruitment(stage):
    cards = [dict(name="甲", level=80), dict(name="乙", level=90)]
    assert suggest(stage, dict(options=cards))[0] == 1
    assert suggest(stage, dict(options=cards[::-1]))[0] == 0
    assert suggest(stage, dict(options=cards, available=[dict(name="乙")]))[0] == 0
    assert suggest(stage, dict(options=cards, choose=2)) is None
    assert suggest(stage, dict(options=cards * 2)) is None


def test_coverage_and_visible_level():
    cards = [dict(name="行秋", level=90), dict(name="班尼特", level=90)]
    assert suggest("伙伴招募", dict(options=cards, available=["芙宁娜"]))[0] == 1
    assert suggest("伙伴招募", dict(options=cards, available=["香菱"]))[0] == 0


def test_budget_and_roster():
    facts = dict(options=["战斗·普通", "伙伴·岩", "神秘收获"], costs=[90,-80,0],
                 flowers=80, last_seen_available=list("甲乙丙"))
    assert suggest("选卡", facts)[0] == 1
    assert suggest("选卡", dict(facts, flowers=79))[0] == 2
    assert suggest("选卡", dict(facts, last_seen_available=list("甲乙丙丁")))[0] == 2
    assert suggest("选卡", dict(facts, costs=[90,None,None])) is None
    assert suggest("选卡", dict(facts, costs=[90,None,None], last_seen_available=list("甲乙丙丁")))[0] == 0


@pytest.mark.parametrize("stage", ["配队", "战斗中", "combat", "伙伴详情", ""])
def test_no_other_screens(stage):
    assert suggest(stage, {"options": ["战斗"], "costs": [90]}) is None


def test_incomplete_evidence():
    assert suggest("选卡", dict(options=["伙伴", "战斗"], costs=[-80])) is None
    assert suggest("选卡", dict(options=["伙伴"], costs=[-80])) is None
    assert suggest("选卡", dict(options=["战斗"], costs=[None])) is None
    assert suggest("伙伴招募", dict(options=[dict(name="", level=80)])) is None
