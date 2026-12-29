"""
test_roster_routes_patch.py — roster_routes_patch.py 离线单元测试。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pojun.importers.enka_sync_client import EnkaShowcaseClient
from pojun.importers.good_importer import NameResolver
from pojun.importers.roster_routes_patch import RosterService


class TestRosterRoutesPatch(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "accounts.db"
        self.resolver = NameResolver(
            characters={"SynthAlpha": {"zh": "合成角色甲", "en": "Synth Alpha"}}
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_summary_empty_then_import_good(self) -> None:
        svc = RosterService(self.db_path, resolver=self.resolver)
        code, empty = svc.handle_get_summary("100000001")
        self.assertEqual(code, 200)
        self.assertFalse(empty["exists"])

        # 非法 GOOD 返回 422
        bad_code, bad_res = svc.handle_import_good({"uid": "100000001", "payload": {"format": "BAD"}})
        self.assertEqual(bad_code, 422)
        self.assertFalse(bad_res["ok"])

        # 合法 GOOD v3 返回 200 并写入 SQLite
        good_payload = {
            "format": "GOOD",
            "version": 3,
            "source": "offline-test",
            "characters": [
                {
                    "key": "SynthAlpha",
                    "level": 90,
                    "constellation": 2,
                    "ascension": 6,
                    "talent": {"auto": 8, "skill": 9, "burst": 9},
                }
            ],
            "weapons": [],
            "artifacts": [],
        }
        ok_code, ok_res = svc.handle_import_good({"uid": "100000001", "payload": good_payload})
        self.assertEqual(ok_code, 200)
        self.assertEqual(ok_res["import_source"], "good_v3")
        self.assertEqual(ok_res["counts"]["characters"], 1)

        _, summary = svc.handle_get_summary("100000001")
        self.assertTrue(summary["exists"])
        self.assertEqual(summary["characters_count"], 1)

    def test_sync_enka_success_and_maintenance(self) -> None:
        def mock_ok(url, headers, timeout):
            return 200, {}, json.dumps({
                "ttl": 60,
                "avatarInfoList": [
                    {"avatarId": 10000901, "propMap": {"1002": {"val": "6"}, "4001": {"val": "90"}}}
                ],
            })

        ok_client = EnkaShowcaseClient(
            resolver=self.resolver,
            avatar_id_to_key={"10000901": "SynthAlpha"},
            http_get=mock_ok,
        )
        svc_ok = RosterService(self.db_path, resolver=self.resolver, enka_client=ok_client)
        code, res = svc_ok.handle_sync_enka({"uid": "100000001"})
        self.assertEqual(code, 200)
        self.assertEqual(res["source"], "enka_showcase")
        self.assertEqual(res["counts"]["characters"], 1)

        maint_client = EnkaShowcaseClient(http_get=lambda u, h, t: (424, {}, "{}"))
        svc_m = RosterService(self.db_path, resolver=self.resolver, enka_client=maint_client)
        m_code, m_res = svc_m.handle_sync_enka({"uid": "100000001"})
        self.assertEqual(m_code, 503)
        self.assertEqual(m_res["status"], "maintenance")

    def test_quick_check_zero_hardcoding_and_tier_mapping(self) -> None:
        svc = RosterService(self.db_path, resolver=self.resolver)
        # 空列表必须报错，不自动填充演示角色
        e_code, e_res = svc.handle_quick_check({"uid": "100000001", "entries": []})
        self.assertEqual(e_code, 400)
        self.assertFalse(e_res["ok"])

        code, res = svc.handle_quick_check({
            "uid": "100000001",
            "entries": [{"char_key": "合成角色甲", "constellation": 1, "tier": "graduated"}],
        })
        self.assertEqual(code, 200)
        self.assertEqual(res["import_source"], "manual_quick_check")
        self.assertEqual(res["counts"]["characters"], 1)


if __name__ == "__main__":
    unittest.main()
