"""Local, UID-bound inventory exports. Three populated sections do not prove game-wide coverage."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import uuid

from .local_good import _INCOMPLETE, _local, _MAX_SIZE, guest_character, owner_ids, search_dirs as _roots, validate_export

_GROUPS = ("characters", "weapons", "artifacts")
_NAME = re.compile(r"good|inventory|genshin.?data|irminsul|^yas[_.-]|^last_import|^snapshot", re.I)
_PART = re.compile(r"^(characters|weapons|artifacts)(?:[_-](?:uid[_-]?)?(\d{6,12}))?$", re.I)
_FOLDER = re.compile(r"^(?:inventory.?kamera.*|genshin.?data|goods?|exports?|output|yas|artiscan)$", re.I)
_UNTRUSTED = re.compile(r"enka|showcase|trial|friend.?support|展示柜|助演|试用", re.I)
_FIELDS = {
    "characters": ("key", "level", "constellation", "ascension", "element"),
    "weapons": ("key", "level", "ascension", "refinement", "location", "lock", "id"),
    "artifacts": ("setKey", "slotKey", "level", "rarity", "mainStatKey", "location", "lock",
                  "id", "totalRolls", "astralMark", "elixirCrafted"),
}
_MESSAGES = {
    "not_found": "未找到本地库存快照",
    "uid_mismatch": "库存快照 UID 与当前账号不符",
    "unbound": "库存文件没有账号归属，请手动绑定 UID",
    "invalid": "库存文件未通过校验或仍在写入",
    "partial": "未取得角色、武器和圣遗物三类库存，无法生成三类齐备的 GOOD",
    "ready": "已找到可直接读取的 GOOD",
    "convertible": "本地库存可转换为 GOOD",
    "generated": "已从本地库存生成 GOOD",
    "unchanged": "本地库存内容未变，已复用 GOOD",
}


def _folders(data, roots):
    seen = set()
    def visit(folder, depth):
        if folder in seen:
            return
        seen.add(folder)
        try:
            if not _local(folder) or not folder.is_dir():
                return
            yield folder
            if depth and folder != data:
                for child in folder.iterdir():
                    if (_FOLDER.fullmatch(child.name) or
                            folder == data / "imports" and re.fullmatch(r"[0-9]{6,12}", child.name)):
                        yield from visit(child, depth - 1)
        except OSError:
            return
    for root in roots:
        yield from visit(Path(root), 2)


def inventory_dirs(data_dir):
    """Existing local roots and known export folders for directory notifications."""
    data = Path(data_dir)
    return tuple(_folders(data, _roots(data)))


def _signature(path):
    info = path.stat()
    return (info.st_mtime_ns, info.st_size, info.st_ino, info.st_ctime_ns)


def _candidate(path, data):
    if path.suffix.lower() != ".json" or path.name.lower().startswith("good_snapshot_"):
        return False
    if not (_NAME.search(path.stem) or _PART.fullmatch(path.stem) or
            path.parent == data / "imports" or path.parent.parent == data / "imports"):
        return False
    return _local(path) and path.is_file()


def inventory_candidates(data_dir, *, search_dirs=None):
    """Discovery returns file metadata only. Generated copies never retrigger conversion."""
    data = Path(data_dir)
    folders = inventory_dirs(data) if search_dirs is None else _folders(data, search_dirs)
    result = []
    for folder in folders:
        try:
            for path in folder.iterdir():
                try:
                    if _candidate(path, data):
                        result.append((path, _signature(path)))
                except OSError:
                    continue
        except OSError:
            continue
    return sorted(result, key=lambda pair: (-pair[1][0], str(pair[0])))


def source_groups(entries):
    """Order by source mtime, considering sibling exports when the last part arrives."""
    siblings = {}
    for path, signature in entries:
        part = _PART.fullmatch(path.stem)
        if part:
            key = path.parent, path.stem[len(part[1]):].lower()
            siblings.setdefault(key, {}).setdefault(part[1].lower(), (path, signature))
    emitted = set()
    for path, signature in entries:
        part = _PART.fullmatch(path.stem)
        if part:
            key = path.parent, path.stem[len(part[1]):].lower()
            if key not in emitted and len(siblings[key]) == len(_GROUPS):
                emitted.add(key)
                yield tuple(siblings[key].values())
        yield ((path, signature),)


def _read(path, signature, uid, data, part, explicit):
    if _INCOMPLETE.search(path.stem):
        return "invalid", None
    if not 0 < signature[1] <= _MAX_SIZE or not (_local(path) if explicit else _candidate(path, data)):
        return "invalid", None
    with path.open("rb") as stream:
        raw = stream.read(signature[1] + 1)
    if len(raw) != signature[1] or _signature(path) != signature:
        return "invalid", None
    obj = json.loads(raw.decode("utf-8-sig"))
    if part and isinstance(obj, list):
        obj = {part[1].lower(): obj}
    if not isinstance(obj, dict):
        return "invalid", None
    content = obj.get("inventory", obj)
    if not isinstance(content, dict):
        return "invalid", None
    owners = owner_ids(path, obj, data=data) | owner_ids(path, content, data=data)
    if part and part[2]:
        owners.add(part[2])
    if not owners and not explicit:
        return "unbound", None
    if owners and owners != {uid}:
        return "uid_mismatch", None
    for node in (obj, content):
        if (node.get("showAvatarInfoList") or node.get("avatarInfoList") or node.get("partial")
                or node.get("complete") is False or _UNTRUSTED.search(str(node.get("source", "")))):
            return "partial", None
        if node.get("source") == "Pojun-Genshin-Assistant":
            return "not_found", None
        if node.get("format") not in (None, "GOOD") or node.get("version", 3) not in (1, 2, 3):
            return "invalid", None
    if part and sum(bool(content.get(k)) for k in _GROUPS) == 1:
        return "part", content.get(part[1].lower())
    if not all(content.get(k) for k in _GROUPS):
        return "partial", None
    status = "ready" if (obj is content and obj.get("format") == "GOOD"
                         and obj.get("version") in (2, 3)) else "convertible"
    return status, content


def _keep(row, keys):
    if not isinstance(row, dict):
        raise ValueError("invalid item")
    out = {k: row[k] for k in keys if k in row}
    if any(isinstance(v, (dict, list)) for v in out.values()):
        raise ValueError("invalid field")
    return out


def _convert(inventory):
    # Explicit field allowlist. No account metadata, images, or arbitrary source fields.
    target = dict(format="GOOD", version=3, source="local-inventory-snapshot")
    for group in _GROUPS:
        rows = inventory[group]
        if not isinstance(rows, list) or not rows:
            raise ValueError("empty section")
        target[group] = []
        for row in rows:
            clean = _keep(row, _FIELDS[group])
            if group == "characters":
                if guest_character(row):
                    raise ValueError("unowned character")
                if "talent" in row:
                    clean["talent"] = _keep(row["talent"], ("auto", "skill", "burst"))
            elif group == "artifacts":
                for key in ("substats", "unactivatedSubstats"):
                    if key in row:
                        clean[key] = [_keep(s, ("key", "value", "initialValue")) for s in row[key]]
            target[group].append(clean)
    return target


def _result(status, path=None, payload=None):
    return dict(status=status, path=path, message=_MESSAGES[status],
                counts={k: len(payload[k]) if payload else 0 for k in _GROUPS})


def _prepare(data, uid, status, path, inventory, write):
    payload = _convert(inventory)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False,
                     separators=(",", ":")).encode("utf-8")
    if len(raw) > _MAX_SIZE:
        return _result("invalid")
    checked, _ = validate_export(path, payload, uid, raw, explicit=True, data=data)
    if checked != "ok":
        return _result(checked)
    if status == "ready":
        return _result("ready", path, payload)
    if not write:
        return _result("convertible", payload=payload)
    folder = data / "imports" / uid
    for parent in (data, folder.parent, folder):
        if parent.exists() and not _local(parent):
            return _result("invalid")
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()[:24]
    dest = folder / f"GOOD_snapshot_{digest}.json"
    if dest.exists():
        if not _local(dest) or dest.stat().st_size != len(raw) or dest.read_bytes() != raw:
            return _result("invalid")
        return _result("unchanged", dest, payload)
    # A partially written file has no .json extension and cannot be auto-imported.
    temp = folder / f".{uuid.uuid4().hex}.tmp"
    try:
        with temp.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, dest)
    except Exception:
        if temp.exists():
            try:
                temp.unlink()
            except OSError:
                pass
        raise
    return _result("generated", dest, payload)


def generate_inventory_good(data_dir, uid, *, search_dirs=None, write=True, entries=None, explicit=False):
    """Find the newest UID-bound three-section inventory; never read or write accounts.db."""
    data, uid = Path(data_dir), str(uid).strip()
    if not re.fullmatch(r"[0-9]{6,12}", uid):
        return _result("invalid")
    if explicit and (entries is None or len(entries) != 1):
        return _result("invalid")
    if entries is None:
        entries = inventory_candidates(data, search_dirs=search_dirs)
    failure = None
    parts = {}
    for path, signature in entries:
        try:
            part = _PART.fullmatch(path.stem)
            status, payload = _read(path, signature, uid, data, part, explicit)
            if status == "part":
                # Combine only the three sibling files of the same naming scheme.
                group = part[1].lower()
                key = path.parent, path.stem[len(group):].lower()
                bundle = parts.setdefault(key, {})
                if not payload:
                    status = "partial"
                else:
                    bundle[group] = payload
                    if len(bundle) < 3:
                        failure = failure or "partial"
                        continue
                    payload, status = bundle, "convertible"
            if status in ("ready", "convertible"):
                return _prepare(data, uid, status, path, payload, write)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            status = "invalid"
        failure = failure or status
    return _result(failure or "not_found")
