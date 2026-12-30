"""Read local inventory exports only. No game process, web APIs or login state."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
import time
from pathlib import Path

from .good_importer import parse_good_payload

_MAX_SIZE = 32 * 1024 * 1024
_FILE = re.compile(r"good|irminsul|genshin|inventory.?kamera|last_import|characters?|roster|^yas[_.-]|mona|角色|原神|^enka[_.-]|^hoyolab[_.-]|^battle[_.-]?record", re.I)
_PRIVATE = re.compile(r"auth|token|credential|password|api.?key|cookie|login|config|secret|session|凭据|密码", re.I)
_TOOLS = ("Irminsul", "BetterGI", "yas", "Snap.Hutao", "Hutao", "Starward", "InventoryKamera")
_INCOMPLETE = re.compile(r"(?:^|[._-])(?:tmp|temp|partial|incomplete|part|未完成)(?:[._-]|$)", re.I)


_GUEST_TAGS = frozenset(("trial", "trial_opening", "friend_support", "borrowed", "试用", "助演"))


def guest_character(row):
    """Check ownership before conversion drops per-character flags and tags."""
    if any(row.get(key) for key in ("trial", "isTrial", "is_friend_support", "isSupport",
                                    "isFriendSupport", "borrowed", "isBorrowed")):
        return True
    tags = row.get("tags") or ()
    if isinstance(tags, str):
        tags = (tags,)
    return any(str(tag).strip().casefold() in _GUEST_TAGS for tag in tags)


def search_dirs(data: Path):
    yield data / "imports"
    yield data
    yield data.parent / "tools" / "irminsul"
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    for folder in ("Downloads", "Desktop", "Documents"):
        yield home / folder
    for root in ("LOCALAPPDATA", "APPDATA"):
        if os.environ.get(root):
            for tool in _TOOLS:
                yield Path(os.environ[root]) / tool


def _local(path):
    return not _PRIVATE.search(path.name) and _local_path(path)


def _local_path(path):
    if str(path).startswith(("\\\\", "//")):
        return False
    info = path.lstat()
    # Skip symlinks, junctions and online-only cloud files.
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x441400)


def candidates(data, good_path=None, dirs=None):
    """Only named exports outside the dedicated imports folder. No broad recursive search."""
    def files(folder, depth):
        try:
            if not _local(folder) or not folder.is_dir():
                return
            for path in folder.iterdir():
                dedicated = folder == data / "imports" or (
                    folder.parent == data / "imports" and re.fullmatch(r"[0-9]{6,12}",folder.name))
                if path.suffix.lower() == ".json" and (dedicated or _FILE.search(path.name)):
                    yield path
                elif depth and folder == data / "imports" and re.fullmatch(r"[0-9]{6,12}",path.name):
                    yield from files(path, depth - 1)
                elif depth and folder != data and (_FILE.search(path.name) or path.name.lower() in
                                {"export", "exports", "hutao", "bettergi", "yas", "starward"}):
                    yield from files(path, depth - 1)
        except OSError:
            return

    pool = ([Path(good_path)] if good_path else
            (p for d in (search_dirs(data) if dirs is None else dirs) for p in files(Path(d), 1)))
    found = {}
    for path in pool:
        try:
            if path.suffix.lower() != ".json" or not _local(path) or not path.is_file():
                continue
            info = path.stat()
            found[path] = (info.st_mtime_ns, info.st_size, info.st_ino, info.st_ctime_ns)
        except OSError:
            continue
    return sorted(found.items(), key=lambda item: item[1][0], reverse=True)


def import_sources(data, good_path=None, dirs=None):
    """One fingerprint for the watcher and importer; never rank a converted copy by write time."""
    if good_path:
        return candidates(data, good_path=good_path)
    from .inventory_snapshot import inventory_candidates
    roots = tuple(search_dirs(data) if dirs is None else dirs)
    sources = dict(candidates(data, dirs=roots))
    sources.update(inventory_candidates(data, search_dirs=roots))
    return sorted(((p, sig) for p, sig in sources.items()
                   if not re.fullmatch(r"GOOD_snapshot_[a-f0-9]{24}\.json", p.name, re.I)),
                  key=lambda item: (-item[1][0], str(item[0])))


def load_source(data, group, uid, *, explicit=False):
    """Use native GOOD directly. Convert only the selected legacy or split snapshot."""
    from .inventory_snapshot import generate_inventory_good, _signature
    path, signature = group[0]
    if len(group) == 1:
        status, candidate = load_export(path, signature, uid, explicit=explicit, data=data)
        if candidate or status in ("uid_mismatch", "unbound", "not_found"):
            return status, candidate, path
    result = generate_inventory_good(data, uid, entries=group, explicit=explicit)
    output = result["path"]
    if output is None:
        status = result["status"] if result["status"] in ("unbound", "uid_mismatch") else "invalid"
        return status, None, path
    status, candidate = load_export(output, _signature(output), uid, data=data)
    return status, candidate, output


def owner_ids(path, payload, *, data=None):
    ids = set()
    records = [payload, payload.get("account"), payload.get("playerInfo"), payload.get("metadata")]
    for group in ("characters", "roster", "weapons", "artifacts"):
        if isinstance(payload.get(group), list):
            records.extend(payload[group])
    for record in records:
        if isinstance(record, dict):
            for field in ("uid", "UID", "gameUid", "game_uid", "playerUid"):
                if field in record:
                    ids.add(str(record[field]).strip())
    # Avoid interpreting timestamps such as GOOD_20261229.json as account numbers.
    ids.update(re.findall(r"(?i)(?:uid|last_import)[_-]?([0-9]{6,12})(?![0-9])", path.stem))
    if data and path.parent.parent == data / "imports" and re.fullmatch(r"[0-9]{6,12}",path.parent.name):
        ids.add(path.parent.name)
    # An unlabeled Unix timestamp is not ownership evidence. Only accept
    # whole UID stems or well-known export prefixes as implicit bindings.
    match = re.fullmatch(r"(?i)(?:(?:good|characters?|roster|irminsul|yas)[_-]?)?([0-9]{9,10})",path.stem)
    if not match:
        if payload.get("source") == "Pojun-Genshin-Assistant":
            # save_good_export keeps UID out of the JSON. Only its exact
            # GOOD_<UID>_<time_ns> filename binds an otherwise anonymous backup.
            match = re.fullmatch(r"(?i)GOOD_([0-9]{6,12})_[0-9]{19}", path.stem)
        else:
            match = re.match(r"(?i)^(?:good|characters?|roster|irminsul|yas)[_-]([0-9]{9,10})[_-]",path.stem)
    if match:
        ids.add(match[1])
    return ids


class ExportChanges:
    """Consume Windows directory notifications during existing hub/UID checks.

    No timer or extra service. Only rescan names and metadata on directory changes.
    """
    def __init__(self, data):
        self.data = Path(data)
        self._lock = threading.Lock()
        self._handles = {}
        self._snapshot = None
        self._revision = 0
        self._closed = False
        self._fallback_after = 0.
        self._api = None
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes as w
            api = ctypes.WinDLL("kernel32")
            api.FindFirstChangeNotificationW.argtypes = (w.LPCWSTR, w.BOOL, w.DWORD)
            api.FindFirstChangeNotificationW.restype = w.HANDLE
            api.FindNextChangeNotification.argtypes = (w.HANDLE,)
            api.FindCloseChangeNotification.argtypes = (w.HANDLE,)
            api.WaitForSingleObject.argtypes = (w.HANDLE, w.DWORD)
            self._invalid = w.HANDLE(-1).value
            self._api = api

    def _arm(self):
        api = self._api
        for folder in search_dirs(self.data):
            if folder in self._handles:
                continue
            try:
                if not _local(folder) or not folder.is_dir():
                    continue
            except OSError:
                continue
            # File/dir names, file size and last write. The data root also
            # covers imports/ when that directory is created after startup.
            # The data root is noisy (HUD logs, captures). Imports get their
            # own recursive handle; only direct data files matter here.
            handle = api.FindFirstChangeNotificationW(str(folder), folder != self.data, 0x1b)
            if handle and handle != self._invalid:
                self._handles[folder] = handle

    def revision(self):
        with self._lock:
            if self._closed:
                return self._revision
            api = self._api
            dirty = self._snapshot is None or not api
            if api:
                for folder,handle in list(self._handles.items()):
                    if api.WaitForSingleObject(handle,0) == 258:  # WAIT_TIMEOUT
                        continue
                    dirty = True
                    if not api.FindNextChangeNotification(handle):
                        api.FindCloseChangeNotification(handle)
                        del self._handles[folder]
                if dirty or not self._handles:
                    self._arm()
            if dirty or not self._handles:
                if not self._handles:
                    now = time.monotonic()
                    if now < self._fallback_after:
                        return self._revision
                    self._fallback_after = now + 1.
                snapshot = tuple(import_sources(self.data))
                if snapshot != self._snapshot:
                    self._snapshot = snapshot
                    self._revision += 1
            return self._revision

    def close(self):
        with self._lock:
            self._closed = True
            for handle in self._handles.values():
                self._api.FindCloseChangeNotification(handle)
            self._handles.clear()


def load_export(path, signature, uid, *, explicit=False, data=None):
    if not 0 < signature[1] <= _MAX_SIZE:
        return "invalid", None
    with path.open("rb") as stream:
        raw = stream.read(_MAX_SIZE + 1)
    info = path.stat()
    if len(raw) != signature[1] or signature != (info.st_mtime_ns, info.st_size, info.st_ino, info.st_ctime_ns):
        return "invalid", None
    payload = json.loads(raw.decode("utf-8-sig"))
    return validate_export(path, payload, uid, raw, explicit=explicit, data=data)


def validate_export(path, payload, uid, raw, *, explicit=False, data=None):
    if (not isinstance(payload, dict) or payload.get("partial") or payload.get("complete") is False
            or _INCOMPLETE.search(path.stem)):
        return "invalid", None
    ids = owner_ids(path, payload, data=data)
    if ids and ids != {uid}:
        return "uid_mismatch", None
    if data is not None and "format" not in payload and (
            "avatarInfoList" in payload or isinstance(payload.get("data"), dict) and
            isinstance(payload["data"].get("list"), list)):
        return local_detail(data, uid, payload)
    if not ids and not explicit:
        return "unbound", None
    if not explicit and payload.get("source") == "Pojun-Genshin-Assistant":
        return "not_found", None
    if not explicit and (payload.get("showAvatarInfoList") or payload.get("avatarInfoList")
                         or re.search(r"enka|showcase|展示柜", str(payload.get("source", "")), re.I)):
        return "invalid", None
    if "format" not in payload:
        # Support a local character-only export with key/name and level.
        rows = payload.get("characters", payload.get("roster"))
        if not isinstance(rows, list) or not rows or payload.get("weapons") or payload.get("artifacts"):
            return "invalid", None
        if not all(isinstance(row,dict) for row in rows):
            return "invalid", None
        payload = dict(format="GOOD", version=3, source="local-characters", characters=[
            dict(row, key=row.get("key") or row.get("name")) for row in rows])
    for row in payload.get("characters", []):
        if (not isinstance(row, dict) or not isinstance(row.get("key"), str)
                or guest_character(row)):
            return "invalid", None
    result = parse_good_payload(payload)
    if not result.is_valid or not (result.characters or result.weapons or result.artifacts):
        return "invalid", None
    if len({c.key for c in result.characters}) != len(result.characters):
        return "invalid", None
    for group in (result.weapons, result.artifacts):
        item_ids = [item.source_id for item in group if item.source_id is not None]
        if len(item_ids) != len(set(item_ids)):
            return "invalid", None
    return "ok", (payload, hashlib.sha256(raw).hexdigest())


def local_detail(data, uid, payload):
    """Convert an already saved detail document. Never request a website."""
    from .showcase_sync import _export
    try:
        proof = {str(row[field]) for row in (payload, payload.get("role"), payload.get("data"))
                 if isinstance(row, dict) for field in ("uid", "role_id", "game_uid", "gameUid")
                 if field in row}
        if not proof:
            return "unbound", None
        if proof != {uid}:
            return "uid_mismatch", None
        if payload.get("retcode", 0) != 0:
            return "invalid", None
        if "avatarInfoList" in payload:
            from .showcase_good import convert
            rows = payload["avatarInfoList"]
            if any(guest_character(row) for row in rows):
                return "invalid", None
            document = dict(convert(payload, uid), uid=uid, scope="equipped_showcase")
        else:
            from .record_good import convert
            record = payload["data"]
            rows = record["list"]
            if any(guest_character(row) or guest_character(row.get("base") or {}) for row in rows):
                return "invalid", None
            document = convert([dict(row, property_map=record.get("property_map", {}))
                                for row in rows], uid)
        _, candidate = _export(Path(data), uid, document)
        return "ok", candidate
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError, OSError):
        return "invalid", None


def merge_inventory(base, incoming):
    """Union by character key and stable item ID; retain multiplicity of identical loose items."""
    by_key = {c["key"]: c for c in base["characters"]}
    for row in incoming.get("characters") or []:
        key = row["key"].strip()
        old = by_key.get(key, {})
        updated = {**old, **row, "key": key}
        for field in ("level", "constellation", "ascension"):
            updated[field] = max(int(old.get(field, 0)), int(row.get(field, 0)))
        talents = {**old.get("talent", {})}
        for field, value in row.get("talent", {}).items():
            talents[field] = max(int(talents.get(field, 1)), int(value))
        updated["talent"] = talents
        if old.get("element") and not updated.get("element"):
            updated["element"] = old["element"]
        by_key[key] = updated
    base["characters"] = list(by_key.values())
    for group in ("weapons", "artifacts"):
        entries = base[group]
        # Recheck after account-specific aliases have been resolved. Only
        # conflicts within the new scan are invalid. A later scan may swap gear.
        occupied = set()
        for item in incoming.get(group) or []:
            owner = item.get("location")
            if not owner:
                continue
            slot = (owner, item.get("slotKey") if group == "artifacts" else None)
            if slot in occupied:
                raise ValueError("同一角色的装备位置冲突，请核对导出文件")
            occupied.add(slot)

        def identity(item):
            if item.get("id") is not None:
                return ("id", str(item["id"]))
            if item.get("location"):
                return ("equipped", item["location"], item.get("slotKey"), item.get("key") or item.get("setKey"))
            # Re-exports spell out implicit defaults. Normalize them before
            # counting duplicate items without a scanner-provided ID.
            defaults = {"location": "", "lock": False}
            if group == "weapons":
                defaults.update(ascension=0, refinement=1)
            else:
                defaults["substats"] = []
            return ("loose", json.dumps({**defaults, **item}, sort_keys=True))

        slots = {}
        for i, item in enumerate(entries):
            slots.setdefault(identity(item), []).append(i)
        equipped = {(item.get("location"), item.get("slotKey")): i
                    for i, item in enumerate(entries) if item.get("location")}
        for item in incoming.get(group) or []:
            indices = slots.get(identity(item))
            index = indices.pop() if indices else len(entries)
            slot = (item.get("location"), item.get("slotKey"))
            if slot[0]:
                old = equipped.get(slot)
                if old is not None and old != index and entries[old].get("location") == slot[0]:
                    entries[old]["location"] = ""
                equipped[slot] = index
            if index < len(entries):
                # A present GOOD row with no location is unequipped. Retain
                # items absent from the batch, never their previous owner here.
                merged_item = {**entries[index], "location": "", **item}
                if group == "artifacts" and "unactivatedSubstats" not in item:
                    merged_item.pop("unactivatedSubstats", None)
                entries[index] = merged_item
            else:
                entries.append(item)
    return base
