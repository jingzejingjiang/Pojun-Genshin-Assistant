"""Offline character/detail data.list to equipped GOOD v3.

The verified role UID and property_map live outside data.list. The caller
supplies the bound UID and copies the response property_map into each row.
References: https://github.com/LeiShi1313/genshin-good-exporter (conversion
conventions). The two adjacent data tables document their upstream revisions.
"""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

from .good_importer import parse_good_payload, VALID_STAT_KEYS
from .showcase_good import _KEYS, _SLOTS, _maps, _number, _stat

_ELEMENTS = {"fire": "Pyro", "water": "Hydro", "electric": "Electro", "ice": "Cryo",
             "grass": "Dendro", "rock": "Geo", "wind": "Anemo"}
_LABELS = {
    "hp": "hp", "生命值": "hp", "生命值上限": "hp", "hppercent": "hp_",
    "atk": "atk", "attack": "atk", "攻击力": "atk", "atkpercent": "atk_", "attackpercent": "atk_",
    "def": "def", "defense": "def", "防御力": "def", "defpercent": "def_", "defensepercent": "def_",
    "暴击率": "critRate_", "critrate": "critRate_", "暴击伤害": "critDMG_", "critdmg": "critDMG_",
    "criticaldamage": "critDMG_", "元素充能效率": "enerRech_", "energyrecharge": "enerRech_",
    "元素精通": "eleMas", "elementalmastery": "eleMas", "治疗加成": "heal_", "healingbonus": "heal_",
    "物理伤害加成": "physical_dmg_", "physicaldmgbonus": "physical_dmg_",
}
for _zh, _en in zip("火水雷冰草岩风", _ELEMENTS.values(), strict=True):
    _LABELS[_zh+"元素伤害加成"] = _LABELS[_en.lower()+"dmgbonus"] = _en.lower()+"_dmg_"


@lru_cache(maxsize=1)
def _boosts():
    return json.loads(Path(__file__).with_name("record_talents.json").read_bytes())


def _pick(row, *keys):
    return next((row[k] for k in keys if row.get(k) is not None), None)


def _identity(obj, uid):
    for k in ("uid", "UID", "gameUid", "game_uid", "playerUid", "role_id"):
        if k in obj and str(obj[k]) != uid:
            raise ValueError("战绩账号不一致")


def _level(obj, weapon=False):
    level = _number(obj["level"], 1, 90 if weapon else 100)
    explicit = _pick(obj, "ascension", "promote_level", "promoteLevel")
    limit = _pick(obj, "max_level", "maxLevel", "level_cap")
    caps = (20, 40, 50, 60, 70, 80, 90)
    possible = {i for i, (lo, hi) in enumerate(zip((1, *caps[:-1]), caps))
                if lo <= level <= (100 if i == 6 and not weapon else hi)}
    if limit is not None:
        cap = _number(limit, level, 90 if weapon else 100)
        if cap > 90 and cap not in (95, 100):
            raise ValueError("角色等级上限无效")
        possible &= {caps.index(min(90, cap))}
    if explicit is not None:
        possible &= {_number(explicit, 0, 6)}
    if len(possible) != 1:
        raise ValueError("战绩等级与突破状态冲突或不明确")
    return level, possible.pop()


def _constellation(row, base):
    raw = _pick(base, "actived_constellation_num", "constellation")
    if raw is None:
        raw = _pick(row, "actived_constellation_num", "constellation")
    if "constellations" in row:
        flags = [_pick(x, "is_actived", "is_unlocked") for x in row["constellations"]]
        if any(type(v) is not bool for v in flags) or len(flags) > 6:
            raise ValueError("战绩命座记录无效")
        if raw is None:
            raw = sum(flags)
        elif flags and _number(raw) != sum(flags):
            raise ValueError("战绩命座数量不一致")
    return _number(raw, 0, 6)


def _talents(row, key, cons, ascension):
    skills = [s for s in row["skills"] if s.get("is_unlock") is not False]
    active = [s for s in skills if str(s.get("skill_type")) == "1"]
    if not active:
        active = [s for s in skills if s.get("can_enhanced") is True]
    if not active and all("skill_type" not in s for s in skills):
        active = skills
    if len(active) != 3:
        raise ValueError("缺少可确认的普攻、战技或爆发天赋")
    boosts = _boosts()
    cap = boosts["limits"][ascension]
    result = {}
    for slot, skill in zip(("auto", "skill", "burst"), active):
        raw = _pick(skill, "base_level", "original_level", "level_before_enhanced")
        if raw is not None and "level" in skill and _number(raw, 1, cap) > _number(skill["level"], 1, 15):
            raise ValueError("天赋基础等级高于显示等级")
        if raw is None:
            raw = _number(skill["level"], 1, 15)
            if cons >= 3:
                for threshold, target in zip((3, 5), boosts["slots"][key], strict=True):
                    if cons >= threshold and target == slot:
                        raw -= 3
        result[slot] = _number(raw, 1, cap)
    return result


def _property(prop, labels):
    token = _pick(prop, "property_type", "type", "key")
    descriptor = labels.get(str(token), labels.get(token, {}))
    raw = unicodedata.normalize("NFKC", str(_pick(prop, "value", "final", "amount"))).strip()
    if not re.fullmatch(r"\+?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?%?", raw):
        raise ValueError("战绩词条数值格式无效")
    value = float(raw.rstrip("%").replace(",", ""))
    if not 0 < value < 100000:
        raise ValueError("战绩词条数值越界")
    if str(token).startswith("FIGHT_PROP_"):
        key = _stat(token)
    elif token in VALID_STAT_KEYS:
        key = token
    else:
        label = (_pick(prop, "name", "filter_name", "property_name") or
                 _pick(descriptor, "name", "filter_name", "property_name") or token)
        name = re.sub(r"[\s%％.]", "", str(label)).lower().replace("percentage", "percent")
        key = _LABELS[name]
        if key in ("hp", "def", "atk") and raw.endswith("%"):
            key += "_"
    if raw.endswith("%") and not key.endswith("_"):
        raise ValueError("战绩词条单位冲突")
    return key, value


def _relic(obj, labels):
    maps = _maps()
    piece = _pick(obj, "id", "reliquary_id")
    sid = _pick(obj, "set_id", "reliquary_set_id") or _pick(obj.get("set", {}), "id", "set_id")
    rarity = _number(obj["rarity"], 1, 5)
    pos = _pick(obj, "pos", "slot", "slotKey", "equip_type")
    slot = (_SLOTS.index(pos) if pos in _SLOTS else _KEYS.index(pos)
            if pos in _KEYS else _number(pos, 1, 5) - 1)
    if piece is not None:
        mapped, expected_slot, expected_rank = maps["artifacts"][_number(piece, 1)]
        if ((sid is not None and str(sid) != mapped) or slot != expected_slot or rarity != expected_rank):
            raise ValueError("战绩圣遗物编号与套装、部位或星级不符")
        sid = mapped
    set_key = maps["sets"][str(sid)][0]
    main, _ = _property(_pick(obj, "main_property", "mainProperty"), labels)
    subs = _pick(obj, "sub_property_list", "substats")
    if not isinstance(subs, list) or len(subs) > 4:
        raise ValueError("战绩圣遗物副词条缺失或超限")
    entries = []
    for sub in subs:
        key, value = _property(sub, labels)
        entries.append(dict(key=key, value=value))
    result = dict(setKey=set_key, slotKey=_KEYS[slot], level=_number(obj["level"], 0, 20),
                  rarity=rarity, mainStatKey=main, substats=entries)
    if rarity == 5 and any("times" in s or "rolls" in s for s in subs):
        rolls = len(subs) + sum(_number(s.get("times", s.get("rolls", 0)), 0, 5) for s in subs)
        result["totalRolls"] = _number(rolls, 3, 9)
    return result


def _append(out, row, uid):
    base = row.get("base", row)
    _identity(row, uid)
    _identity(base, uid)
    avatars = _maps()["avatars"]
    aid = str(_number(_pick(base, "id", "avatar_id", "avatarId"), 1))
    elem = str(base.get("element", "")).lower()
    element = _ELEMENTS.get(elem, elem.capitalize())
    if aid not in avatars:
        forms = [k for k, v in avatars.items() if k.startswith(aid+"-") and element == v[1]]
        if len(forms) != 1:
            raise ValueError("战绩角色编号或旅行者元素未识别")
        aid = forms[0]
    key, expected, kind, _ = avatars[aid]
    if element and expected != element:
        raise ValueError("战绩角色编号与元素不符")
    role = key + expected if key == "Traveler" else key
    level, asc = _level(base)
    cons = _constellation(row, base)
    if cons and role not in _boosts()["slots"]:
        raise ValueError("战绩角色命座未收录")
    out["characters"].append(dict(key=role, level=level, element=expected, ascension=asc,
                                  constellation=cons, talent=_talents(row, role, cons, asc)))
    w = row.get("weapon")
    if w is not None:
        _identity(w, uid)
        wid = str(_number(_pick(w, "id", "weapon_id"), 1))
        weapon, weapon_kind, rarity, _ = _maps()["weapons"][wid]
        if kind != weapon_kind or _number(w.get("rarity", rarity)) != rarity:
            raise ValueError("战绩武器类型或星级不符")
        level, asc = _level(w, weapon=True)
        refinement = _number(_pick(w, "affix_level", "refinement", "rank_level"), 1, 5)
        out["weapons"].append(dict(key=weapon, level=level, ascension=asc, refinement=refinement, location=key))
    relics = _pick(row, "relics", "reliquaries", "artifacts")
    if relics is not None:
        if not isinstance(relics, list) or len(relics) > 5:
            raise ValueError("战绩圣遗物列表无效")
        for piece in relics:
            _identity(piece, uid)
            out["artifacts"].append(dict(_relic(piece, row.get("property_map", {})), location=key))


def convert(rows: list[dict], uid: str) -> dict:
    """Return equipped data only. Unknown or inconsistent rows abort the batch."""
    if not isinstance(uid, str) or not re.fullmatch(r"[0-9]{6,12}", uid):
        raise ValueError("战绩 UID 无效")
    if not isinstance(rows, list) or not rows:
        raise ValueError("战绩详情为空")
    out = dict(format="GOOD", version=3, source="hoyolab_record", uid=uid, scope="equipped_record",
               characters=[], weapons=[], artifacts=[])
    try:
        for row in rows:
            _append(out, row, uid)
        result = parse_good_payload(out)
        if not result.is_valid or result.warning_count:
            raise ValueError("战绩数据未通过 GOOD 校验")
    except (TypeError, AttributeError, KeyError, IndexError, OverflowError, OSError):
        raise ValueError("战绩字段缺失或映射未收录") from None
    return out
