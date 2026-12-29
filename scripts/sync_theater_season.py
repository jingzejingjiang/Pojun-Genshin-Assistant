"""Manual & CLI Season Data Sync Tool for Genshin Imaginarium Theater (v0.3.1).

Supports:
1. Live sync from Snap.Metadata (`SnapHutaoRemasteringProject/Snap.Metadata`, MIT)
   `Genshin/CHS/RoleCombatSchedule.json` (--sync-snap).
2. Manual update from a remote JSON URL (--sync-url) or local JSON import (--import-json).
3. Listing installed seasons, manually selecting a season, or resetting to auto-latest.
"""

from __future__ import annotations

import argparse
import copy
import ipaddress
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.games.genshin_theater.season_db import (
    DEFAULT_SEASONS_DIR,
    SeasonData,
    SeasonDatabase,
)

SNAP_METADATA_CHS_API = (
    "https://api.github.com/repos/SnapHutaoRemasteringProject/Snap.Metadata/contents/Genshin/CHS"
)
SNAP_ROLE_COMBAT_SCHEDULE_URL = (
    "https://raw.githubusercontent.com/SnapHutaoRemasteringProject/Snap.Metadata/main/Genshin/CHS/RoleCombatSchedule.json"
)
# Verified against Snap.Metadata RoleCombatSchedule.json + HoYoverse official 7.2/7.3 facts
SNAP_ELEMENT_ID_MAP = {
    1: "Pyro",
    2: "Hydro",
    3: "Dendro",
    4: "Electro",
    5: "Anemo",
    7: "Cryo",
    8: "Geo",
}


def _is_loopback_host(host: str) -> bool:
    clean = host.strip().lower()
    if clean == "localhost" or clean.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(clean).is_loopback
    except ValueError:
        return False


def _validate_remote_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ""
    if not host:
        raise ValueError(f"Invalid URL (missing hostname): {url}")
    if scheme == "https":
        return url
    if scheme == "http" and _is_loopback_host(host):
        return url
    raise ValueError(f"Non-loopback URL must use https:// scheme: {url}")


def _resolve_proxies(proxy: str | None = None) -> dict[str, str]:
    if proxy:
        return {"http": proxy, "https": proxy}
    env_https = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    env_http = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    sys_proxies = urllib.request.getproxies()
    https_url = env_https or sys_proxies.get("https") or env_http or sys_proxies.get("http")
    http_url = env_http or sys_proxies.get("http") or env_https or sys_proxies.get("https")
    proxies: dict[str, str] = {}
    if http_url:
        proxies["http"] = http_url
    if https_url:
        proxies["https"] = https_url
    return proxies


def _build_opener(proxy: str | None = None) -> urllib.request.OpenerDirector:
    proxies = _resolve_proxies(proxy)
    handlers = []
    if proxies:
        handlers.append(urllib.request.ProxyHandler(proxies))
    opener = urllib.request.build_opener(*handlers)
    opener.addheaders = [
        (
            "User-Agent",
            "Mozilla/5.0 (compatible; Pojun-Genshin-Assistant/0.3.1; +https://github.com/jingzejingjiang/Pojun-Genshin-Assistant)",
        )
    ]
    return opener


def _merge_preserved_fields(incoming: SeasonData, prev: SeasonData | None) -> SeasonData:
    """Preserve manually calibrated season rule fields when updating from a partial payload."""
    if prev is None:
        return incoming
    return SeasonData(
        season_id=incoming.season_id,
        season_number=incoming.season_number or prev.season_number,
        version=incoming.version or prev.version,
        display_name=incoming.display_name or prev.display_name,
        elements=incoming.elements if incoming.elements else list(prev.elements),
        updated_at=incoming.updated_at or prev.updated_at,
        source=incoming.source or prev.source,
        opening_characters=(
            incoming.opening_characters
            if incoming.opening_characters
            else list(prev.opening_characters)
        ),
        special_guests=(
            incoming.special_guests if incoming.special_guests else list(prev.special_guests)
        ),
        mode_rules=incoming.mode_rules if incoming.mode_rules else copy.deepcopy(prev.mode_rules),
        roster_rules=(
            incoming.roster_rules if incoming.roster_rules else copy.deepcopy(prev.roster_rules)
        ),
        boss_schedule=(
            incoming.boss_schedule if incoming.boss_schedule else copy.deepcopy(prev.boss_schedule)
        ),
        arcana_challenges=(
            incoming.arcana_challenges
            if incoming.arcana_challenges
            else copy.deepcopy(prev.arcana_challenges)
        ),
        economy_rules=(
            incoming.economy_rules if incoming.economy_rules else copy.deepcopy(prev.economy_rules)
        ),
        stages=incoming.stages if incoming.stages else list(prev.stages),
        blessings=incoming.blessings if incoming.blessings else list(prev.blessings),
    )


def sync_from_json_file(
    json_path: str | Path,
    *,
    seasons_dir: str | Path = DEFAULT_SEASONS_DIR,
) -> SeasonData:
    """Import a normalized season JSON file into the local SeasonDatabase."""
    raw = json.loads(Path(json_path).read_text(encoding="utf-8-sig"))
    season = SeasonData.from_dict(raw)
    if not season.season_id:
        raise ValueError("Season JSON missing required 'season_id'")
    if not season.updated_at:
        season.updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    db = SeasonDatabase(seasons_dir=seasons_dir)
    existing = {s.season_id: s for s in db.list_seasons()}
    season = _merge_preserved_fields(season, existing.get(season.season_id))
    db.save_season(season)
    return season


def sync_from_url(
    url: str,
    *,
    seasons_dir: str | Path = DEFAULT_SEASONS_DIR,
    proxy: str | None = None,
    timeout: int = 20,
) -> SeasonData:
    """Download a normalized season JSON from a remote URL and persist it atomically."""
    _validate_remote_url(url)
    opener = _build_opener(proxy)
    with opener.open(url, timeout=timeout) as resp:
        raw = json.loads(resp.read().decode("utf-8-sig"))
    season = SeasonData.from_dict(raw)
    if not season.season_id:
        raise ValueError(f"Remote JSON from {url} missing 'season_id'")
    season.source = url
    season.updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    db = SeasonDatabase(seasons_dir=seasons_dir)
    existing = {s.season_id: s for s in db.list_seasons()}
    season = _merge_preserved_fields(season, existing.get(season.season_id))
    db.save_season(season)
    return season


def sync_from_snap_metadata(
    *,
    seasons_dir: str | Path = DEFAULT_SEASONS_DIR,
    proxy: str | None = None,
    recent_count: int = 4,
    timeout: int = 20,
) -> list[SeasonData]:
    """Sync the latest N official seasons from Snap.Metadata RoleCombatSchedule.json.

    Preserves all already-curated rule fields (opening_characters, special_guests,
    mode_rules, roster_rules, boss_schedule, arcana_challenges, economy_rules,
    stages, blessings, and custom display_name) for matching season_ids while
    updating official season_number, dates, and required elements.
    """
    opener = _build_opener(proxy)
    with opener.open(SNAP_ROLE_COMBAT_SCHEDULE_URL, timeout=timeout) as resp:
        items = json.loads(resp.read().decode("utf-8-sig"))
    if not isinstance(items, list):
        raise ValueError("Unexpected Snap.Metadata RoleCombatSchedule.json payload")

    db = SeasonDatabase(seasons_dir=seasons_dir)
    existing = {s.season_id: s for s in db.list_seasons()}
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Sort by Id ascending and take the most recent N schedules (skip future unreleased if > 1 month ahead? keep all recent)
    items_sorted = sorted(items, key=lambda x: int(x.get("Id", 0)))
    target_items = items_sorted[-recent_count:] if recent_count > 0 else items_sorted

    saved: list[SeasonData] = []
    for row in target_items:
        sid_num = int(row.get("Id", 0))
        begin = str(row.get("Begin", ""))
        season_id = begin[:7] if len(begin) >= 7 else f"S{sid_num}"
        elems = [SNAP_ELEMENT_ID_MAP.get(int(e), str(e)) for e in row.get("Elements", [])]
        prev = existing.get(season_id)
        incoming = SeasonData(
            season_id=season_id,
            season_number=sid_num,
            version=prev.version if (prev and prev.version) else "live",
            display_name=(
                prev.display_name
                if (prev and prev.display_name)
                else f"第{sid_num}期 · {season_id} ({'/'.join(elems)})"
            ),
            elements=elems,
            updated_at=now_iso,
            source=SNAP_ROLE_COMBAT_SCHEDULE_URL,
        )
        season = _merge_preserved_fields(incoming, prev)
        db.save_season(season)
        saved.append(season)
    return saved


def probe_snap_metadata_files(proxy: str | None = None, timeout: int = 15) -> list[str]:
    """Query Snap.Metadata CHS directory for RoleCombat / Monster metadata JSON filenames."""
    opener = _build_opener(proxy)
    with opener.open(SNAP_METADATA_CHS_API, timeout=timeout) as resp:
        entries = json.loads(resp.read().decode("utf-8"))
    if not isinstance(entries, list):
        return []
    return [
        str(e["name"])
        for e in entries
        if isinstance(e, dict)
        and isinstance(e.get("name"), str)
        and any(k in e["name"].lower() for k in ("rolecombat", "monster", "avatar", "tower"))
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync and select Imaginarium Theater season data")
    parser.add_argument("--seasons-dir", type=Path, default=DEFAULT_SEASONS_DIR)
    parser.add_argument("--list", action="store_true", help="List available seasons and active mode")
    parser.add_argument("--select", type=str, default=None, help="Manually lock a season_id (e.g. 2026-12)")
    parser.add_argument("--auto-latest", action="store_true", help="Reset to auto-latest season mode")
    parser.add_argument("--import-json", type=Path, default=None, help="Import a local season JSON file")
    parser.add_argument("--sync-url", type=str, default=None, help="Download and import a remote season JSON URL")
    parser.add_argument("--sync-snap", action="store_true", help="Sync latest seasons from Snap.Metadata")
    parser.add_argument("--recent", type=int, default=4, help="Number of recent Snap.Metadata seasons to sync")
    parser.add_argument("--probe-snap", action="store_true", help="Probe Snap.Metadata CHS RoleCombat/Monster files")
    parser.add_argument("--proxy", type=str, default=None, help="Optional HTTP/HTTPS proxy URL")
    args = parser.parse_args(argv)

    db = SeasonDatabase(seasons_dir=args.seasons_dir)

    if args.import_json:
        s = sync_from_json_file(args.import_json, seasons_dir=args.seasons_dir)
        print(f"Imported season {s.season_id} ({len(s.stages)} stages, {len(s.blessings)} blessings)")
        db.reload()

    if args.sync_url:
        s = sync_from_url(args.sync_url, seasons_dir=args.seasons_dir, proxy=args.proxy)
        print(f"Synced season {s.season_id} from {args.sync_url}")
        db.reload()

    if args.sync_snap:
        synced = sync_from_snap_metadata(
            seasons_dir=args.seasons_dir,
            proxy=args.proxy,
            recent_count=args.recent,
        )
        print(f"Synced {len(synced)} seasons from Snap.Metadata: {[s.season_id for s in synced]}")
        db.reload()

    if args.probe_snap:
        files = probe_snap_metadata_files(proxy=args.proxy)
        print("Snap.Metadata CHS matches:", files)

    if args.auto_latest:
        active = db.select_season(None)
        print(f"Mode: auto-latest -> {active.season_id} ({active.display_name})")
    elif args.select:
        active = db.select_season(args.select)
        print(f"Mode: manual -> {active.season_id} ({active.display_name})")

    if args.list or not any([args.import_json, args.sync_url, args.sync_snap, args.probe_snap, args.auto_latest, args.select]):
        active = db.get_active_season()
        mode = "auto-latest" if db.is_auto_latest else "manual"
        print(f"Active season: {active.season_id} [{mode}] ({active.display_name})")
        for s in db.list_seasons():
            mark = "*" if s.season_id == active.season_id else " "
            print(f"  {mark} {s.season_id} (S{s.season_number}, v{s.version}) - {len(s.stages)} stages, {len(s.blessings)} blessings")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
