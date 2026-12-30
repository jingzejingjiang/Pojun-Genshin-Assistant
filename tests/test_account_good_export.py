"""Offline unit tests for AccountStore native GOOD JSON export and /api/account/export."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.games.genshin_theater.account_store import (
    AccountStore,
    save_local_api_key,
)
from pojun.games.genshin_theater.theater_decision import RosterCharacter
from pojun.hub_api import HubApiServer
from pojun.importers.good_importer import (
    parse_good_payload,
    read_account_summary,
    write_import_to_sqlite,
)


def _sample_roster() -> list[RosterCharacter]:
    return [
        RosterCharacter(
            key="SynthAlpha",
            level=90,
            constellation=2,
            vigor=2,
            is_carry=True,
            power_score=142.5,
            element="Pyro",
            tags=("pyro_app",),
        ),
        RosterCharacter(
            key="SynthBeta",
            level=80,
            constellation=0,
            vigor=2,
            is_carry=False,
            power_score=115.0,
            element="Hydro",
            tags=("healer_team",),
        ),
        RosterCharacter(
            key="SynthGamma",
            level=60,
            constellation=6,
            vigor=2,
            is_carry=False,
            power_score=98.0,
            element="Geo",
            tags=(),
        ),
    ]


def _http_get(url: str) -> tuple[int, dict[str, str], dict]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            body = json.loads(resp.read().decode("utf-8"))
            return resp.status, headers, body
    except urllib.error.HTTPError as exc:
        headers = {k.lower(): v for k, v in exc.headers.items()}
        body = json.loads(exc.read().decode("utf-8"))
        return exc.code, headers, body


class TestAccountGoodExport(unittest.TestCase):
    def test_hub_auto_import_uses_matching_account_and_checks_picker(self):
        uid, other = "100000009", "100000008"
        with tempfile.TemporaryDirectory() as tmp, patch(
            "pojun.importers.local_good.search_dirs", lambda data: [data, data/"imports"]
        ):
            root = Path(tmp)
            folder = root/"imports"/uid
            folder.mkdir(parents=True)
            selected = dict(format="GOOD", version=3, characters=[dict(key="Alpha",level=82)])
            (folder/"scan.json").write_text(json.dumps(selected))
            wrong = dict(selected, characters=[dict(key="Other",level=90)])
            filename = f"GOOD_{other}_snapshot.json"
            (root/filename).write_text(json.dumps(wrong))
            server = HubApiServer(config_path=root/"config.json",db_path=root/"accounts.db")
            server.start_background()
            def post(route, **fields):
                req = urllib.request.Request(server.url+"api/"+route,
                    data=json.dumps(dict(uid=uid,**fields)).encode(), headers={"Content-Type":"application/json"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return json.load(resp)
            try:
                self.assertTrue(post("irminsul/auto-import")["changed"])
                self.assertFalse(post("accounts/import_good")["changed"])
                bridge = server.backend.irminsul
                bridge.watch_dirs = [root, root/"imports"]
                found, _, changed, _ = bridge.poll_and_import_latest(uid=uid)
                self.assertEqual(found,folder/"scan.json")
                self.assertFalse(changed)
                with self.assertRaises(urllib.error.HTTPError) as err:
                    post("roster/import-good",payload=wrong,filename=filename)
                self.assertEqual(err.exception.code,422)
                self.assertEqual([c.key for c in server.backend.store.get_account(uid).characters],["Alpha"])
                self.assertIsNone(server.backend.store.get_account(other))
            finally:
                with patch.object(server.backend,"_kill_orphan_overlays"):
                    server.close()

    def test_hub_file_roundtrip_and_trial_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch(
            "pojun.importers.local_good.search_dirs", lambda data: [data, data/"imports"]
        ):
            root = Path(tmp)
            server = HubApiServer(config_path=root / "config.json", db_path=root / "accounts.db")
            server.start_background()
            uid = "100000009"

            def post(route, **data):
                req = urllib.request.Request(
                    server.url + "api/" + route,
                    data=json.dumps(data).encode(), headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return json.load(resp)

            try:
                trial = RosterCharacter(key="Test", level=80, tags=("trial_opening",))
                server.backend.store.refresh_account_on_login(uid=uid, characters=[trial])
                self.assertFalse(post("accounts/export_good", uid=uid)["ok"])
                self.assertFalse((root / "exports").exists())
                inventory = {
                    "format": "GOOD", "version": 3, "source": "offline-test",
                    "characters": [
                        {"key": "Amber", "level": 20, "ascension": 1, "constellation": 0,
                         "talent": {"auto": 1, "skill": 1, "burst": 1}},
                        {"key": "Furina", "level": 90, "ascension": 6, "constellation": 2,
                         "talent": {"auto": 8, "skill": 9, "burst": 10}},
                    ],
                    "weapons": [{"key": "FavoniusSword", "level": 90, "ascension": 6,
                                 "location": "Furina", "refinement": 5, "lock": True}],
                    "artifacts": [{"setKey": "GoldenTroupe", "slotKey": "flower", "level": 20,
                                   "rarity": 5, "mainStatKey": "hp", "location": "Furina", "lock": True,
                                   "substats": [{"key": "critRate_", "value": 10.5}]}],
                }
                counts = {"characters": 2, "weapons": 1, "artifacts": 1}
                imported = post("roster/import-good", uid=uid, payload=inventory)
                self.assertEqual(imported["counts"], counts)
                exported = post("accounts/export_good", uid=uid)
                self.assertEqual(exported["counts"], counts)
                file = Path(exported["path"])
                self.assertTrue(file.parent.samefile(root / "exports"))
                payload = json.loads(file.read_text(encoding="utf-8"))
                for key in counts:
                    self.assertEqual(payload[key], inventory[key])
                other = "100000008"
                self.assertFalse(post("accounts/import_good", uid=other, path=str(file))["ok"])
                with self.assertRaises(urllib.error.HTTPError) as err:
                    post("roster/import-good", uid=other, payload=payload, filename=file.name)
                self.assertEqual(err.exception.code, 422)
                self.assertIsNone(server.backend.store.get_account(other))
                restored = post("accounts/import_good", uid=uid, path=str(file))
                self.assertEqual(restored["counts"], counts)
                self.assertEqual(_http_get(server.url + "api/account/export?uid=" + uid)[2], payload)
                invalid = root / "invalid.json"
                invalid.write_text('{"format": "BAD", "characters": [1]}', encoding="utf-8")
                self.assertFalse(post("accounts/import_good", uid=uid, path=str(invalid))["ok"])
                self.assertEqual(_http_get(server.url + "api/account/export?uid=" + uid)[2], payload)
            finally:
                with patch.object(server.backend, "_kill_orphan_overlays"):
                    server.close()

    def test_native_export_binding_excludes_legacy_backup_labels(self) -> None:
        from pojun.importers.local_good import owner_ids

        native = {"source": "Pojun-Genshin-Assistant"}
        for uid in ("100001", "100000009", "100000000000"):
            file = Path(f"GOOD_{uid}_1798546238376000000.json")
            self.assertEqual(owner_ids(file, native), {uid})
        for label in ("GOOD_20261229.json", "GOOD_123456789_snapshot.json",
                      "GOOD_snapshot_123456789.json", "GOOD_scan_aabbcc.json", "clipboard.json"):
            self.assertEqual(owner_ids(Path(label), native), set())
        self.assertEqual(owner_ids(Path("GOOD_123456789_snapshot.json"), {}), {"123456789"})

    def test_roundtrip_characters_only_via_good_importer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_db = Path(tmp) / "src_accounts.db"
            dst_db = Path(tmp) / "dst_accounts.db"
            uid = "100234567"

            store = AccountStore(db_path=src_db)
            store.refresh_account_on_login(
                uid=uid,
                nickname="测试账号",
                server="cn_gf01",
                characters=_sample_roster(),
                friend_support_key="FriendCarry",
            )

            exported = store.export_account_good(uid)
            self.assertEqual(exported["format"], "GOOD")
            self.assertEqual(exported["version"], 3)
            self.assertEqual(exported["source"], "Pojun-Genshin-Assistant")
            self.assertEqual(len(exported["characters"]), 3)
            self.assertEqual(exported["weapons"], [])
            self.assertEqual(exported["artifacts"], [])

            parsed = parse_good_payload(exported)
            self.assertTrue(parsed.is_valid, f"Unexpected errors: {parsed.issues}")
            self.assertEqual(parsed.error_count, 0)
            self.assertEqual(parsed.warning_count, 0)

            counts = write_import_to_sqlite(parsed, dst_db, uid=uid)
            self.assertEqual(counts, {"characters": 3, "weapons": 0, "artifacts": 0})

            summary = read_account_summary(dst_db, uid)
            self.assertTrue(summary["exists"])
            self.assertEqual(summary["characters_count"], 3)

            by_key = {c.key: c for c in parsed.characters}
            self.assertEqual(by_key["SynthAlpha"].level, 90)
            self.assertEqual(by_key["SynthAlpha"].constellation, 2)
            self.assertEqual(by_key["SynthAlpha"].ascension, 6)
            self.assertEqual(by_key["SynthAlpha"].element, "Pyro")
            self.assertEqual(by_key["SynthBeta"].level, 80)
            self.assertEqual(by_key["SynthBeta"].ascension, 5)
            self.assertEqual(by_key["SynthGamma"].level, 60)
            self.assertEqual(by_key["SynthGamma"].ascension, 3)

    def test_roundtrip_with_detailed_talents_weapons_and_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_db = Path(tmp) / "src_accounts.db"
            dst_db = Path(tmp) / "dst_accounts.db"
            uid = "100999888"

            original_good = {
                "format": "GOOD",
                "version": 3,
                "source": "offline-test",
                "characters": [
                    {
                        "key": "SynthAlpha",
                        "level": 90,
                        "constellation": 3,
                        "ascension": 6,
                        "talent": {"auto": 9, "skill": 10, "burst": 10},
                        "element": "Pyro",
                    }
                ],
                "weapons": [
                    {
                        "key": "SynthBlade",
                        "level": 90,
                        "ascension": 6,
                        "refinement": 2,
                        "location": "SynthAlpha",
                        "lock": True,
                        "id": "wpn-1",
                    }
                ],
                "artifacts": [
                    {
                        "setKey": "SynthSet",
                        "slotKey": "flower",
                        "level": 20,
                        "rarity": 5,
                        "mainStatKey": "hp",
                        "location": "SynthAlpha",
                        "lock": True,
                        "substats": [
                            {"key": "critRate_", "value": 10.5, "initialValue": 3.5},
                            {"key": "critDMG_", "value": 21.0, "initialValue": 7.0},
                        ],
                        "unactivatedSubstats": [
                            {"key": "atk_", "value": 4.7, "initialValue": 4.7},
                        ],
                        "totalRolls": 8,
                        "astralMark": True,
                        "elixirCrafted": False,
                        "id": "art-1",
                    }
                ],
            }
            parsed_orig = parse_good_payload(original_good)
            self.assertTrue(parsed_orig.is_valid)
            write_import_to_sqlite(parsed_orig, src_db, uid=uid)

            store = AccountStore(db_path=src_db)
            store.refresh_account_on_login(
                uid=uid,
                characters=[_sample_roster()[0]],
            )

            exported = store.export_account_good(uid, version=3)
            re_parsed = parse_good_payload(exported)
            self.assertTrue(re_parsed.is_valid, f"Unexpected errors: {re_parsed.issues}")
            self.assertEqual(re_parsed.error_count, 0)
            self.assertEqual(re_parsed.warning_count, 0)

            ch = re_parsed.characters[0]
            self.assertEqual((ch.talent_auto, ch.talent_skill, ch.talent_burst), (9, 10, 10))
            self.assertEqual(ch.ascension, 6)

            self.assertEqual(len(re_parsed.weapons), 1)
            self.assertEqual(re_parsed.weapons[0].key, "SynthBlade")
            self.assertEqual(re_parsed.weapons[0].refinement, 2)
            self.assertEqual(re_parsed.weapons[0].source_id, "wpn-1")

            self.assertEqual(len(re_parsed.artifacts), 1)
            art = re_parsed.artifacts[0]
            self.assertEqual(art.set_key, "SynthSet")
            self.assertEqual(art.total_rolls, 8)
            self.assertTrue(art.astral_mark)
            self.assertEqual(len(art.substats), 3)
            self.assertEqual(sum(1 for s in art.substats if s.unactivated), 1)

            counts = write_import_to_sqlite(re_parsed, dst_db, uid=uid)
            self.assertEqual(counts, {"characters": 1, "weapons": 1, "artifacts": 1})

            # v2 export strips v3-only artifact fields cleanly
            exported_v2 = store.export_account_good(uid, version=2)
            self.assertEqual(exported_v2["version"], 2)
            self.assertNotIn("unactivatedSubstats", exported_v2["artifacts"][0])
            self.assertNotIn("astralMark", exported_v2["artifacts"][0])
            self.assertTrue(parse_good_payload(exported_v2).is_valid)

    def test_empty_roster_and_missing_uid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AccountStore(db_path=Path(tmp) / "accounts.db")

            # Missing UID raises KeyError
            with self.assertRaises(KeyError):
                store.export_account_good("100000001")

            # Account exists with empty roster -> valid empty GOOD payload
            store.refresh_account_on_login(uid="100000002", characters=[])
            exported = store.export_account_good("100000002")
            self.assertEqual(exported["format"], "GOOD")
            self.assertEqual(exported["characters"], [])
            self.assertEqual(exported["weapons"], [])
            self.assertEqual(exported["artifacts"], [])
            self.assertTrue(parse_good_payload(exported).is_valid)

    def test_invalid_uid_rejected_by_store_and_api(self) -> None:
        bad_uids = [
            "",
            "12345",
            "1234567890123",
            "../../etc/passwd",
            "..\\..\\data\\config.json",
            "100000001; DROP TABLE accounts;--",
            "100000001' OR '1'='1",
            "abc123456",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            db_path = Path(tmp) / "accounts.db"
            save_local_api_key(("sk-" + "super-secret-do-not-leak"), config_path=cfg_path)

            server = HubApiServer(port=0, config_path=cfg_path, db_path=db_path)
            server.start_background()
            try:
                for bad in bad_uids:
                    with self.assertRaises(ValueError, msg=f"Store should reject {bad!r}"):
                        server.backend.store.export_account_good(bad)

                    q = urllib.parse.urlencode({"uid": bad})
                    code, headers, body = _http_get(f"{server.url}api/account/export?{q}")
                    self.assertEqual(code, 400, f"API should return 400 for {bad!r}")
                    self.assertFalse(body.get("ok"))
                    self.assertIn("error", body)
                    self.assertEqual(headers.get("x-content-type-options"), "nosniff")
                    self.assertIn("default-src 'none'", headers.get("content-security-policy", ""))
            finally:
                server.close()

    def test_api_export_success_404_and_no_sensitive_fields(self) -> None:
        secret = ("sk-" + "test-secret-token-987654321")
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            db_path = Path(tmp) / "accounts.db"
            save_local_api_key(secret, config_path=cfg_path)

            server = HubApiServer(port=0, config_path=cfg_path, db_path=db_path)
            server.backend.store.refresh_account_on_login(
                uid="100112233",
                nickname="SecretNick",
                server="cn_gf01",
                characters=_sample_roster(),
                friend_support_key="FriendUnit",
            )
            server.start_background()
            try:
                # 404 for unknown valid UID
                code_404, headers_404, body_404 = _http_get(f"{server.url}api/account/export?uid=999888777")
                self.assertEqual(code_404, 404)
                self.assertFalse(body_404.get("ok"))
                self.assertEqual(headers_404.get("x-content-type-options"), "nosniff")
                self.assertIn("default-src 'none'", headers_404.get("content-security-policy", ""))

                # 200 for existing valid UID
                code_ok, headers_ok, body_ok = _http_get(f"{server.url}api/account/export?uid=100112233")
                self.assertEqual(code_ok, 200)
                self.assertEqual(headers_ok.get("x-content-type-options"), "nosniff")
                self.assertEqual(headers_ok.get("cache-control"), "no-store")
                self.assertIn("default-src 'none'", headers_ok.get("content-security-policy", ""))
                self.assertEqual(
                    set(body_ok.keys()),
                    {"format", "version", "source", "characters", "weapons", "artifacts"},
                )

                raw_text = json.dumps(body_ok, ensure_ascii=False)
                for forbidden in (
                    secret,
                    "DEEPSEEK_API_KEY",
                    "DEEPSEEK_BASE_URL",
                    "api_key",
                    "config.json",
                    "roster_hash",
                    "SecretNick",
                    "cn_gf01",
                ):
                    self.assertNotIn(forbidden, raw_text)
            finally:
                server.close()


if __name__ == "__main__":
    unittest.main()
