"""
roster_routes_patch.py — hub_api.py 的角色练度导入/同步/快速勾选后端路由补丁（零硬编码）。

提供四个框架无关的纯函数式处理器（可直接挂载到 FastAPI / Flask / http.server）：
- handle_get_summary(uid)       -> GET  /api/roster/summary
- handle_import_good(body)      -> POST /api/roster/import-good
- handle_sync_enka(body)        -> POST /api/roster/sync-enka
- handle_quick_check(body)      -> POST /api/roster/quick-check

遵循严格零硬编码与真实错误透传原则：
- 不内置任何用户演示角色或 fake fallback 推荐。
- 校验失败或 Enka 返回 424/429/profile_unavailable/upstream_timeout 时直接返回真实状态与原因。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

from .enka_sync_client import EnkaShowcaseClient
from .good_importer import (
    NameResolver,
    SCHEMA_SQL,
    parse_good_payload,
    read_account_summary,
    write_import_to_sqlite,
)

# 练度档位到数值的协议级估算映射（写入时 import_source="manual_quick_check" 以区分精确导出）
TIER_TO_STATS: Mapping[str, Tuple[int, int, int, int, int]] = {
    # tier -> (level, ascension, auto, skill, burst)
    "ready": (80, 5, 6, 8, 8),
    "main": (90, 6, 8, 9, 9),
    "graduated": (90, 6, 9, 10, 10),
}


class RosterService:
    """封装 accounts.db 读写、GOOD 导入、Enka 展示柜同步与快速勾选逻辑。"""

    def __init__(
        self,
        db_path: Union[str, Path],
        *,
        resolver: Optional[NameResolver] = None,
        enka_client: Optional[EnkaShowcaseClient] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.resolver = resolver or NameResolver.empty()
        self.enka_client = enka_client or EnkaShowcaseClient(resolver=self.resolver)

    def handle_get_summary(self, uid: str) -> Tuple[int, Dict[str, Any]]:
        clean_uid = str(uid or "").strip()
        if not clean_uid:
            return 400, {"ok": False, "error": "uid 不能为空"}
        summary = read_account_summary(self.db_path, clean_uid)
        return 200, {"ok": True, **summary}

    def handle_import_good(self, body: Mapping[str, Any]) -> Tuple[int, Dict[str, Any]]:
        uid = str(body.get("uid") or "").strip()
        payload = body.get("payload")
        if not uid:
            return 400, {"ok": False, "error": "uid 不能为空"}
        if not isinstance(payload, Mapping):
            return 400, {"ok": False, "error": "payload 必须为 GOOD JSON 对象"}

        res = parse_good_payload(payload, self.resolver)
        if not res.is_valid:
            return 422, {
                "ok": False,
                "uid": uid,
                "error": f"GOOD 校验未通过：{res.error_count} 个错误",
                "error_count": res.error_count,
                "warning_count": res.warning_count,
                "issues": [
                    {"severity": i.severity, "path": i.path, "message": i.message}
                    for i in res.issues
                ],
            }

        counts = write_import_to_sqlite(res, self.db_path, uid=uid, replace_existing=True)
        now_iso = datetime.now(timezone.utc).isoformat()
        return 200, {
            "ok": True,
            "uid": uid,
            "good_version": res.good_version,
            "import_source": f"good_v{res.good_version}",
            "counts": counts,
            "error_count": 0,
            "warning_count": res.warning_count,
            "updated_at": now_iso,
            "issues": [
                {"severity": i.severity, "path": i.path, "message": i.message}
                for i in res.issues
            ],
        }

    def handle_sync_enka(self, body: Mapping[str, Any]) -> Tuple[int, Dict[str, Any]]:
        uid = str(body.get("uid") or "").strip()
        force_refresh = bool(body.get("force_refresh", False))
        if not uid:
            return 400, {"ok": False, "error": "uid 不能为空"}

        sync_res = self.enka_client.fetch_showcase(uid, force_refresh=force_refresh)
        if not sync_res.ok:
            http_map = {
                "invalid_uid": 400,
                "maintenance": 503,
                "rate_limited": 429,
                "profile_unavailable": 404,
                "upstream_timeout": 504,
                "showcase_empty": 200,
            }
            return http_map.get(sync_res.status, 502), {
                "ok": False,
                "uid": uid,
                "status": sync_res.status,
                "retry_after": sync_res.retry_after,
                "error": sync_res.issues[0].message if sync_res.issues else sync_res.status,
                "issues": [
                    {"severity": i.severity, "code": i.code, "message": i.message}
                    for i in sync_res.issues
                ],
            }

        # 事务化写入展示柜角色（source="enka_showcase"，不抹除已有圣遗物/武器表）
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.executescript(SCHEMA_SQL)
            with conn:
                conn.execute(
                    """
                    INSERT INTO account_meta (uid, good_version, import_source, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        import_source = excluded.import_source,
                        updated_at = excluded.updated_at
                    """,
                    (uid, 0, "enka_showcase", sync_res.fetched_at),
                )
                conn.executemany(
                    """
                    INSERT INTO characters (
                        uid, char_key, name_zh, name_en, level, constellation,
                        ascension, talent_auto, talent_skill, talent_burst, element
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(uid, char_key) DO UPDATE SET
                        name_zh = excluded.name_zh,
                        name_en = excluded.name_en,
                        level = excluded.level,
                        constellation = excluded.constellation,
                        ascension = excluded.ascension,
                        talent_auto = excluded.talent_auto,
                        talent_skill = excluded.talent_skill,
                        talent_burst = excluded.talent_burst
                    """,
                    [
                        (
                            uid,
                            c.key,
                            c.name_zh,
                            c.name_en,
                            c.level,
                            c.constellation,
                            c.ascension,
                            c.talent_auto,
                            c.talent_skill,
                            c.talent_burst,
                            c.element,
                        )
                        for c in sync_res.characters
                    ],
                )
        finally:
            conn.close()

        return 200, {
            "ok": True,
            "uid": uid,
            "status": sync_res.status,
            "source": "enka_showcase",
            "from_cache": sync_res.from_cache,
            "ttl": sync_res.ttl,
            "counts": {"characters": len(sync_res.characters)},
            "updated_at": sync_res.fetched_at,
        }

    def handle_quick_check(self, body: Mapping[str, Any]) -> Tuple[int, Dict[str, Any]]:
        uid = str(body.get("uid") or "").strip()
        raw_entries = body.get("entries")
        if not uid:
            return 400, {"ok": False, "error": "uid 不能为空"}
        if not isinstance(raw_entries, list) or len(raw_entries) == 0:
            return 400, {"ok": False, "error": "entries 不能为空（零硬编码：不自动填充演示角色）"}

        now_iso = datetime.now(timezone.utc).isoformat()
        rows: List[Tuple[Any, ...]] = []
        for idx, item in enumerate(raw_entries):
            if not isinstance(item, Mapping):
                return 400, {"ok": False, "error": f"entries[{idx}] 必须为对象"}
            raw_key = str(item.get("char_key") or "").strip()
            if not raw_key:
                return 400, {"ok": False, "error": f"entries[{idx}].char_key 不能为空"}
            tier = str(item.get("tier") or "ready").strip()
            if tier not in TIER_TO_STATS:
                return 400, {"ok": False, "error": f"entries[{idx}].tier 非法: {tier}"}
            try:
                cons = int(item.get("constellation", 0))
            except (TypeError, ValueError):
                return 400, {"ok": False, "error": f"entries[{idx}].constellation 必须为整数"}
            if not (0 <= cons <= 6):
                return 400, {"ok": False, "error": f"entries[{idx}].constellation 超出 0..6: {cons}"}

            ckey, name_zh, name_en, _ = self.resolver.resolve("characters", raw_key)
            lvl, asc, t_auto, t_skill, t_burst = TIER_TO_STATS[tier]
            element = str(item["element"]).strip() if item.get("element") else None
            rows.append((uid, ckey, name_zh, name_en, lvl, cons, asc, t_auto, t_skill, t_burst, element))

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.executescript(SCHEMA_SQL)
            with conn:
                conn.execute(
                    """
                    INSERT INTO account_meta (uid, good_version, import_source, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        import_source = excluded.import_source,
                        updated_at = excluded.updated_at
                    """,
                    (uid, 0, "manual_quick_check", now_iso),
                )
                conn.executemany(
                    """
                    INSERT INTO characters (
                        uid, char_key, name_zh, name_en, level, constellation,
                        ascension, talent_auto, talent_skill, talent_burst, element
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(uid, char_key) DO UPDATE SET
                        name_zh = excluded.name_zh,
                        name_en = excluded.name_en,
                        level = excluded.level,
                        constellation = excluded.constellation,
                        ascension = excluded.ascension,
                        talent_auto = excluded.talent_auto,
                        talent_skill = excluded.talent_skill,
                        talent_burst = excluded.talent_burst,
                        element = COALESCE(excluded.element, characters.element)
                    """,
                    rows,
                )
        finally:
            conn.close()

        return 200, {
            "ok": True,
            "uid": uid,
            "import_source": "manual_quick_check",
            "counts": {"characters": len(rows)},
            "updated_at": now_iso,
        }
