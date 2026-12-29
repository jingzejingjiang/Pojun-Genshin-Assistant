"""Tests for P0 storage decoupling: core.storage `(game_id, uid)` isolation & importer dependencies."""

from __future__ import annotations

import ast
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from pojun.core.storage import GameAccountStore, StoredCharacter
from pojun.games.genshin_theater.account_store import (
    GENSHIN_THEATER_GAME_ID,
    AccountStore,
    LiveTheaterProgress,
)
from pojun.games.genshin_theater.theater_decision import RosterCharacter
from pojun.importers.irminsul_bridge import IrminsulBridge
from pojun.importers.roster_query import query_account_roster_snapshot

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestP0StorageDecouple(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = self.tmp_dir / "accounts.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_no_reverse_imports_in_core_storage_or_importers(self) -> None:
        """core/storage.py and importers/*.py must never import pojun.games.*."""
        targets = [REPO_ROOT / "pojun" / "core" / "storage.py"]
        targets.extend(sorted((REPO_ROOT / "pojun" / "importers").glob("*.py")))

        offenders: list[str] = []
        for path in targets:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if "games" in alias.name.split("."):
                            offenders.append(f"{path.name}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if "games" in mod.split("."):
                        offenders.append(f"{path.name}: from {mod} import ...")
        self.assertEqual(offenders, [], f"Found forbidden reverse imports: {offenders}")

    def test_game_id_isolation_with_shared_uid(self) -> None:
        """Two games sharing the exact same UID must remain strictly isolated."""
        genshin = AccountStore(self.db_path)
        ww = GameAccountStore(self.db_path, game_id="wuthering_waves_tower")

        genshin.refresh_account_on_login(
            uid="100000001",
            nickname="Traveler",
            characters=[
                RosterCharacter(key="Furina", level=90, constellation=2, element="Hydro", power_score=140.0),
            ],
        )
        ww.refresh_account(
            uid="100000001",
            nickname="Rover",
            characters=[
                StoredCharacter(key="Jinhsi", level=90, constellation=0, element="Spectro", power_score=150.0),
                StoredCharacter(key="Shorekeeper", level=90, constellation=0, element="Spectro", power_score=145.0),
            ],
        )

        g_prof = genshin.get_account("100000001")
        w_prof = ww.get_account("100000001")
        self.assertIsNotNone(g_prof)
        self.assertIsNotNone(w_prof)
        assert g_prof is not None and w_prof is not None
        self.assertEqual(g_prof.game_id, GENSHIN_THEATER_GAME_ID)
        self.assertEqual([c.key for c in g_prof.characters], ["Furina"])
        self.assertEqual(w_prof.game_id, "wuthering_waves_tower")
        self.assertEqual({c.key for c in w_prof.characters}, {"Jinhsi", "Shorekeeper"})

        self.assertEqual(len(genshin.list_accounts()), 1)
        self.assertEqual(len(ww.list_accounts()), 1)
        self.assertEqual(len(ww.list_accounts(all_games=True)), 2)

        # Live state is also isolated by (game_id, uid, season_id)
        genshin.save_live_progress(
            LiveTheaterProgress(uid="100000001", season_id="2026-12", current_act=7)
        )
        ww.save_live_state_json(
            uid="100000001",
            season_id="2026-12",
            state_json=json.dumps({"floor": 4}),
        )
        g_prog = genshin.get_live_progress(uid="100000001", season_id="2026-12")
        self.assertIsNotNone(g_prog)
        assert g_prog is not None
        self.assertEqual(g_prog.current_act, 7)
        self.assertEqual(
            json.loads(ww.get_live_state_json(uid="100000001", season_id="2026-12") or "{}"),
            {"floor": 4},
        )

        # roster_query respects explicit game_id and falls back safely when omitted
        snap_g = query_account_roster_snapshot(
            db_path=self.db_path,
            uid="100000001",
            game_id=GENSHIN_THEATER_GAME_ID,
        )
        snap_w = query_account_roster_snapshot(
            db_path=self.db_path,
            uid="100000001",
            game_id="wuthering_waves_tower",
        )
        self.assertEqual(snap_g["owned_keys"], ["Furina"])
        self.assertEqual(set(snap_w["owned_keys"]), {"Jinhsi", "Shorekeeper"})

    def test_legacy_schema_migration_preserves_rows(self) -> None:
        """A legacy pre-`game_id` SQLite DB migrates cleanly with zero data loss."""
        conn = sqlite3.connect(str(self.db_path))
        conn.executescript(
            """
            CREATE TABLE accounts (
                uid TEXT PRIMARY KEY,
                nickname TEXT NOT NULL DEFAULT '',
                server TEXT NOT NULL DEFAULT '',
                investment_tier TEXT NOT NULL DEFAULT 'low',
                friend_support_key TEXT NOT NULL DEFAULT '',
                friend_support_power REAL NOT NULL DEFAULT 165.0,
                roster_hash TEXT NOT NULL DEFAULT '',
                last_synced_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE account_characters (
                uid TEXT NOT NULL,
                char_key TEXT NOT NULL,
                level INTEGER NOT NULL DEFAULT 80,
                constellation INTEGER NOT NULL DEFAULT 0,
                is_carry INTEGER NOT NULL DEFAULT 0,
                power_score REAL NOT NULL DEFAULT 0.0,
                element TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                PRIMARY KEY (uid, char_key)
            );
            CREATE TABLE live_run_state (
                uid TEXT NOT NULL,
                season_id TEXT NOT NULL,
                state_json TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (uid, season_id)
            );
            CREATE TABLE app_state (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            INSERT INTO accounts(uid, nickname, investment_tier, roster_hash, last_synced_at)
            VALUES ('100000099', 'LegacyUser', 'mid', 'hash123', '2026-12-20T00:00:00Z');
            INSERT INTO account_characters(uid, char_key, level, constellation, is_carry, power_score, element, tags_json)
            VALUES ('100000099', 'Bennett', 90, 6, 0, 125.0, 'Pyro', '["support"]');
            INSERT INTO live_run_state(uid, season_id, state_json, updated_at)
            VALUES ('100000099', '2026-12', '{"uid":"100000099","season_id":"2026-12","current_act":4}', '2026-12-20T00:00:00Z');
            INSERT INTO app_state(k, v) VALUES ('active_uid', '100000099');
            """
        )
        conn.commit()
        conn.close()

        store = AccountStore(self.db_path)
        self.assertEqual(store.get_active_uid(), "100000099")
        prof = store.get_account("100000099")
        self.assertIsNotNone(prof)
        assert prof is not None
        self.assertEqual(prof.game_id, GENSHIN_THEATER_GAME_ID)
        self.assertEqual(prof.nickname, "LegacyUser")
        self.assertEqual([c.key for c in prof.characters], ["Bennett"])
        prog = store.get_live_progress(uid="100000099", season_id="2026-12")
        self.assertIsNotNone(prog)
        assert prog is not None
        self.assertEqual(prog.current_act, 4)

        # A second game can now insert the exact same UID without collision
        other = GameAccountStore(self.db_path, game_id="other_game")
        other.refresh_account(
            uid="100000099",
            nickname="OtherUser",
            characters=[StoredCharacter(key="UnitA", level=80)],
        )
        self.assertEqual(store.get_account("100000099").nickname, "LegacyUser")  # type: ignore[union-attr]
        self.assertEqual(other.get_account("100000099").nickname, "OtherUser")  # type: ignore[union-attr]

    def test_irminsul_bridge_standalone_good_import_uses_core_storage(self) -> None:
        good_file = self.tmp_dir / "GOOD.json"
        good_file.write_text(
            json.dumps(
                {
                    "format": "GOOD",
                    "version": 3,
                    "source": "unit-test",
                    "characters": [
                        {"key": "Xiangling", "level": 90, "constellation": 6, "ascension": 6, "talent": {"auto": 1, "skill": 9, "burst": 10}},
                    ],
                    "weapons": [],
                    "artifacts": [],
                }
            ),
            encoding="utf-8",
        )
        bridge = IrminsulBridge(db_path=self.db_path, irminsul_exe=self.tmp_dir / "irminsul.exe")
        profile, changed, _counts = bridge.import_good_json(good_file, uid="100000077")
        self.assertTrue(changed)
        self.assertEqual(profile.uid, "100000077")
        self.assertEqual([c.key for c in profile.characters], ["Xiangling"])
        self.assertIsInstance(bridge.store, GameAccountStore)


if __name__ == "__main__":
    unittest.main()
