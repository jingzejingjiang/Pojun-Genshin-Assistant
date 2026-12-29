"""Read only equipped GOOD data for a named subset. Never infer a current UID."""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from ...importers.good_importer import (
    MAX_ARTIFACT_LEVEL_BY_RARITY, SUBSTAT_MAX_REASONABLE, VALID_MAIN_STATS_BY_SLOT,
)
from ...importers.local_good import guest_character
from .avatar_catalog import BUILTIN_META_SEED
from .skill_catalog import CATALOG, _normal

_SLOTS = {"flower": "花", "plume": "羽", "sands": "沙", "goblet": "杯", "circlet": "冠"}
_STATS = {
    "hp": "生命", "atk": "攻击", "def": "防御", "hp_": "生命%", "atk_": "攻击%",
    "def_": "防御%", "eleMas": "精通", "enerRech_": "充能%", "critRate_": "暴击%",
    "critDMG_": "暴伤%", "heal_": "治疗%", "physical_dmg_": "物伤%",
    "anemo_dmg_": "风伤%", "geo_dmg_": "岩伤%", "electro_dmg_": "雷伤%",
    "hydro_dmg_": "水伤%", "pyro_dmg_": "火伤%", "cryo_dmg_": "冰伤%", "dendro_dmg_": "草伤%",
}


@lru_cache(maxsize=1)
def _aliases(path: Path, modified_ns: int) -> dict[str, str]:
    catalog = json.loads(path.read_text(encoding="utf-8"))["skills"]
    names = {}
    for key, spec in catalog.items():
        for alias in (key, spec["name"], *spec.get("aliases", ())):
            names[_normal(alias)] = spec["name"]
    for spec in BUILTIN_META_SEED:
        for alias in (spec["nameEn"], *spec["alias"]):
            names.setdefault(_normal(alias), spec["name"])
    return names


def _item_name(zh: str, key: str) -> str | None:
    # Only a localized item label or a canonical GOOD token, never IDs or free text.
    for value in (zh, key):
        if isinstance(value, str) and re.fullmatch(r"[\u3400-\u9fff·「」]{1,30}", value):
            return value
    if isinstance(key, str) and re.fullmatch(r"[A-Za-z][A-Za-z_]{0,69}", key):
        return key
    return None


@lru_cache(maxsize=256)
def _substats(raw: str, main: str) -> tuple | None:
    """Content-keyed cache. No UID, location, or mutable result survives a read."""
    if not isinstance(raw, str) or len(raw) > 2048:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, list) or len(data) > 4:
        return None
    active = {}
    for sub in data:
        if not isinstance(sub, dict):
            return None
        if sub.get("unactivated"):
            continue
        key, value = sub.get("key"), sub.get("value")
        if (not isinstance(key, str) or key == main or key in active or
                type(value) not in (int, float) or not 0 <= value <= SUBSTAT_MAX_REASONABLE.get(key, -1)):
            return None
        active[key] = value
    return tuple(active.items())


def _artifacts(items: list) -> dict:
    counts = Counter(row["slot_key"] for row in items)
    sets, stats = Counter(), Counter()
    mains = {}
    complete = True
    for row in items:
        slot, main = row["slot_key"], row["main_stat_key"]
        rarity, level = row["rarity"], row["level"]
        if (counts[slot] != 1 or main not in VALID_MAIN_STATS_BY_SLOT.get(slot, ()) or
                not 0 <= level <= MAX_ARTIFACT_LEVEL_BY_RARITY.get(rarity, -1)):
            complete = False
            continue
        label = _item_name(row["set_name_zh"], row["set_key"])
        if label:
            sets[label] += 1
        mains[slot] = f"{_STATS[main]}({rarity}★+{level})"
        subs = _substats(row["substats_json"], main)
        if subs is None:
            complete = False
        else:
            stats.update(dict(subs))
    result = {}
    if sets:
        result["套装"] = dict(sorted(sets.items()))
    if mains:
        result["主词条"] = {label: mains[slot] for slot, label in _SLOTS.items() if slot in mains}
    if complete and stats:
        result["副词条合计"] = {label: round(stats[key], 2) for key, label in _STATS.items() if stats[key]}
    return result


def _read(conn, uid, wanted, lookup, simulation=None):
    meta = conn.execute("SELECT import_source='local-characters' FROM account_meta WHERE uid=?", (uid,)).fetchone()
    if not meta:
        return {}
    excluded = set()
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_characters'").fetchone():
        for key, tags in conn.execute(
                "SELECT char_key,tags_json FROM account_characters WHERE uid=? AND game_id='genshin_theater'", (uid,)):
            if guest_character({"tags": json.loads(tags)}):
                excluded.add(lookup.get(_normal(key)))

    def identify(*keys):
        matches = {lookup[_normal(key)] for key in keys if key and _normal(key) in lookup}
        return matches.pop() if len(matches) == 1 else None

    builds, duplicates, stages = {}, set(), {}
    for row in conn.execute(
            """SELECT char_key,name_zh,name_en,level,ascension,constellation,talent_auto,talent_skill,talent_burst
               FROM characters WHERE uid=?""", (uid,)):
        name = identify(row["char_key"], row["name_zh"], row["name_en"])
        if name not in wanted or name in excluded:
            continue
        if name in builds:
            duplicates.add(name)
            continue
        stages[name] = row["ascension"]
        build = builds[name] = {"等级": row["level"]}
        # The roster-only importer defaults missing fields to C0 and 1/1/1.
        if row["constellation"] or not meta[0]:
            build["命座"] = row["constellation"]
        talent = [row["talent_auto"], row["talent_skill"], row["talent_burst"]]
        if talent != [1, 1, 1]:
            build["天赋A/E/Q"] = talent
    for name in duplicates:
        builds.pop(name)
    if not builds:
        return {}

    def equipped(query):
        groups = defaultdict(list)
        for row in conn.execute(query, (uid,)):
            name = identify(row["location_key"], row["location_name_zh"])
            if name in builds:
                groups[name].append(row)
        return groups

    weapons = equipped("""SELECT location_key,location_name_zh,weapon_key,name_zh,level,ascension,refinement
                           FROM weapons WHERE uid=? AND location_key<>''""")
    artifacts = equipped("""SELECT location_key,location_name_zh,set_key,set_name_zh,slot_key,main_stat_key,
                           rarity,level,substats_json FROM artifacts WHERE uid=? AND location_key<>''""")
    for name, build in builds.items():
        if len(weapons[name]) == 1:
            row = weapons[name][0]
            label = _item_name(row["name_zh"], row["weapon_key"])
            if label:
                build["武器"] = {"名称": label, "等级": row["level"], "精炼": row["refinement"]}
        build.update(_artifacts(artifacts[name]))
        # Local-only simulation inputs from the same transaction as the online
        # summary. Never put identifiers, unassigned inventory or a UID here.
        if simulation is not None and len(weapons[name]) == 1 and len(artifacts[name]) == 5:
            weapon = weapons[name][0]
            pieces = artifacts[name]
            if (set(p["slot_key"] for p in pieces) == set(_SLOTS)
                    and len(build.get("主词条", {})) == 5 and "天赋A/E/Q" in build
                    and all(_substats(p["substats_json"],p["main_stat_key"]) is not None for p in pieces)):
                simulation[name] = dict(
                    level=build["等级"], ascension=stages[name], constellation=build.get("命座"),
                    talent=build["天赋A/E/Q"], weapon=weapon["weapon_key"],
                    weapon_level=weapon["level"], weapon_ascension=weapon["ascension"],
                    refinement=weapon["refinement"],
                    pieces=sorted((p["slot_key"],p["set_key"],p["main_stat_key"],p["rarity"],p["level"],
                                   _substats(p["substats_json"],p["main_stat_key"])) for p in pieces))
    return {name: builds[name] for name in wanted if name in builds}


def build_context(store, uid, names, *, simulation=None) -> dict[str, dict]:
    """Snapshot for the caller's confirmed owned names. Omit visible trials before calling.

    Every read uses a fresh read-only transaction, including after a WAL import.
    Only public name aliases and parsed stat values are cached by content.
    """
    if (not isinstance(uid, str) or not re.fullmatch(r"[0-9]{6,12}", uid.strip())
            or not names or isinstance(names, str) or getattr(store, "game_id", None) != "genshin_theater"):
        return {}
    try:
        lookup = _aliases(CATALOG, CATALOG.stat().st_mtime_ns)
        wanted = dict.fromkeys(lookup[_normal(n)] for n in names if isinstance(n, str) and _normal(n) in lookup)
        if not wanted:
            return {}
        uri = Path(store.db_path).resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            return _read(conn, uid.strip(), wanted, lookup, simulation)
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return {}
