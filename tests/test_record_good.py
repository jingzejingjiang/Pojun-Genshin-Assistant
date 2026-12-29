"""Synthetic offline character/detail records."""
from copy import deepcopy

import pytest

from pojun.importers.good_importer import parse_good_payload
from pojun.importers.record_good import convert


UID = "100222333"


def record():
    return dict(
        base=dict(id=10000122, level=90, max_level=90, element="Grass", actived_constellation_num=1),
        skills=[dict(skill_type=1, level=8), dict(skill_type=1, level=11, base_level=8),
                dict(skill_type=1, level=10), dict(skill_type=2, level=1)],
        weapon=dict(id=14521, level=90, max_level=90, affix_level=1),
        property_map={"101": {"name": "生命值"}, "102": {"name": "CRIT DMG"}},
        relics=[dict(id=20543, pos=1, level=20, rarity=5,
                     main_property=dict(property_type=101, value="4,780"),
                     sub_property_list=[dict(property_type=101, value="10.5%", times=1),
                                        dict(property_type=102, value="+28.0%", times=3),
                                        dict(name="暴击率", value="3.1％"),
                                        dict(property_type="FIGHT_PROP_ELEMENT_MASTERY", value=23)])],
    )


def test_record_mapping_and_values():
    row = record()
    original = deepcopy(row)
    good = convert([row], UID)
    assert row == original
    assert good["uid"] == UID and good["scope"] == "equipped_record"
    assert good["format"] == "GOOD" and good["version"] == 3
    assert parse_good_payload(good).is_valid
    assert good["characters"][0]["talent"] == {"auto": 8, "skill": 8, "burst": 10}
    assert good["weapons"] == [dict(key="ReliquaryOfTruth", level=90, ascension=6, refinement=1, location="Nefer")]
    assert good["artifacts"] == [dict(setKey="DeepwoodMemories", slotKey="flower", rarity=5, level=20,
                                      location="Nefer", mainStatKey="hp", totalRolls=8,
                                      substats=[dict(key="hp_", value=10.5), dict(key="critDMG_", value=28),
                                                dict(key="critRate_", value=3.1), dict(key="eleMas", value=23)])]


@pytest.mark.parametrize("aid,levels,base", [
    (10000058, [8, 9, 13], [8, 6, 10]),
    (10000111, [9, 8, 10], [6, 8, 7]),
    (10000033, [9, 9, 13], [9, 6, 10]),
])
def test_constellation_slots_and_legacy_layout(aid, levels, base):
    row = dict(avatar_id=aid, level=90, constellation=5, skills=[dict(level=v) for v in levels])
    good = convert([row], UID)
    assert list(good["characters"][0]["talent"].values()) == base
    assert not good["weapons"] and not good["artifacts"]


def test_set_only_legacy_fields():
    row = record()
    art = row.pop("relics")[0]
    art.pop("id")
    art["set"] = dict(id=15025)
    art["equip_type"] = "EQUIP_BRACER"
    art.pop("pos")
    row["reliquaries"] = [art]
    row["base"].pop("actived_constellation_num")
    row["constellations"] = [dict(is_actived=True), dict(is_actived=False)]
    good = convert([row], UID)
    assert good["artifacts"][0]["setKey"] == "DeepwoodMemories"
    assert good["characters"][0]["constellation"] == 1


@pytest.mark.parametrize("change", [
    lambda r: r.update(role_id="199999999"),
    lambda r: r["base"].update(uid="222333444"),
    lambda r: r["base"].update(id=1),
    lambda r: r["base"].update(level=101),
    lambda r: r["base"].update(element="Fire"),
    lambda r: r["base"].update(promote_level=4),
    lambda r: r.update(skills=[]),
    lambda r: r["skills"][1].update(base_level=11),
    lambda r: r["weapon"].update(affix_level=0),
    lambda r: r["weapon"].update(id=11401),
    lambda r: r["relics"][0].update(pos=2),
    lambda r: r["relics"][0].update(set_id=15032),
    lambda r: r["relics"][0]["sub_property_list"][0].update(value="abc"),
    lambda r: r["relics"][0]["sub_property_list"][0].update(value="nan"),
    lambda r: r["relics"].append(deepcopy(r["relics"][0])),
])
def test_invalid_record(change):
    row = record()
    change(row)
    with pytest.raises(ValueError):
        convert([row], UID)
