"""Unified read-only roster snapshot helper for downstream decision engines (e.g. DeepSeek).

Combines `accounts`/`account_characters` (written by AccountStore) with optional
detailed `account_meta`/`characters`/`weapons`/`artifacts` tables (written by
`good_importer` / `RosterService`), strictly read-only, to answer:
- Which characters the active account OWNS (with level, constellation, talents, power_score).
- Which candidate characters the account does NOT own (to prevent recommending unowned units).
- Which season special guests are owned vs unowned.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core.storage import DEFAULT_DB_PATH, GameAccountStore
from .good_importer import NameResolver


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def _norm_key(value: str) -> str:
    return "".join(ch for ch in str(value or "").strip().lower() if ch.isalnum())


def query_account_roster_snapshot(
    *,
    db_path: str | Path = DEFAULT_DB_PATH,
    uid: str | None = None,
    game_id: str | None = None,
    candidate_characters: Sequence[str] = (),
    special_guests: Sequence[str] = (),
    opening_characters: Sequence[str] = (),
    resolver: NameResolver | None = None,
) -> dict[str, Any]:
    """Return a structured read-only snapshot of owned / unowned / investment / special guest characters."""
    db_file = Path(db_path)
    store = GameAccountStore(db_file, game_id=game_id) if game_id is not None else GameAccountStore(db_file)
    target_uid = (uid or "").strip() or (store.get_active_uid(game_id=game_id) or "")
    if not target_uid:
        accounts = store.list_accounts(game_id=game_id, all_games=(game_id is None))
        if accounts:
            target_uid = accounts[0].uid

    if not target_uid:
        return {
            "has_account": False,
            "uid": "",
            "import_source": "",
            "owned_count": 0,
            "owned": [],
            "owned_keys": [],
            "unowned_candidates": list(candidate_characters),
            "special_guests": {
                "owned": [],
                "unowned": list(special_guests),
            },
            "opening_characters": list(opening_characters),
            "weapons_count": 0,
            "artifacts_count": 0,
        }

    owned_map: dict[str, dict[str, Any]] = {}
    alias_to_key: dict[str, str] = {}
    import_source = ""
    updated_at = ""
    weapons_count = 0
    artifacts_count = 0

    def _register_alias(label: str, canonical: str) -> None:
        nk = _norm_key(label)
        if nk:
            alias_to_key[nk] = canonical

    # 1) Read GameAccountStore primary tables (`accounts` / `account_characters`)
    prof = store.get_account(
        target_uid,
        game_id=game_id,
        fallback_any_game=(game_id is None),
    )
    if prof is not None:
        updated_at = prof.last_synced_at
        for ch in prof.characters:
            entry = {
                "key": ch.key,
                "name_zh": ch.key,
                "name_en": ch.key,
                "level": int(ch.level),
                "constellation": int(ch.constellation),
                "element": str(ch.element or ""),
                "power_score": round(float(ch.power_score), 1),
                "is_carry": bool(ch.is_carry),
                "talents": None,
            }
            if resolver is not None:
                ck, zh, en, _ = resolver.resolve("characters", ch.key)
                entry["name_zh"] = zh or ch.key
                entry["name_en"] = en or ck
                _register_alias(zh, ch.key)
                _register_alias(en, ch.key)
            owned_map[ch.key] = entry
            _register_alias(ch.key, ch.key)

    # 2) Enrich with detailed `good_importer` / `RosterService` tables if present
    if db_file.exists():
        conn = sqlite3.connect(str(db_file), timeout=5.0)
        try:
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.row_factory = sqlite3.Row
            if _table_exists(conn, "account_meta"):
                meta = conn.execute(
                    "SELECT good_version, import_source, updated_at FROM account_meta WHERE uid=?",
                    (target_uid,),
                ).fetchone()
                if meta is not None:
                    import_source = str(meta["import_source"] or "")
                    if not updated_at:
                        updated_at = str(meta["updated_at"] or "")
            if _table_exists(conn, "characters"):
                rows = conn.execute(
                    "SELECT char_key, name_zh, name_en, level, constellation, ascension, "
                    "talent_auto, talent_skill, talent_burst, element "
                    "FROM characters WHERE uid=?",
                    (target_uid,),
                ).fetchall()
                for r in rows:
                    ckey = str(r["char_key"])
                    existing = owned_map.get(ckey)
                    name_zh = str(r["name_zh"] or ckey)
                    name_en = str(r["name_en"] or ckey)
                    talents = {
                        "auto": int(r["talent_auto"]),
                        "skill": int(r["talent_skill"]),
                        "burst": int(r["talent_burst"]),
                    }
                    if existing is None:
                        owned_map[ckey] = {
                            "key": ckey,
                            "name_zh": name_zh,
                            "name_en": name_en,
                            "level": int(r["level"]),
                            "constellation": int(r["constellation"]),
                            "element": str(r["element"] or ""),
                            "power_score": 0.0,
                            "is_carry": False,
                            "talents": talents,
                        }
                    else:
                        existing["name_zh"] = name_zh
                        existing["name_en"] = name_en
                        existing["level"] = max(int(existing["level"]), int(r["level"]))
                        existing["constellation"] = int(r["constellation"])
                        if not existing["element"] and r["element"]:
                            existing["element"] = str(r["element"])
                        existing["talents"] = talents
                    _register_alias(ckey, ckey)
                    _register_alias(name_zh, ckey)
                    _register_alias(name_en, ckey)
            if _table_exists(conn, "weapons"):
                weapons_count = int(
                    conn.execute("SELECT COUNT(*) FROM weapons WHERE uid=?", (target_uid,)).fetchone()[0]
                )
            if _table_exists(conn, "artifacts"):
                artifacts_count = int(
                    conn.execute("SELECT COUNT(*) FROM artifacts WHERE uid=?", (target_uid,)).fetchone()[0]
                )
        finally:
            conn.close()

    def _resolve_owned(name: str) -> str | None:
        nk = _norm_key(name)
        if nk in alias_to_key:
            return alias_to_key[nk]
        if resolver is not None:
            ck, zh, en, matched = resolver.resolve("characters", name)
            if matched:
                for cand in (ck, zh, en):
                    cn = _norm_key(cand)
                    if cn in alias_to_key:
                        return alias_to_key[cn]
        return None

    owned_list = sorted(
        owned_map.values(),
        key=lambda item: (float(item.get("power_score", 0.0)), int(item.get("level", 0)), int(item.get("constellation", 0))),
        reverse=True,
    )

    unowned_candidates = [c for c in candidate_characters if _resolve_owned(c) is None]
    guests_owned: list[str] = []
    guests_unowned: list[str] = []
    for g in special_guests:
        if _resolve_owned(g) is not None:
            guests_owned.append(g)
        else:
            guests_unowned.append(g)

    return {
        "has_account": (prof is not None) or bool(owned_map),
        "uid": target_uid,
        "import_source": import_source or ("account_store" if prof is not None else ""),
        "updated_at": updated_at,
        "owned_count": len(owned_list),
        "owned": owned_list,
        "owned_keys": [item["key"] for item in owned_list],
        "unowned_candidates": unowned_candidates,
        "special_guests": {
            "owned": guests_owned,
            "unowned": guests_unowned,
        },
        "opening_characters": list(opening_characters),
        "weapons_count": weapons_count,
        "artifacts_count": artifacts_count,
    }


def is_character_owned(
    character_name_or_key: str,
    snapshot: Mapping[str, Any],
) -> bool:
    """Fast check whether a character name/GOOD key exists in a roster snapshot."""
    target = _norm_key(character_name_or_key)
    if not target:
        return False
    for item in snapshot.get("owned", ()):
        if target in (
            _norm_key(item.get("key", "")),
            _norm_key(item.get("name_zh", "")),
            _norm_key(item.get("name_en", "")),
        ):
            return True
    return False
