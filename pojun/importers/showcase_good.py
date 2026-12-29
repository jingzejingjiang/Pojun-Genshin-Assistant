"""Convert a verified public Enka showcase to partial GOOD without network access.

showcase_ids.json records the pinned ID map sources. Protocol definitions:
https://github.com/EnkaNetwork/API-docs/blob/master/docs/gi/api.md
The caller must merge only observed equipment, never replace an inventory.
"""
from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
import re

from .good_importer import parse_good_payload


_SLOTS = ("EQUIP_BRACER", "EQUIP_NECKLACE", "EQUIP_SHOES", "EQUIP_RING", "EQUIP_DRESS")
_KEYS = ("flower", "plume", "sands", "goblet", "circlet")
_STATS = {
    "HP": "hp", "ATTACK": "atk", "DEFENSE": "def",
    "HP_PERCENT": "hp_", "ATTACK_PERCENT": "atk_", "DEFENSE_PERCENT": "def_",
    "CRITICAL": "critRate_", "CRITICAL_HURT": "critDMG_", "CHARGE_EFFICIENCY": "enerRech_",
    "HEAL_ADD": "heal_", "ELEMENT_MASTERY": "eleMas", "PHYSICAL_ADD_HURT": "physical_dmg_",
    "FIRE_ADD_HURT": "pyro_dmg_", "ELEC_ADD_HURT": "electro_dmg_",
    "WATER_ADD_HURT": "hydro_dmg_", "WIND_ADD_HURT": "anemo_dmg_",
    "ICE_ADD_HURT": "cryo_dmg_", "ROCK_ADD_HURT": "geo_dmg_", "GRASS_ADD_HURT": "dendro_dmg_",
}


@lru_cache(maxsize=1)
def _maps():
    data = json.loads(Path(__file__).with_name("showcase_ids.json").read_bytes())
    data["artifacts"] = {
        item: (sid, slot, rarity)
        for sid, slot, rarity, items in data.pop("relics") for item in items
    }
    return data


def _number(value, low=0, high=2**32 - 1):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        value = int(value)
    if type(value) is not int or not low <= value <= high:
        raise ValueError("展示柜数值缺失或超出范围")
    return value


def _stat(name):
    if not isinstance(name, str) or not name.startswith("FIGHT_PROP_"):
        raise ValueError("缺少展示柜词条")
    return _STATS[name.removeprefix("FIGHT_PROP_")]


def _artifact(item_id, raw, flat):
    sid, slot, rarity = _maps()["artifacts"][item_id]
    key, name_hash = _maps()["sets"][sid]
    if (flat["equipType"] != _SLOTS[slot] or _number(flat["rankLevel"]) != rarity
            or str(flat.get("setNameTextMapHash", name_hash)) != name_hash):
        raise ValueError("圣遗物套装、部位或星级与物品编号不符")
    subs = []
    for sub in flat.get("reliquarySubstats", []):
        value = sub["statValue"]
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("圣遗物副词条数值无效")
        subs.append({"key": _stat(sub["appendPropId"]), "value": value})
    return dict(setKey=key, slotKey=_KEYS[slot], rarity=rarity, level=_number(raw["level"], 1, 21) - 1,
                mainStatKey=_stat(flat["reliquaryMainstat"]["mainPropId"]), substats=subs)


def _weapon(item_id, raw, flat, weapon_type):
    key, expected, rarity, name_hash = _maps()["weapons"][str(item_id)]
    if (weapon_type != expected or _number(flat.get("rankLevel", rarity)) != rarity
            or str(flat.get("nameTextMapHash", name_hash)) != name_hash):
        raise ValueError("武器名称、类型或星级与物品编号不符")
    affix = raw.get("affixMap", {})
    if not isinstance(affix, dict) or len(affix) > 1 or (not affix and rarity >= 3):
        raise ValueError("武器精炼信息不完整")
    rank = _number(next(iter(affix.values())), 0, 4) + 1 if affix else 1
    level = _number(raw["level"], 1, 90)
    asc = _number(raw.get("promoteLevel", 0), 0, 6)
    if not (1, 20, 40, 50, 60, 70, 80)[asc] <= level <= (20, 40, 50, 60, 70, 80, 90)[asc]:
        raise ValueError("武器等级与突破不符")
    return dict(key=key, level=level, ascension=asc, refinement=rank)


def _append(good, row):
    if not isinstance(row, dict):
        raise ValueError("展示柜角色记录无效")
    avatars = _maps()["avatars"]
    aid = str(_number(row["avatarId"], 1))
    if aid not in avatars:
        aid += "-" + str(_number(row["skillDepotId"], 1))
    key, element, weapon_type, order = avatars[aid]
    props = row["propMap"]
    level = _number(props["4001"]["val"], 1, 100)
    ascension = _number(props["1002"]["val"], 0, 6)
    consts = row.get("talentIdList", [])
    if not isinstance(consts, list) or len(consts) > 6 or len({_number(c, 1) for c in consts}) != len(consts):
        raise ValueError("展示柜命座无效")
    # Only base levels, in Enka's SkillOrder. Sorting skill IDs can swap E and A.
    levels = row["skillLevelMap"]
    talents = {name: _number(levels[str(sid)], 1, 15)
               for name, sid in zip(("auto", "skill", "burst"), order, strict=True)}
    good["characters"].append(dict(key=key, element=element, level=level, ascension=ascension,
                                   constellation=len(consts), talent=talents))
    items = row.get("equipList", [])
    if not isinstance(items, list) or len(items) > 6:
        raise ValueError("展示柜装备列表无效")
    for item in items:
        flat = item["flat"]
        item_id = _number(item["itemId"], 1)
        if flat["itemType"] == "ITEM_WEAPON" and "reliquary" not in item:
            detail = _weapon(item_id, item["weapon"], flat, weapon_type)
            target = "weapons"
        elif flat["itemType"] == "ITEM_RELIQUARY" and "weapon" not in item:
            detail = _artifact(item_id, item["reliquary"], flat)
            target = "artifacts"
        else:
            raise ValueError("展示柜装备类型无效")
        # itemId identifies a type shared by many pieces, not a unique instance.
        good[target].append(dict(detail, location=key))


def convert(payload: dict, uid: str) -> dict:
    """Validate a single UID and return its visible subset or raise ValueError."""
    if (not isinstance(uid, str) or not re.fullmatch(r"[0-9]{6,12}", uid)
            or not isinstance(payload, dict) or str(payload.get("uid")) != uid):
        raise ValueError("展示柜 UID 缺失或不一致")
    player = payload.get("playerInfo", {})
    if not isinstance(player, dict) or str(player.get("uid", uid)) != uid:
        raise ValueError("展示柜玩家 UID 不一致")
    rows = payload.get("avatarInfoList")
    if not isinstance(rows, list) or not rows:
        raise ValueError("展示柜没有公开角色详情")
    good = dict(format="GOOD", version=3, source="enka_showcase", characters=[], weapons=[], artifacts=[])
    try:
        for row in rows:
            if isinstance(row, dict) and str(row.get("uid", uid)) != uid:
                raise ValueError("展示柜角色 UID 不一致")
            _append(good, row)
        # Generic GOOD imports tolerate duplicate names and level/ascension
        # conflicts as warnings. A verified showcase cannot have either.
        parsed = parse_good_payload(good)
        if not parsed.is_valid or parsed.warning_count:
            raise ValueError("展示柜数据未通过 GOOD 校验")
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError, OSError):
        raise ValueError("展示柜字段不完整或编号未收录，请更新映射") from None
    return good
