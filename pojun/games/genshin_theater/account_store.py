"""Genshin Imaginarium Theater multi-account store compatibility & delegation layer.

Generic SQLite persistence, `(game_id, uid)` isolation, atomic local config I/O,
and corrupt DB/file quarantine live in `pojun.core.storage`.

This module keeps only Genshin-specific domain logic:
- `AccountStore` (delegates to `GameAccountStore` with `game_id="genshin_theater"`)
- `AccountProfile` / `LiveTheaterProgress` domain dataclasses (`RosterCharacter` mapping)
- `GENSHIN_UID_RECT_1080P` & `extract_uid_from_frame`
- `sync_from_good_json`, `build_full_prefix_context`, `export_account_good`
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from ...core.storage import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_DB_PATH,
    REPO_ROOT,
    GameAccountStore,
    StoredAccountProfile,
    atomic_write_text as _atomic_write_text,
    compute_roster_hash,
    infer_investment_tier,
    isolate_corrupt_file as _isolate_corrupt_file,
    load_local_config,
    save_local_api_key,
    utc_now as _utc_now,
)
from .theater_decision import RosterCharacter, TheaterRunState

GENSHIN_THEATER_GAME_ID = "genshin_theater"

# Canonical 1920x1080 bottom-right Genshin UID watermark box (0.80..0.996 x 0.94..0.997, scales cleanly to 1440p/4K)
GENSHIN_UID_RECT_1080P = (1536, 1015, 376, 62)

_UID_RE = re.compile(r"^\d{6,12}$")

logger = logging.getLogger(__name__)


def _infer_ascension_from_level(level: int) -> int:
    """Map a character level (1..100) to a valid GOOD ascension stage (0..6)."""
    if level <= 20:
        return 0
    if level <= 40:
        return 1
    if level <= 50:
        return 2
    if level <= 60:
        return 3
    if level <= 70:
        return 4
    if level <= 80:
        return 5
    return 6


def extract_uid_from_frame(
    rgb_image: Image.Image,
    ocr_fn: Callable[[Image.Image], str],
) -> str | None:
    """Auto-detect Genshin UID from the bottom-right watermark of a 16:9 game frame."""
    w, h = rgb_image.size
    if w < 640 or h < 360:
        return None
    sx, sy = w / 1920.0, h / 1080.0
    rx, ry, rw, rh = GENSHIN_UID_RECT_1080P
    box = (
        max(0, int(round(rx * sx))),
        max(0, int(round(ry * sy))),
        min(w, int(round((rx + rw) * sx))),
        min(h, int(round((ry + rh) * sy))),
    )
    crop = rgb_image.crop(box)
    text = (ocr_fn(crop) or "").strip()
    m = re.search(r"(\d{9,10})", text)
    return m.group(1) if m else None


@dataclass
class AccountProfile:
    uid: str
    nickname: str = ""
    server: str = ""
    investment_tier: str = "low"  # "low" | "mid" | "high"
    friend_support_key: str = ""
    friend_support_power: float = 165.0
    roster_hash: str = ""
    last_synced_at: str = ""
    character_count: int = 0
    characters: list[RosterCharacter] = field(default_factory=list)
    game_id: str = GENSHIN_THEATER_GAME_ID


@dataclass
class LiveTheaterProgress:
    uid: str
    season_id: str
    current_act: int = 1
    max_act: int = 10
    fantasia_flowers: int = 160
    vigor_map: dict[str, int] = field(default_factory=dict)
    active_blessings: list[str] = field(default_factory=list)
    mystery_caches: list[str] = field(default_factory=list)
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LiveTheaterProgress":
        def _safe_int(val: Any, default: int) -> int:
            if isinstance(val, bool):
                return default
            try:
                return int(val)
            except (TypeError, ValueError):
                return default

        raw_vigor = data.get("vigor_map")
        vigor_map: dict[str, int] = {}
        if isinstance(raw_vigor, dict):
            for k, v in raw_vigor.items():
                if isinstance(v, bool):
                    continue
                try:
                    vigor_map[str(k)] = max(0, int(v))
                except (TypeError, ValueError):
                    continue

        raw_blessings = data.get("active_blessings")
        raw_caches = data.get("mystery_caches")
        max_act = max(1, _safe_int(data.get("max_act"), 10))
        current_act = max(1, min(max_act, _safe_int(data.get("current_act"), 1)))
        fantasia_flowers = max(0, _safe_int(data.get("fantasia_flowers"), 160))
        return cls(
            uid=str(data.get("uid", "")),
            season_id=str(data.get("season_id", "")),
            current_act=current_act,
            max_act=max_act,
            fantasia_flowers=fantasia_flowers,
            vigor_map=vigor_map,
            active_blessings=[str(x) for x in raw_blessings] if isinstance(raw_blessings, list) else [],
            mystery_caches=[str(x) for x in raw_caches] if isinstance(raw_caches, list) else [],
            updated_at=str(data.get("updated_at", "")),
        )


def _to_account_profile(stored: StoredAccountProfile) -> AccountProfile:
    return AccountProfile(
        uid=stored.uid,
        nickname=stored.nickname,
        server=stored.server,
        investment_tier=stored.investment_tier,
        friend_support_key=stored.friend_support_key,
        friend_support_power=stored.friend_support_power,
        roster_hash=stored.roster_hash,
        last_synced_at=stored.last_synced_at,
        character_count=stored.character_count,
        game_id=stored.game_id,
        characters=[
            RosterCharacter(
                key=c.key,
                level=int(c.level),
                constellation=int(c.constellation),
                vigor=2,
                is_carry=bool(c.is_carry),
                power_score=float(c.power_score),
                element=str(c.element),
                tags=tuple(str(t) for t in c.tags),
            )
            for c in stored.characters
        ],
    )


class AccountStore(GameAccountStore):
    """Genshin Theater SQLite account store delegating persistence to `core.storage.GameAccountStore`."""

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        *,
        game_id: str = GENSHIN_THEATER_GAME_ID,
    ) -> None:
        super().__init__(
            db_path=db_path,
            game_id=game_id,
            legacy_game_id=GENSHIN_THEATER_GAME_ID,
        )

    def list_accounts(  # type: ignore[override]
        self,
        *,
        game_id: str | None = None,
        all_games: bool = False,
    ) -> list[AccountProfile]:
        return [_to_account_profile(p) for p in super().list_accounts(game_id=game_id, all_games=all_games)]

    def get_account(  # type: ignore[override]
        self,
        uid: str,
        *,
        game_id: str | None = None,
        fallback_any_game: bool = False,
    ) -> AccountProfile | None:
        stored = super().get_account(uid, game_id=game_id, fallback_any_game=fallback_any_game)
        return _to_account_profile(stored) if stored is not None else None

    def refresh_account_on_login(
        self,
        *,
        uid: str,
        characters: list[RosterCharacter],
        nickname: str = "",
        server: str = "",
        friend_support_key: str = "",
        friend_support_power: float = 165.0,
        investment_tier: str | None = None,
    ) -> tuple[AccountProfile, bool]:
        """Refresh an account's full character roster on every login.

        Returns `(profile, changed)`.
        """
        stored, changed = self.refresh_account(
            uid=uid,
            characters=characters,
            nickname=nickname,
            server=server,
            friend_support_key=friend_support_key,
            friend_support_power=friend_support_power,
            investment_tier=investment_tier,
        )
        return _to_account_profile(stored), changed

    def sync_from_good_json(
        self,
        *,
        uid: str,
        good_path: str | Path,
        nickname: str = "",
        server: str = "",
        friend_support_key: str = "",
        friend_support_power: float = 165.0,
    ) -> tuple[AccountProfile, bool]:
        state = TheaterRunState.from_good_json(good_path)
        return self.refresh_account_on_login(
            uid=uid,
            characters=state.roster,
            nickname=nickname,
            server=server,
            friend_support_key=friend_support_key,
            friend_support_power=friend_support_power,
        )

    def auto_import_good(self, *, uid: str, good_path=None, friend_support_key: str = "",
                         search_dirs=None, modified_after=0, include_path=False) -> dict[str, Any]:
        """Import only a matching local export. good_path means an explicit user selection."""
        from ...importers.local_good import import_sources, load_source
        from ...importers.inventory_snapshot import source_groups

        messages = {
            "not_found": "未找到本地 GOOD 或角色文件",
            "unbound": "文件没有 UID。将文件放在 data/imports/游戏UID/ 下，或选择文件并指定账号。",
            "uid_mismatch": "文件 UID 与当前账号不一致",
            "invalid": "导出文件无效或未写完，原数据已保留",
            "imported": "已合并本地账号数据",
            "unchanged": "本地账号数据未变化",
        }

        def report(status, counts=None, selected=None):
            result = dict(status=status, changed=status == "imported", message=messages[status],
                          counts=counts or dict(characters=0, weapons=0, artifacts=0))
            if include_path and selected:
                result["selected_path"] = selected
            return result

        uid = str(uid).strip()
        if not re.fullmatch(r"[0-9]{6,12}", uid):
            return report("invalid")
        data = self.db_path.parent
        entries = import_sources(data, good_path, search_dirs)
        fingerprint = (uid, bool(good_path), modified_after, tuple(entries))
        memo = getattr(self, "_auto_good_memo", None)
        if memo and memo[0] == fingerprint:
            return report("unchanged", memo[1], memo[2])
        reason = None
        for group in source_groups(entries):
            if modified_after and group[0][1][0] / 1e9 <= modified_after:
                continue
            try:
                status, candidate, path = load_source(data, group, uid, explicit=bool(good_path))
            except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                status, candidate = "invalid", None
            if not candidate:
                reason = reason or status
                continue
            try:
                source_ns = None if good_path else max(sig[0] for _, sig in group)
                counts, changed = self._merge_auto_good(uid, *candidate, friend_support_key, source_ns,
                    showcase=candidate[0].get("scope") in ("equipped_showcase","equipped_record"))
            except (ValueError, TypeError, AttributeError, KeyError, OverflowError, sqlite3.Error):
                return report("invalid")
            self._auto_good_memo = fingerprint, counts.copy(), path
            return report("imported" if changed else "unchanged", counts, path)
        return report(reason or "not_found")

    def import_selected_good(self, uid, payload, filename="selected.json"):
        """The file picker binds anonymous exports only to the explicitly selected account."""
        from ...importers.local_good import validate_export
        if not _UID_RE.fullmatch(uid):
            raise ValueError("请指定有效的账号 UID")
        raw = json.dumps(payload,ensure_ascii=False).encode("utf8")
        status, candidate = validate_export(Path(filename),payload,uid,raw,explicit=True,data=self.db_path.parent)
        if status=="uid_mismatch":
            raise ValueError("文件 UID 与所选账号不一致")
        if not candidate:
            raise ValueError("GOOD 文件无效或包含试用、助演角色")
        counts,changed = self._merge_auto_good(uid,*candidate,"",
            showcase=candidate[0].get("scope") in ("equipped_showcase","equipped_record"))
        self._auto_good_memo = None
        return counts,changed

    def _merge_auto_good(self, uid, incoming, digest, friend, source_ns=None, *, showcase=False):
        from ...importers.good_importer import SCHEMA_SQL, NameResolver, parse_good_payload, write_import_rows
        from ...importers.local_good import merge_inventory

        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("CREATE TABLE IF NOT EXISTS local_good_sync (uid TEXT PRIMARY KEY, digest TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS local_good_freshness (uid TEXT PRIMARY KEY, seen_ns INTEGER NOT NULL)")
            conn.execute("BEGIN IMMEDIATE")
            # A scan can reuse an older content-addressed file (gear A → B → A).
            # Rank that explicit confirmation by scan time. A removed or incomplete
            # newer export must never cause automatic rollback to older gear.
            now = time.time_ns()
            seen = conn.execute("SELECT seen_ns FROM local_good_freshness WHERE uid=?", (uid,)).fetchone()
            if showcase and self.get_active_uid() != uid:
                raise ValueError("当前游戏账号已变更")
            partial_key = f"showcase.digest:{uid}"
            stale = source_ns is not None and seen and source_ns < seen[0]
            if not stale and not showcase:
                conn.execute("INSERT OR REPLACE INTO local_good_freshness(uid,seen_ns) VALUES(?,?)",
                             (uid, now if source_ns is None else min(now, source_ns)))
            known = (conn.execute("SELECT 1 FROM app_state WHERE k=? AND v=?", (partial_key, digest))
                     if showcase else conn.execute("SELECT 1 FROM local_good_sync WHERE uid=? AND digest=?", (uid, digest)))
            if stale or known.fetchone():
                return {k: conn.execute(f"SELECT COUNT(*) FROM {k} WHERE uid=?", (uid,)).fetchone()[0]
                        for k in ("characters", "weapons", "artifacts")}, False

            prev = self.get_account(uid) or AccountProfile(uid=uid)
            base = self.export_account_good(uid, _allow_missing=True)
            # Preserve existing localized names even without a translation file.
            def names(columns, table):
                return {row[0]: dict(zh=row[1], en=row[2]) for row in conn.execute(
                    f"SELECT {columns} FROM {table} WHERE uid=?", (uid,))}

            resolver = NameResolver(
                characters=names("char_key,name_zh,name_en", "characters"),
                weapons=names("weapon_key,name_zh,name_en", "weapons"),
                artifacts=names("set_key,set_name_zh,set_name_en", "artifacts"))
            for row in incoming.get("characters") or []:
                row["key"] = resolver.resolve("characters", row["key"].strip())[0]
                row.setdefault("ascension", _infer_ascension_from_level(int(row["level"])))
            for item in (incoming.get("weapons") or []) + (incoming.get("artifacts") or []):
                if item.get("location"):
                    item["location"] = resolver.resolve("characters", str(item["location"]).strip())[0]
            if showcase and (seen or not self.get_state(partial_key)):
                # A partial account view cannot unequip items from a full export.
                for group in ("weapons", "artifacts"):
                    occupied = {(x.get("location"), x.get("slotKey")) for x in base[group]}
                    incoming[group] = [x for x in incoming.get(group, [])
                                       if x.get("location") and (x["location"], x.get("slotKey")) not in occupied]
            merged = merge_inventory(base, incoming)
            merged["source"] = str(incoming.get("source") or "local-import")
            parsed = parse_good_payload(merged, resolver=resolver)
            if not parsed.is_valid:
                raise ValueError("合并后的装备记录未通过校验，原数据已保留")
            write_import_rows(conn, parsed, uid)
            # Keep profile and inventory in the same SQLite transaction; never
            # change the active user if a background import finishes after logout.
            roster = {c.key: c for c in prev.characters if "trial_opening" not in c.tags}
            weapons = {w.location_key: w.level for w in parsed.weapons if w.location_key}
            artifacts = {}
            for item in parsed.artifacts:
                if item.location_key and item.level >= 16:
                    artifacts[item.location_key] = artifacts.get(item.location_key, 0) + 1
            for c in parsed.characters:
                if c.level < 70:
                    continue
                old = roster.get(c.key)
                score = (c.level * .6 + (c.talent_auto + c.talent_skill + c.talent_burst) * 2
                         + weapons.get(c.key, 0) * .3 + artifacts.get(c.key, 0) * 6 + c.constellation * 4)
                roster[c.key] = RosterCharacter(
                    key=c.key, level=c.level, constellation=c.constellation, vigor=2,
                    power_score=round(score, 1), is_carry=bool(old and old.is_carry),
                    element=c.element or (old.element if old else ""), tags=old.tags if old else ())
            chars = list(roster.values())
            tier = infer_investment_tier(chars)
            friend = friend or prev.friend_support_key
            roster_hash = compute_roster_hash(chars, friend_support_key=friend, investment_tier=tier)
            conn.execute("""INSERT INTO accounts(game_id,uid,nickname,server,investment_tier,friend_support_key,
                            friend_support_power,roster_hash,last_synced_at) VALUES(?,?,?,?,?,?,?,?,?)
                            ON CONFLICT(game_id,uid) DO UPDATE SET investment_tier=excluded.investment_tier,
                            friend_support_key=excluded.friend_support_key, roster_hash=excluded.roster_hash,
                            last_synced_at=excluded.last_synced_at""",
                         (self.game_id, uid, prev.nickname, prev.server, tier, friend,
                          prev.friend_support_power, roster_hash, _utc_now()))
            conn.execute("DELETE FROM account_characters WHERE game_id=? AND uid=?", (self.game_id, uid))
            conn.executemany("""INSERT INTO account_characters(game_id,uid,char_key,level,constellation,
                                is_carry,power_score,element,tags_json) VALUES(?,?,?,?,?,?,?,?,?)""",
                             [(self.game_id, uid, c.key, c.level, c.constellation, int(c.is_carry),
                               c.power_score, c.element, json.dumps(c.tags, ensure_ascii=False)) for c in chars])
            if showcase:
                conn.execute("INSERT OR REPLACE INTO app_state(k,v) VALUES(?,?)", (partial_key, digest))
            else:
                conn.execute("DELETE FROM app_state WHERE k=?", (partial_key,))
                conn.execute("INSERT OR REPLACE INTO local_good_sync(uid,digest) VALUES(?,?)", (uid, digest))
            return {k: len(merged[k]) for k in ("characters", "weapons", "artifacts")}, True

    def save_live_progress(self, progress: LiveTheaterProgress) -> None:
        progress.updated_at = self.save_live_state_json(
            uid=progress.uid,
            season_id=progress.season_id,
            state_json=json.dumps(progress.to_dict(), ensure_ascii=False),
        )

    def get_live_progress(self, *, uid: str, season_id: str) -> LiveTheaterProgress | None:
        raw_json = self.get_live_state_json(uid=uid, season_id=season_id)
        if not raw_json:
            return None
        try:
            payload = json.loads(raw_json)
            if not isinstance(payload, dict):
                raise json.JSONDecodeError("state_json root is not an object", "", 0)
        except (json.JSONDecodeError, TypeError):
            logger.warning(
                "Invalid live_run_state JSON for game_id=%s uid=%s season_id=%s; ignoring corrupt row",
                self.game_id,
                uid,
                season_id,
            )
            return None
        return LiveTheaterProgress.from_dict(payload)

    def build_full_prefix_context(
        self,
        *,
        uid: str,
        season_id: str,
        season_elements: list[str],
        boss_summaries: list[dict[str, Any]],
        blessing_summaries: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Build the COMPLETE, UNTRUNCATED structured account & season prefix for DeepSeek KV caching."""
        prof = self.get_account(uid)
        if not prof:
            raise KeyError(f"Unknown account UID: {uid!r}")
        full_roster = [
            {
                "key": c.key,
                "lv": c.level,
                "constellation": c.constellation,
                "element": c.element,
                "power_score": round(c.power_score, 1),
                "is_carry": c.is_carry,
                "tags": list(c.tags),
            }
            for c in prof.characters
        ]
        return {
            "account": {
                "uid": prof.uid,
                "investment_tier": prof.investment_tier,
                "friend_support": prof.friend_support_key or None,
                "friend_support_power": prof.friend_support_power if prof.friend_support_key else None,
                "roster_hash": prof.roster_hash,
                "roster_count": len(full_roster),
                "characters": full_roster,
            },
            "season": {
                "season_id": season_id,
                "elements": season_elements,
                "fixed_bosses": boss_summaries,
                "blessings": blessing_summaries or [],
            },
        }

    def export_account_good(self, uid: str, *, version: int = 3, _allow_missing=False) -> dict[str, Any]:
        """Read-only native export of an account as a standard GOOD JSON (v2/v3) dict.

        Never includes API keys, local config, or internal account metadata.
        Raises ValueError for invalid UID/version and KeyError when the UID does not exist.
        """
        if not isinstance(uid, str):
            raise ValueError(f"Invalid UID: {uid!r} (expected 6-12 digits)")
        uid_clean = uid.strip()
        if not _UID_RE.fullmatch(uid_clean):
            raise ValueError(f"Invalid UID: {uid!r} (expected 6-12 digits)")
        if version not in (2, 3):
            raise ValueError(f"Unsupported GOOD version: {version!r} (expected 2 or 3)")

        prof = self.get_account(uid_clean)
        if prof is None and _allow_missing:
            prof = AccountProfile(uid=uid_clean)
        if prof is None:
            raise KeyError(f"Unknown account UID: {uid_clean!r}")

        detailed_chars: dict[str, sqlite3.Row] = {}
        exported_weapons: list[dict[str, Any]] = []
        exported_artifacts: list[dict[str, Any]] = []

        with self.connect() as conn:
            tables = {
                str(r[0])
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            has_inventory = "account_meta" in tables and conn.execute(
                "SELECT 1 FROM account_meta WHERE uid=?", (uid_clean,)
            ).fetchone() is not None
            if "characters" in tables:
                for row in conn.execute(
                    "SELECT char_key, level, constellation, ascension, "
                    "talent_auto, talent_skill, talent_burst, element "
                    "FROM characters WHERE uid=? ORDER BY char_key ASC",
                    (uid_clean,),
                ).fetchall():
                    detailed_chars[str(row["char_key"])] = row

            if "weapons" in tables:
                for row in conn.execute(
                    "SELECT weapon_key, level, ascension, refinement, location_key, is_locked, source_id "
                    "FROM weapons WHERE uid=? ORDER BY item_idx ASC",
                    (uid_clean,),
                ).fetchall():
                    w_obj: dict[str, Any] = {
                        "key": str(row["weapon_key"]),
                        "level": int(row["level"]),
                        "ascension": int(row["ascension"]),
                        "refinement": int(row["refinement"]),
                        "location": str(row["location_key"] or ""),
                        "lock": bool(row["is_locked"]),
                    }
                    if row["source_id"] is not None:
                        w_obj["id"] = str(row["source_id"])
                    exported_weapons.append(w_obj)

            if "artifacts" in tables:
                for row in conn.execute(
                    "SELECT set_key, slot_key, level, rarity, main_stat_key, location_key, "
                    "is_locked, substats_json, total_rolls, astral_mark, elixir_crafted, source_id "
                    "FROM artifacts WHERE uid=? ORDER BY item_idx ASC",
                    (uid_clean,),
                ).fetchall():
                    try:
                        raw_subs = json.loads(row["substats_json"] or "[]")
                        if not isinstance(raw_subs, list):
                            raw_subs = []
                    except (json.JSONDecodeError, TypeError):
                        raw_subs = []

                    active_subs: list[dict[str, Any]] = []
                    unactivated_subs: list[dict[str, Any]] = []
                    for sub in raw_subs:
                        if not isinstance(sub, dict) or not sub.get("key"):
                            continue
                        s_entry: dict[str, Any] = {
                            "key": str(sub["key"]),
                            "value": float(sub.get("value", 0.0)),
                        }
                        if version >= 3 and sub.get("initialValue") is not None:
                            s_entry["initialValue"] = float(sub["initialValue"])
                        if sub.get("unactivated"):
                            if version >= 3:
                                unactivated_subs.append(s_entry)
                        else:
                            active_subs.append(s_entry)

                    a_obj: dict[str, Any] = {
                        "setKey": str(row["set_key"]),
                        "slotKey": str(row["slot_key"]),
                        "level": int(row["level"]),
                        "rarity": int(row["rarity"]),
                        "mainStatKey": str(row["main_stat_key"]),
                        "location": str(row["location_key"] or ""),
                        "lock": bool(row["is_locked"]),
                        "substats": active_subs,
                    }
                    if version >= 3:
                        if unactivated_subs:
                            a_obj["unactivatedSubstats"] = unactivated_subs
                        if row["total_rolls"] is not None:
                            a_obj["totalRolls"] = int(row["total_rolls"])
                        if row["astral_mark"]:
                            a_obj["astralMark"] = True
                        if row["elixir_crafted"]:
                            a_obj["elixirCrafted"] = True
                    if row["source_id"] is not None:
                        a_obj["id"] = str(row["source_id"])
                    exported_artifacts.append(a_obj)

        exported_chars: list[dict[str, Any]] = []
        # The planning roster filters out levels below 70 and can contain trial
        # characters. The GOOD detail table is the inventory source of truth.
        rows = list(detailed_chars) if has_inventory or detailed_chars else [
            c.key for c in prof.characters if "trial_opening" not in c.tags
        ]
        by_key = {c.key: c for c in prof.characters}
        for key in rows:
            detail = detailed_chars.get(key)
            if detail is not None:
                level = int(detail["level"])
                constellation = int(detail["constellation"])
                ascension = max(0, min(6, int(detail["ascension"])))
                talent = {
                    "auto": max(1, min(15, int(detail["talent_auto"]))),
                    "skill": max(1, min(15, int(detail["talent_skill"]))),
                    "burst": max(1, min(15, int(detail["talent_burst"]))),
                }
                element = str(detail["element"] or "").strip()
            else:
                c = by_key[key]
                level = max(1, min(100, int(c.level)))
                constellation = max(0, min(6, int(c.constellation)))
                ascension = _infer_ascension_from_level(level)
                talent = {"auto": 1, "skill": 1, "burst": 1}
                element = str(c.element or "").strip()

            ch_obj: dict[str, Any] = {
                "key": str(key),
                "level": level,
                "constellation": constellation,
                "ascension": ascension,
                "talent": talent,
            }
            if element:
                ch_obj["element"] = element
            exported_chars.append(ch_obj)

        return {
            "format": "GOOD",
            "version": version,
            "source": "Pojun-Genshin-Assistant",
            "characters": exported_chars,
            "weapons": exported_weapons,
            "artifacts": exported_artifacts,
        }


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_DB_PATH",
    "GENSHIN_THEATER_GAME_ID",
    "GENSHIN_UID_RECT_1080P",
    "REPO_ROOT",
    "AccountProfile",
    "AccountStore",
    "GameAccountStore",
    "LiveTheaterProgress",
    "_atomic_write_text",
    "_isolate_corrupt_file",
    "_utc_now",
    "compute_roster_hash",
    "extract_uid_from_frame",
    "infer_investment_tier",
    "load_local_config",
    "save_local_api_key",
]
