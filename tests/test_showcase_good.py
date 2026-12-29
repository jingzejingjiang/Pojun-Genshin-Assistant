"""Pure synthetic protocol fixtures. No game, credentials or network."""
from copy import deepcopy

import pytest

from pojun.importers.good_importer import parse_good_payload
from pojun.importers.showcase_good import convert


UID = "123456789"


def sample():
    return {"uid": UID, "playerInfo": {"nickname": "unused"}, "avatarInfoList": [{
        "avatarId": 10000002,
        "propMap": {"4001": {"val": "90"}, "1002": {"val": "6"}},
        "skillLevelMap": {"10018": 8, "10019": 10, "10024": 9},
        "talentIdList": [21, 22],
        "equipList": [
            {"itemId": 11401, "weapon": {"level": 90, "promoteLevel": 6, "affixMap": {"111401": 4}},
             "flat": {"itemType": "ITEM_WEAPON", "rankLevel": 4, "nameTextMapHash": "2474354867"}},
            {"itemId": 32543, "reliquary": {"level": 21},
             "flat": {"itemType": "ITEM_RELIQUARY", "rankLevel": 5, "equipType": "EQUIP_BRACER",
                      "setNameTextMapHash": "3539134667",
                      "reliquaryMainstat": {"mainPropId": "FIGHT_PROP_HP"},
                      "reliquarySubstats": [{"appendPropId": "FIGHT_PROP_CRITICAL", "statValue": 10.5},
                                            {"appendPropId": "FIGHT_PROP_ATTACK_PERCENT", "statValue": 4.7}]}},
        ]
    }]}


def test_convert_keeps_public_subset_only_and_orders_skills():
    response = sample()
    original = deepcopy(response)
    good = convert(response, UID)
    assert original == response
    assert good["format"] == "GOOD" and good["version"] == 3 and good["source"] == "enka_showcase"
    assert good["characters"] == [dict(key="KamisatoAyaka", element="Cryo", level=90,
                                      talent=dict(auto=9, skill=8, burst=10), ascension=6, constellation=2)]
    assert good["weapons"] == [dict(key="FavoniusSword", location="KamisatoAyaka",
                                   level=90, ascension=6, refinement=5)]
    assert good["artifacts"] == [dict(setKey="GoldenTroupe", location="KamisatoAyaka",
                                      slotKey="flower", rarity=5, level=20, mainStatKey="hp",
                                      substats=[dict(key="critRate_", value=10.5), dict(key="atk_", value=4.7)])]
    assert parse_good_payload(good).is_valid
    assert UID not in str(good) and "unused" not in str(good)


def test_traveler_depot_and_later_avatar_no_equipment_guesses():
    rows = sample()["avatarInfoList"]
    first = rows[0]
    first.pop("equipList")
    first.pop("talentIdList")
    first.update(avatarId=10000005, skillDepotId=504, skillLevelMap={"100543": 7, "10067": 8, "10068": 9})
    rows.append(dict(avatarId=10000126, propMap=first["propMap"],
                     skillLevelMap={"11261": 4, "11262": 8, "11265": 9}))
    good = convert({"uid": int(UID), "avatarInfoList": rows}, UID)
    assert [(c["key"], c["element"]) for c in good["characters"]] == [("Traveler", "Anemo"), ("Zibai", "Geo")]
    assert not good["weapons"] and not good["artifacts"]
    assert good["characters"][0]["constellation"] == 0


@pytest.mark.parametrize("mutation", [
    lambda p, a, w, r: p.pop("uid"),
    lambda p, a, w, r: p.update(uid="111111111"),
    lambda p, a, w, r: p["playerInfo"].update(uid="111111111"),
    lambda p, a, w, r: p.update(avatarInfoList=[]),
    lambda p, a, w, r: a.update(avatarId=1),
    lambda p, a, w, r: a["propMap"]["4001"].update(val=101),
    lambda p, a, w, r: a["propMap"]["1002"].update(val=0),
    lambda p, a, w, r: a.update(skillLevelMap={}),
    lambda p, a, w, r: a.update(talentIdList=[1, 1]),
    lambda p, a, w, r: p["avatarInfoList"].append(dict(a, equipList=[])),
    lambda p, a, w, r: w.update(itemId=0),
    lambda p, a, w, r: w.update(itemId=12401, flat={"itemType": "ITEM_WEAPON"}),
    lambda p, a, w, r: w["weapon"].update(level=90, promoteLevel=4),
    lambda p, a, w, r: w["weapon"].update(affixMap={"111401": 5}),
    lambda p, a, w, r: r.update(itemId=9999999),
    lambda p, a, w, r: r["flat"].update(equipType="EQUIP_RING"),
    lambda p, a, w, r: r["flat"].update(setNameTextMapHash="0"),
    lambda p, a, w, r: r["flat"].update(rankLevel=4),
    lambda p, a, w, r: r["flat"]["reliquarySubstats"][0].update(statValue=float("nan")),
    lambda p, a, w, r: r["flat"]["reliquaryMainstat"].update(mainPropId="FIGHT_PROP_DEFENSE"),
    lambda p, a, w, r: r["reliquary"].update(level=22),
    lambda p, a, w, r: a["equipList"].append(r),
])
def test_invalid_or_unmapped_export_is_rejected(mutation):
    doc = sample()
    avatar = doc["avatarInfoList"][0]
    mutation(doc, avatar, *avatar["equipList"])
    with pytest.raises(ValueError):
        convert(doc, UID)
