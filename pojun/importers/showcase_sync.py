"""Export an account-bound public showcase, then read the actual GOOD file into SQLite."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

from .enka_sync_client import DEFAULT_USER_AGENT, ENKA_UID_URL_TEMPLATE, _default_http_get, _get_header_ci
from .local_good import _local, validate_export

OPT_IN = "account.auto_showcase"
_PREFIX = "account.showcase:"
_GROUPS = ("characters", "weapons", "artifacts")
_MESSAGES = {
    404: "展示柜未公开或没有可读取的角色",
    424: "Enka 服务维护或上游暂不可用（HTTP 424）",
    429: "Enka 已限流，请稍后重试",
}


def state(store, uid):
    try:
        data = json.loads(store.get_state(_PREFIX + uid) or "{}")
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def _claim(store, uid, now):
    # Control center and overlay are different processes. Reserve once without
    # holding a database lock while contacting the service.
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT v FROM app_state WHERE k=?", (_PREFIX + uid,)).fetchone()
        previous = json.loads(row[0]) if row else {}
        if now < previous.get("retry_at", 0):
            return previous
        task = dict(status="exporting", message="正在读取公开展示柜并生成 GOOD", retry_at=now+60)
        if "counts" in previous:
            task["counts"] = previous["counts"]
        conn.execute("INSERT OR REPLACE INTO app_state(k,v) VALUES(?,?)",
                     (_PREFIX + uid, json.dumps(task)))


def _export(data, uid, document):
    # Keep partial snapshots separate from full inventory discovery.
    section = "record" if document.get("scope") == "equipped_record" else "showcase"
    folder = data / "exports" / section
    for root in (data, folder.parent, folder):
        root.mkdir(exist_ok=True)
        if not _local(root):
            raise ValueError("unsafe folder")
    raw = json.dumps(document, ensure_ascii=False, sort_keys=True, allow_nan=False,
                     separators=(",", ":")).encode()
    digest = hashlib.sha256(raw).hexdigest()
    path = folder / f"GOOD_{section}_{digest[:24]}.json"
    if not path.exists():
        with path.open("xb") as f:
            f.write(raw)
    if not _local(path) or path.stat().st_size != len(raw):
        raise ValueError("invalid export file")
    saved = path.read_bytes()
    if saved != raw:
        raise ValueError("unexpected file contents")
    obj = json.loads(saved)
    if str(obj.get("uid")) != uid or not obj.get("characters"):
        raise ValueError("missing owner or roster")
    status, candidate = validate_export(path, obj, uid, saved, explicit=True, data=data)
    if status != "ok":
        raise ValueError(status)
    return path, candidate


def export_and_import(store, uid, *, fetch=None, clock=time.time, cancelled=lambda: False):
    """Run only after a verified login with opt-in, or an explicit user action."""
    if (not re.fullmatch(r"[0-9]{9,10}", uid or "") or store.get_active_uid() != uid
            or cancelled()):
        return dict(status="unverified", message="请先在原神中显示当前账号 UID")
    recent = _claim(store, uid, clock())
    if recent:
        return recent
    delay = 60
    def finish(status, message, **fields):
        result = dict(status=status, message=message, retry_at=clock()+delay, **fields)
        if "counts" not in result:
            counts = state(store, uid).get("counts")
            if counts:
                result["counts"] = counts
        store.set_state(_PREFIX + uid, json.dumps(result, ensure_ascii=False))
        return result

    try:
        status, headers, body = (fetch or _default_http_get)(
            ENKA_UID_URL_TEMPLATE.format(uid=uid), {"User-Agent": DEFAULT_USER_AGENT}, 10)
    except (TimeoutError, OSError):
        return finish("offline", "展示柜连接失败，未生成新文件，保留原数据")
    if status != 200:
        retry = _get_header_ci(headers, "Retry-After") or ""
        if retry.isdecimal() and len(retry) <= 9:
            delay = max(delay, int(retry))
        return finish("unavailable", _MESSAGES.get(status, f"展示柜请求失败（HTTP {status}）")
                      + "。未生成新文件，保留原数据")
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict) or str(payload.get("uid")) != uid:
            return finish("mismatch", "展示柜账号未通过核对，已停止导出")
        delay = max(60, int(payload.get("ttl") or 0))
        if not payload.get("avatarInfoList"):
            return finish("empty", "展示柜无公开角色详情，未生成新文件")
        from .showcase_good import convert
        doc = convert(payload, uid)
        doc.update(uid=uid, scope="equipped_showcase")
        if cancelled() or store.get_active_uid() != uid:
            return finish("cancelled", "账号或设置已变更，已停止导出")
        path, (incoming, digest) = _export(Path(store.db_path).parent, uid, doc)
        if cancelled() or store.get_active_uid() != uid:
            return finish("cancelled", "账号或设置已变更，已停止导入")
        counts, changed = store._merge_auto_good(uid, incoming, digest, "", showcase=True)
        size = {k: len(doc.get(k, [])) for k in _GROUPS}
        text = "展示柜 GOOD 已导出并回读" if changed else "展示柜 GOOD 已核对，无新增数据"
        return finish("imported" if changed else "unchanged",
                      f"{text} · {size['characters']} 角色 / {size['weapons']} 武器 / "
                      f"{size['artifacts']} 圣遗物（仅公开部分）",
                      file=str(path), exported=size, counts=counts)
    except (ValueError, KeyError, TypeError, OverflowError, OSError, ImportError, sqlite3.Error):
        return finish("invalid", "展示柜数据或导出文件未通过校验，未更新账号")
