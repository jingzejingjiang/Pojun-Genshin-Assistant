"""Game-agnostic multi-account SQLite storage & local config utilities.

Design principles:
1. Zero game-specific coupling: no game names, EXE names, character lists, or UI constants.
2. Composite `(game_id, uid)` isolation: multiple game plugins (e.g. Genshin modes or
   other games) can share a single SQLite database without colliding on UIDs.
3. Seamless schema migration: automatically upgrades legacy pre-`game_id` SQLite databases
   in place inside a transaction while preserving all existing rows.
4. Atomic local config writes & corrupt file/DB quarantine instead of silent crashes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Protocol, Sequence

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = REPO_ROOT / "data" / "accounts.db"
DEFAULT_CONFIG_PATH = REPO_ROOT / "data" / "config.json"
DEFAULT_GAME_ID = "default"


class CharacterLike(Protocol):
    key: str
    level: int
    constellation: int
    is_carry: bool
    power_score: float
    element: str
    tags: tuple[str, ...]


@dataclass
class StoredCharacter:
    """Game-agnostic character record stored in `account_characters`."""

    key: str
    level: int = 80
    constellation: int = 0
    is_carry: bool = False
    power_score: float = 0.0
    element: str = ""
    tags: tuple[str, ...] = ()


@dataclass
class StoredAccountProfile:
    """Game-agnostic account profile scoped by `(game_id, uid)`."""

    uid: str
    game_id: str = DEFAULT_GAME_ID
    nickname: str = ""
    server: str = ""
    investment_tier: str = "low"
    friend_support_key: str = ""
    friend_support_power: float = 165.0
    roster_hash: str = ""
    last_synced_at: str = ""
    character_count: int = 0
    characters: list[StoredCharacter] = field(default_factory=list)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """Atomically write text using a same-directory temp file + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(str(tmp_path), str(path))
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def isolate_corrupt_file(path: Path, reason: str) -> Path | None:
    """Quarantine a corrupt file as `<name>.corrupt.<timestamp>` without deleting it."""
    if not path.exists():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = path.with_name(f"{path.name}.corrupt.{stamp}")
    counter = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.corrupt.{stamp}_{counter}")
        counter += 1
    try:
        os.replace(str(path), str(backup))
        logger.warning("Isolated corrupt file %s -> %s (%s)", path.name, backup.name, reason)
        return backup
    except OSError as exc:
        logger.warning("Failed to isolate corrupt file %s (%s): %s", path.name, reason, exc)
        return None


def load_local_config(config_path: str | Path = DEFAULT_CONFIG_PATH) -> dict[str, str]:
    """Load local settings (API key, optional base_url/model) without touching Git."""
    path = Path(config_path)
    cfg: dict[str, str] = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                cfg = {str(k): str(v) for k, v in raw.items() if v is not None}
            else:
                isolate_corrupt_file(path, "config root is not a JSON object")
        except json.JSONDecodeError as exc:
            isolate_corrupt_file(path, f"JSONDecodeError at line {exc.lineno} col {exc.colno}")
            cfg = {}
        except Exception as exc:
            logger.warning("Failed to read local config %s: %s", path.name, type(exc).__name__)
            cfg = {}
    for env_key in (
        "AI_PROVIDER",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "DEEPSEEK_MODEL",
        "DEEPSEEK_REASONING_EFFORT",
    ):
        val = os.environ.get(env_key, "").strip()
        if val:
            cfg[env_key] = val
    if "AI_PROVIDER" in cfg:
        cfg["AI_PROVIDER"] = cfg["AI_PROVIDER"].strip().lower()
    return cfg


def save_local_api_key(
    api_key: str,
    *,
    base_url: str = "https://api.deepseek.com/v1",
    model: str = "deepseek-chat",
    reasoning_effort: str = "",
    provider: str = "",
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> Path:
    """Persist user's local AI/gateway configuration to gitignored `data/config.json`."""
    path = Path(config_path)
    payload = {
        "DEEPSEEK_API_KEY": api_key.strip(),
        "DEEPSEEK_BASE_URL": base_url.strip(),
        "DEEPSEEK_MODEL": model.strip(),
    }
    if provider.strip():
        payload["AI_PROVIDER"] = provider.strip().lower()
    if reasoning_effort.strip():
        payload["DEEPSEEK_REASONING_EFFORT"] = reasoning_effort.strip()
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def compute_roster_hash(
    characters: Sequence[CharacterLike],
    *,
    friend_support_key: str = "",
    investment_tier: str = "low",
) -> str:
    normalized = sorted(
        (
            c.key,
            c.level,
            c.constellation,
            round(c.power_score, 1),
            c.element,
            tuple(sorted(c.tags)),
        )
        for c in characters
    )
    payload = json.dumps(
        {"tier": investment_tier, "friend": friend_support_key, "chars": normalized},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def infer_investment_tier(characters: Sequence[CharacterLike]) -> str:
    if not characters:
        return "low"
    top_scores = sorted((c.power_score for c in characters), reverse=True)[:8]
    avg_top = sum(top_scores) / len(top_scores)
    if avg_top < 118.0:
        return "low"
    if avg_top < 138.0:
        return "mid"
    return "high"


def _normalize_game_id(game_id: str | None, fallback: str) -> str:
    cleaned = str(game_id if game_id is not None else fallback).strip()
    return cleaned or DEFAULT_GAME_ID


class GameAccountStore:
    """SQLite-backed multi-game, multi-account store isolated by `(game_id, uid)`."""

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        *,
        game_id: str = DEFAULT_GAME_ID,
        legacy_game_id: str | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.game_id = _normalize_game_id(game_id, DEFAULT_GAME_ID)
        self._legacy_game_id = (
            _normalize_game_id(legacy_game_id, self.game_id) if legacy_game_id is not None else None
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._guard_corrupt_db()
        self._init_schema()

    def _guard_corrupt_db(self) -> None:
        """Detect a corrupted SQLite DB via quick_check and quarantine it instead of crashing."""
        if not self.db_path.exists() or self.db_path.stat().st_size == 0:
            return
        corrupt_reason: str | None = None
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=5.0)
            conn.execute("PRAGMA busy_timeout=5000;")
            row = conn.execute("PRAGMA quick_check;").fetchone()
            if not row or str(row[0]).lower() != "ok":
                corrupt_reason = f"quick_check={row[0] if row else 'empty'}"
        except sqlite3.DatabaseError as exc:
            corrupt_reason = f"DatabaseError: {exc}"
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
        if corrupt_reason:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup = self.db_path.with_name(f"{self.db_path.name}.corrupt.{stamp}")
            counter = 1
            while backup.exists():
                backup = self.db_path.with_name(f"{self.db_path.name}.corrupt.{stamp}_{counter}")
                counter += 1
            try:
                os.replace(str(self.db_path), str(backup))
                logger.warning(
                    "Quarantined corrupt SQLite DB %s -> %s (%s)",
                    self.db_path.name,
                    backup.name,
                    corrupt_reason,
                )
            except OSError as exc:
                logger.warning(
                    "Failed to quarantine corrupt SQLite DB %s (%s): %s",
                    self.db_path.name,
                    corrupt_reason,
                    exc,
                )
                return
            for suffix in ("-wal", "-shm"):
                sidecar = self.db_path.with_name(f"{self.db_path.name}{suffix}")
                if sidecar.exists():
                    try:
                        os.replace(str(sidecar), str(backup.with_name(f"{backup.name}{suffix}")))
                    except OSError:
                        pass

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _connect(self) -> Iterator[sqlite3.Connection]:
        return self.connect()

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
        rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        return {str(r[1]) for r in rows}

    def _init_schema(self) -> None:
        migration_gid = self._legacy_game_id or self.game_id
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    game_id TEXT NOT NULL DEFAULT 'default',
                    uid TEXT NOT NULL,
                    nickname TEXT NOT NULL DEFAULT '',
                    server TEXT NOT NULL DEFAULT '',
                    investment_tier TEXT NOT NULL DEFAULT 'low',
                    friend_support_key TEXT NOT NULL DEFAULT '',
                    friend_support_power REAL NOT NULL DEFAULT 165.0,
                    roster_hash TEXT NOT NULL DEFAULT '',
                    last_synced_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (game_id, uid)
                );

                CREATE TABLE IF NOT EXISTS account_characters (
                    game_id TEXT NOT NULL DEFAULT 'default',
                    uid TEXT NOT NULL,
                    char_key TEXT NOT NULL,
                    level INTEGER NOT NULL DEFAULT 80,
                    constellation INTEGER NOT NULL DEFAULT 0,
                    is_carry INTEGER NOT NULL DEFAULT 0,
                    power_score REAL NOT NULL DEFAULT 0.0,
                    element TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    PRIMARY KEY (game_id, uid, char_key),
                    FOREIGN KEY (game_id, uid) REFERENCES accounts(game_id, uid) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS live_run_state (
                    game_id TEXT NOT NULL DEFAULT 'default',
                    uid TEXT NOT NULL,
                    season_id TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (game_id, uid, season_id)
                );

                CREATE TABLE IF NOT EXISTS app_state (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            self._migrate_legacy_tables(conn, migration_gid)

    def _migrate_legacy_tables(self, conn: sqlite3.Connection, migration_gid: str) -> None:
        """Idempotently add `game_id` composite PKs to legacy tables created before v0.6."""
        acct_cols = self._table_columns(conn, "accounts")
        if "game_id" not in acct_cols:
            conn.execute(
                """
                CREATE TABLE accounts__v2 (
                    game_id TEXT NOT NULL DEFAULT 'default',
                    uid TEXT NOT NULL,
                    nickname TEXT NOT NULL DEFAULT '',
                    server TEXT NOT NULL DEFAULT '',
                    investment_tier TEXT NOT NULL DEFAULT 'low',
                    friend_support_key TEXT NOT NULL DEFAULT '',
                    friend_support_power REAL NOT NULL DEFAULT 165.0,
                    roster_hash TEXT NOT NULL DEFAULT '',
                    last_synced_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (game_id, uid)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO accounts__v2(
                    game_id, uid, nickname, server, investment_tier,
                    friend_support_key, friend_support_power, roster_hash, last_synced_at
                )
                SELECT ?, uid, nickname, server, investment_tier,
                       friend_support_key, friend_support_power, roster_hash, last_synced_at
                FROM accounts
                """,
                (migration_gid,),
            )
            conn.execute("DROP TABLE accounts")
            conn.execute("ALTER TABLE accounts__v2 RENAME TO accounts")

        char_cols = self._table_columns(conn, "account_characters")
        if "game_id" not in char_cols:
            conn.execute(
                """
                CREATE TABLE account_characters__v2 (
                    game_id TEXT NOT NULL DEFAULT 'default',
                    uid TEXT NOT NULL,
                    char_key TEXT NOT NULL,
                    level INTEGER NOT NULL DEFAULT 80,
                    constellation INTEGER NOT NULL DEFAULT 0,
                    is_carry INTEGER NOT NULL DEFAULT 0,
                    power_score REAL NOT NULL DEFAULT 0.0,
                    element TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    PRIMARY KEY (game_id, uid, char_key),
                    FOREIGN KEY (game_id, uid) REFERENCES accounts(game_id, uid) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                INSERT INTO account_characters__v2(
                    game_id, uid, char_key, level, constellation, is_carry,
                    power_score, element, tags_json
                )
                SELECT ?, uid, char_key, level, constellation, is_carry,
                       power_score, element, tags_json
                FROM account_characters
                """,
                (migration_gid,),
            )
            conn.execute("DROP TABLE account_characters")
            conn.execute("ALTER TABLE account_characters__v2 RENAME TO account_characters")

        live_cols = self._table_columns(conn, "live_run_state")
        if "game_id" not in live_cols:
            conn.execute(
                """
                CREATE TABLE live_run_state__v2 (
                    game_id TEXT NOT NULL DEFAULT 'default',
                    uid TEXT NOT NULL,
                    season_id TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (game_id, uid, season_id)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO live_run_state__v2(game_id, uid, season_id, state_json, updated_at)
                SELECT ?, uid, season_id, state_json, updated_at
                FROM live_run_state
                """,
                (migration_gid,),
            )
            conn.execute("DROP TABLE live_run_state")
            conn.execute("ALTER TABLE live_run_state__v2 RENAME TO live_run_state")

    def _active_uid_key(self, game_id: str) -> str:
        return f"active_uid:{game_id}"

    def list_tables(self) -> set[str]:
        with self.connect() as conn:
            return {
                str(r[0])
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }

    def list_accounts(
        self,
        *,
        game_id: str | None = None,
        all_games: bool = False,
    ) -> list[StoredAccountProfile]:
        with self.connect() as conn:
            if all_games:
                rows = conn.execute(
                    """
                    SELECT a.*, COUNT(c.char_key) AS character_count
                    FROM accounts a
                    LEFT JOIN account_characters c ON c.game_id = a.game_id AND c.uid = a.uid
                    GROUP BY a.game_id, a.uid
                    ORDER BY a.last_synced_at DESC, a.game_id ASC, a.uid ASC
                    """
                ).fetchall()
            else:
                gid = _normalize_game_id(game_id, self.game_id)
                rows = conn.execute(
                    """
                    SELECT a.*, COUNT(c.char_key) AS character_count
                    FROM accounts a
                    LEFT JOIN account_characters c ON c.game_id = a.game_id AND c.uid = a.uid
                    WHERE a.game_id = ?
                    GROUP BY a.game_id, a.uid
                    ORDER BY a.last_synced_at DESC, a.uid ASC
                    """,
                    (gid,),
                ).fetchall()
        return [
            StoredAccountProfile(
                uid=r["uid"],
                game_id=r["game_id"],
                nickname=r["nickname"],
                server=r["server"],
                investment_tier=r["investment_tier"],
                friend_support_key=r["friend_support_key"],
                friend_support_power=float(r["friend_support_power"]),
                roster_hash=r["roster_hash"],
                last_synced_at=r["last_synced_at"],
                character_count=int(r["character_count"] or 0),
            )
            for r in rows
        ]

    def get_state(self, key: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT v FROM app_state WHERE k=?", (key,)).fetchone()
        return str(row["v"]) if row else None

    def set_state(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO app_state(k, v) VALUES(?, ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (key, value),
            )

    def set_active_uid(self, uid: str, *, game_id: str | None = None) -> None:
        gid = _normalize_game_id(game_id, self.game_id)
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO app_state(k, v) VALUES(?, ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (self._active_uid_key(gid), uid),
            )
            if self._legacy_game_id is not None and gid == self._legacy_game_id:
                conn.execute(
                    "INSERT INTO app_state(k, v) VALUES('active_uid', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                    (uid,),
                )

    def get_active_uid(self, *, game_id: str | None = None) -> str | None:
        gid = _normalize_game_id(game_id, self.game_id)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT v FROM app_state WHERE k=?",
                (self._active_uid_key(gid),),
            ).fetchone()
            if row is not None:
                return str(row["v"])
            if self._legacy_game_id is not None and gid == self._legacy_game_id:
                legacy = conn.execute("SELECT v FROM app_state WHERE k='active_uid'").fetchone()
                if legacy is not None:
                    return str(legacy["v"])
            if game_id is None and self._legacy_game_id is None and gid == DEFAULT_GAME_ID:
                legacy = conn.execute("SELECT v FROM app_state WHERE k='active_uid'").fetchone()
                if legacy is not None:
                    return str(legacy["v"])
        return None

    def get_account(
        self,
        uid: str,
        *,
        game_id: str | None = None,
        fallback_any_game: bool = False,
    ) -> StoredAccountProfile | None:
        gid = _normalize_game_id(game_id, self.game_id)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM accounts WHERE game_id=? AND uid=?",
                (gid, uid),
            ).fetchone()
            resolved_gid = gid
            if not row and fallback_any_game:
                row = conn.execute(
                    "SELECT * FROM accounts WHERE uid=? ORDER BY last_synced_at DESC LIMIT 1",
                    (uid,),
                ).fetchone()
                if row:
                    resolved_gid = str(row["game_id"])
            if not row:
                return None
            char_rows = conn.execute(
                "SELECT * FROM account_characters WHERE game_id=? AND uid=? "
                "ORDER BY power_score DESC, char_key ASC",
                (resolved_gid, uid),
            ).fetchall()
        chars: list[StoredCharacter] = []
        for r in char_rows:
            raw_tags = r["tags_json"] or "[]"
            try:
                parsed_tags = json.loads(raw_tags)
                if not isinstance(parsed_tags, list):
                    parsed_tags = []
            except (json.JSONDecodeError, TypeError):
                logger.warning(
                    "Invalid tags_json for game_id=%s uid=%s char_key=%s; isolating as empty tags",
                    resolved_gid,
                    uid,
                    r["char_key"],
                )
                parsed_tags = []
            chars.append(
                StoredCharacter(
                    key=str(r["char_key"]),
                    level=int(r["level"]),
                    constellation=int(r["constellation"]),
                    is_carry=bool(r["is_carry"]),
                    power_score=float(r["power_score"]),
                    element=str(r["element"]),
                    tags=tuple(str(t) for t in parsed_tags),
                )
            )
        return StoredAccountProfile(
            uid=str(row["uid"]),
            game_id=resolved_gid,
            nickname=str(row["nickname"]),
            server=str(row["server"]),
            investment_tier=str(row["investment_tier"]),
            friend_support_key=str(row["friend_support_key"]),
            friend_support_power=float(row["friend_support_power"]),
            roster_hash=str(row["roster_hash"]),
            last_synced_at=str(row["last_synced_at"]),
            character_count=len(chars),
            characters=chars,
        )

    def refresh_account(
        self,
        *,
        uid: str,
        characters: Sequence[CharacterLike],
        nickname: str = "",
        server: str = "",
        friend_support_key: str = "",
        friend_support_power: float = 165.0,
        investment_tier: str | None = None,
        carry_keys: frozenset[str] = frozenset(),
        game_id: str | None = None,
    ) -> tuple[StoredAccountProfile, bool]:
        """Refresh an account's full character roster scoped to `(game_id, uid)`.

        Returns `(profile, changed)`.
        """
        gid = _normalize_game_id(game_id, self.game_id)
        tier = investment_tier or infer_investment_tier(characters)
        new_hash = compute_roster_hash(
            characters,
            friend_support_key=friend_support_key,
            investment_tier=tier,
        )
        prev = self.get_account(uid, game_id=gid)
        changed = (prev is None) or (prev.roster_hash != new_hash)
        now = utc_now()

        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO accounts(
                    game_id, uid, nickname, server, investment_tier,
                    friend_support_key, friend_support_power, roster_hash, last_synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(game_id, uid) DO UPDATE SET
                    nickname=excluded.nickname,
                    server=excluded.server,
                    investment_tier=excluded.investment_tier,
                    friend_support_key=excluded.friend_support_key,
                    friend_support_power=excluded.friend_support_power,
                    roster_hash=excluded.roster_hash,
                    last_synced_at=excluded.last_synced_at
                """,
                (
                    gid,
                    uid,
                    nickname or (prev.nickname if prev else ""),
                    server or (prev.server if prev else ""),
                    tier,
                    friend_support_key,
                    float(friend_support_power),
                    new_hash,
                    now,
                ),
            )
            if changed:
                conn.execute(
                    "DELETE FROM account_characters WHERE game_id=? AND uid=?",
                    (gid, uid),
                )
                conn.executemany(
                    """
                    INSERT INTO account_characters(
                        game_id, uid, char_key, level, constellation, is_carry,
                        power_score, element, tags_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            gid,
                            uid,
                            c.key,
                            int(c.level),
                            int(c.constellation),
                            1 if (c.is_carry or c.key in carry_keys) else 0,
                            float(c.power_score),
                            str(c.element),
                            json.dumps(list(c.tags), ensure_ascii=False),
                        )
                        for c in characters
                    ],
                )
        self.set_active_uid(uid, game_id=gid)
        prof = self.get_account(uid, game_id=gid)
        assert prof is not None
        return prof, changed

    def save_live_state_json(
        self,
        *,
        uid: str,
        season_id: str,
        state_json: str,
        updated_at: str | None = None,
        game_id: str | None = None,
    ) -> str:
        gid = _normalize_game_id(game_id, self.game_id)
        ts = updated_at or utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO live_run_state(game_id, uid, season_id, state_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(game_id, uid, season_id) DO UPDATE SET
                    state_json=excluded.state_json,
                    updated_at=excluded.updated_at
                """,
                (gid, uid, season_id, state_json, ts),
            )
        return ts

    def get_live_state_json(
        self,
        *,
        uid: str,
        season_id: str,
        game_id: str | None = None,
    ) -> str | None:
        gid = _normalize_game_id(game_id, self.game_id)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT state_json FROM live_run_state WHERE game_id=? AND uid=? AND season_id=?",
                (gid, uid, season_id),
            ).fetchone()
        return str(row["state_json"]) if row else None


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_DB_PATH",
    "DEFAULT_GAME_ID",
    "REPO_ROOT",
    "CharacterLike",
    "GameAccountStore",
    "StoredAccountProfile",
    "StoredCharacter",
    "atomic_write_text",
    "compute_roster_hash",
    "infer_investment_tier",
    "isolate_corrupt_file",
    "load_local_config",
    "save_local_api_key",
    "utc_now",
]
