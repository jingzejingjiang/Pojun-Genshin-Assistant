"""Local account binding and theater sightings. Sightings never establish ownership."""
from __future__ import annotations

import json
import re

from .roster_scan import _recognize, _strip


def watermark(frame):
    w, h = frame.size
    return frame.crop(tuple(round(axis * part) for axis, part in
                            zip((w, h, w, h), (.866, .973, .976, .999))))


def read_watermark(tile):
    strip = _strip(tile, (0, 0, *tile.size))
    text = _recognize(None, [strip]).get(strip, "")
    match = re.fullmatch(r"UID[:：]?([0-9]{9,10})", re.sub(r"\s+", "", text), re.I)
    return match[1] if match else ""


def read_uid(frame):
    return read_watermark(watermark(frame))


def _get(store, key):
    try:
        value = json.loads(store.get_state(key) or "{}")
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def _put(store, key, value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if store.get_state(key) != encoded:
        store.set_state(key, encoded)


def get_account_sync(store):
    uid = store.get_active_uid()
    status = _get(store, f"account.sync:{uid}") if uid else {}
    if not status:
        status = dict(status="waiting", message="等待游戏画面核对账号",
                      counts=dict(characters=0, weapons=0, artifacts=0))
    status["observed_count"] = len(observations(store, uid)) if uid else 0
    return status


def sync_local(store, uid, good_path=None, friend_support_key=""):
    if not re.fullmatch(r"[0-9]{6,12}", uid):
        raise ValueError("无法核对账号")
    result = store.auto_import_good(uid=uid, good_path=good_path, friend_support_key=friend_support_key)
    save_sync_result(store,uid,result)
    if store.get_active_uid() != uid:
        store.set_active_uid(uid)
    return dict(result, observed_count=len(observations(store, uid)))


def save_sync_result(store, uid, result):
    key = f"account.sync:{uid}"
    if result["status"] == "not_found":
        result["message"] = "已核对游戏账号，未找到本地 GOOD。可记录剧诗角色，装备明细需导出文件。"
    if result["status"] not in {"imported", "unchanged"}:
        previous = _get(store, key).get("counts")
        if previous:
            result["counts"] = previous
    _put(store, key, result)


def observations(store, uid):
    return _get(store, f"theater.seen:{uid}").get("cards", {})


def export_sightings(store, uid):
    """Export visible theater cards without marking them owned or inventing a build."""
    import time
    if not re.fullmatch(r"[0-9]{6,12}", uid) or uid != store.get_active_uid():
        return dict(ok=False, error="请先核对当前账号")
    snapshot = _get(store, f"theater.seen:{uid}")
    cards = snapshot.get("cards")
    if not isinstance(cards, dict) or not cards:
        return dict(ok=False, error="当前账号还没有剧诗角色记录")
    rows = []
    for name, card in sorted(cards.items()):
        if not name or not isinstance(card, dict):
            continue
        level = card.get("level")
        rows.append(dict(name=name, level=level if type(level) is int and 1 <= level <= 100 else None))
    if not rows:
        return dict(ok=False, error="没有有效角色记录")
    payload = dict(format="TheaterSightings", version=1, season=snapshot.get("season"),
                   ownership="unknown", cards=rows)
    parent = store.db_path.resolve().parent
    dest = (parent / "exports").resolve()
    if dest.parent != parent:
        return dict(ok=False, error="导出目录异常")
    dest.mkdir(exist_ok=True)
    path = dest / f"TheaterSightings_{time.time_ns()}.json"
    with path.open("x",encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return dict(ok=True, count=len(rows), path=str(path))


def remember_seen(store, uid, season, cards, *, new_run=False):
    """Store only visible names and levels, never inferred equipment or available vigor."""
    if not uid or not season or store.get_active_uid() != uid:
        return
    key = f"theater.seen:{uid}"
    saved = _get(store, key)
    seen = {} if new_run or saved.get("season") != season else saved.get("cards", {})
    for name, details in cards.items():
        if not name:
            continue
        row = seen.setdefault(name, {})
        level = details.get("level")
        if type(level) is int and 1 <= level <= 100:
            row["level"] = level
    _put(store, key, dict(season=season, cards=seen))
