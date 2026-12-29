"""
test_enka_sync_client.py — enka_sync_client.py 离线单元测试（全 mock HTTP，零外网请求）。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Dict, Mapping, Tuple

from pojun.importers.enka_sync_client import DEFAULT_USER_AGENT, EnkaShowcaseClient
from pojun.importers.good_importer import NameResolver


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestEnkaShowcaseClient(unittest.TestCase):
    def setUp(self) -> None:
        self.resolver = NameResolver(
            characters={
                "SynthAlpha": {"zh": "合成角色甲", "en": "Synth Alpha"},
            }
        )
        self.avatar_map = {"10000901": "SynthAlpha"}

    def test_normal_fetch_and_source_tag(self) -> None:
        captured_headers: Dict[str, str] = {}

        def mock_get(url: str, headers: Mapping[str, str], timeout: float) -> Tuple[int, Mapping[str, str], str]:
            captured_headers.update(headers)
            payload = {
                "ttl": 120,
                "playerInfo": {"nickname": "TestPlayer"},
                "avatarInfoList": [
                    {
                        "avatarId": 10000901,
                        "propMap": {"1002": {"val": "6"}, "4001": {"val": "90"}},
                        "talentIdList": [1, 2],
                        "skillLevelMap": {"1": 8, "2": 9, "3": 10},
                    }
                ],
            }
            return 200, {}, json.dumps(payload)

        client = EnkaShowcaseClient(
            resolver=self.resolver,
            avatar_id_to_key=self.avatar_map,
            http_get=mock_get,
        )
        res = client.fetch_showcase("100000001")
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.source, "enka_showcase")
        self.assertEqual(captured_headers.get("User-Agent"), DEFAULT_USER_AGENT)
        self.assertEqual(len(res.account_characters_rows), 1)
        row = res.account_characters_rows[0]
        self.assertEqual(row["char_key"], "SynthAlpha")
        self.assertEqual(row["name_zh"], "合成角色甲")
        self.assertEqual(row["level"], 90)
        self.assertEqual(row["constellation"], 2)
        self.assertEqual(row["source"], "enka_showcase")

    def test_ttl_cache_hit_and_expiry(self) -> None:
        calls = 0
        clock = FakeClock(2000.0)

        def mock_get(url: str, headers: Mapping[str, str], timeout: float) -> Tuple[int, Mapping[str, str], str]:
            nonlocal calls
            calls += 1
            payload = {
                "ttl": 60,
                "avatarInfoList": [
                    {"avatarId": 10000901, "propMap": {"1002": {"val": "6"}, "4001": {"val": "90"}}}
                ],
            }
            return 200, {}, json.dumps(payload)

        with tempfile.TemporaryDirectory() as tmp:
            client = EnkaShowcaseClient(
                resolver=self.resolver,
                avatar_id_to_key=self.avatar_map,
                http_get=mock_get,
                clock=clock,
                cache_dir=Path(tmp),
            )
            r1 = client.fetch_showcase("100000001")
            self.assertTrue(r1.ok)
            self.assertFalse(r1.from_cache)
            self.assertEqual(calls, 1)

            clock.advance(25)
            r2 = client.fetch_showcase("100000001")
            self.assertTrue(r2.ok)
            self.assertTrue(r2.from_cache)
            self.assertEqual(r2.status, "cached")
            self.assertEqual(calls, 1)  # TTL 内未发第二次请求

            clock.advance(40)
            r3 = client.fetch_showcase("100000001")
            self.assertTrue(r3.ok)
            self.assertFalse(r3.from_cache)
            self.assertEqual(calls, 2)  # 过期后重新拉取

    def test_http_424_maintenance(self) -> None:
        def mock_get(url: str, headers: Mapping[str, str], timeout: float) -> Tuple[int, Mapping[str, str], str]:
            return 424, {}, '{"message":"maintenance"}'

        client = EnkaShowcaseClient(http_get=mock_get)
        res = client.fetch_showcase("100000001")
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "maintenance")
        self.assertEqual(res.characters, [])

    def test_http_429_rate_limit_retry_after(self) -> None:
        def mock_get(url: str, headers: Mapping[str, str], timeout: float) -> Tuple[int, Mapping[str, str], str]:
            return 429, {"Retry-After": "45"}, ""

        client = EnkaShowcaseClient(http_get=mock_get)
        res = client.fetch_showcase("100000001")
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "rate_limited")
        self.assertEqual(res.retry_after, 45)
        self.assertEqual(res.characters, [])

    def test_profile_unavailable_and_upstream_timeout(self) -> None:
        def mock_unavail(url: str, headers: Mapping[str, str], timeout: float) -> Tuple[int, Mapping[str, str], str]:
            return 404, {}, json.dumps({"error": "profile_unavailable"})

        c1 = EnkaShowcaseClient(http_get=mock_unavail)
        r1 = c1.fetch_showcase("100000001")
        self.assertFalse(r1.ok)
        self.assertEqual(r1.status, "profile_unavailable")

        def mock_timeout(url: str, headers: Mapping[str, str], timeout: float) -> Tuple[int, Mapping[str, str], str]:
            raise TimeoutError("timed out")

        c2 = EnkaShowcaseClient(http_get=mock_timeout)
        r2 = c2.fetch_showcase("100000001")
        self.assertFalse(r2.ok)
        self.assertEqual(r2.status, "upstream_timeout")

    def test_unknown_avatar_id_protection(self) -> None:
        def mock_get(url: str, headers: Mapping[str, str], timeout: float) -> Tuple[int, Mapping[str, str], str]:
            payload = {
                "ttl": 60,
                "avatarInfoList": [
                    {"avatarId": 99999999, "propMap": {"1002": {"val": "5"}, "4001": {"val": "80"}}}
                ],
            }
            return 200, {}, json.dumps(payload)

        client = EnkaShowcaseClient(resolver=self.resolver, avatar_id_to_key=self.avatar_map, http_get=mock_get)
        res = client.fetch_showcase("100000001")
        self.assertTrue(res.ok)
        self.assertEqual(res.characters[0].key, "Avatar_99999999")
        self.assertEqual(res.characters[0].name_zh, "Avatar_99999999")
        self.assertTrue(any(i.code == "unknown_avatar_id" for i in res.issues))

    def test_invalid_uid_and_empty_showcase(self) -> None:
        c = EnkaShowcaseClient(http_get=lambda u, h, t: (200, {}, json.dumps({"ttl": 60, "playerInfo": {}})))
        bad = c.fetch_showcase("abc")
        self.assertFalse(bad.ok)
        self.assertEqual(bad.status, "invalid_uid")

        empty = c.fetch_showcase("100000001")
        self.assertFalse(empty.ok)
        self.assertEqual(empty.status, "showcase_empty")
        self.assertEqual(empty.characters, [])


if __name__ == "__main__":
    unittest.main()
