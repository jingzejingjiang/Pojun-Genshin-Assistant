"""Synthetic offline conversion. No game, website, external tool or real account."""
import json
import os

import pytest

from pojun.games.genshin_theater.account_store import AccountStore
from pojun.importers.inventory_snapshot import generate_inventory_good, inventory_candidates


UID = "123456789"
OTHER = "987654321"


@pytest.fixture
def inventory():
    return dict(characters=[dict(key="Alpha", level=90, constellation=2, ascension=6,
                                 talent=dict(auto=8, skill=9, burst=10))],
                weapons=[dict(key="TestSword", level=80, refinement=4, ascension=5,
                              location="Alpha", lock=True, id="w1")],
                artifacts=[dict(setKey="TestSet", slotKey="flower", rarity=5, level=20,
                                mainStatKey="hp", location="Alpha", lock=True,
                                substats=[dict(key="critRate_", value=6.2, initialValue=3.1)])])


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8-sig")


def generate(data, **kwargs):
    return generate_inventory_good(data, UID, search_dirs=[data / "imports"], **kwargs)


@pytest.mark.parametrize("version", [2, 3])
def test_direct_good_unchanged(tmp_path, inventory, version):
    path = tmp_path / "imports" / UID / "GOOD.json"
    save(path, dict(format="GOOD", version=version, **inventory))
    before = path.read_bytes()
    result = generate(tmp_path)
    assert result["status"] == "ready" and result["path"] == path
    assert list(path.parent.iterdir()) == [path]
    assert path.read_bytes() == before


@pytest.mark.parametrize("source", ["v1", "raw", "nested", "split"])
def test_convert_and_reuse_without_self_triggering(tmp_path, inventory, source):
    root = tmp_path / "imports" / UID
    if source == "split":
        for key, rows in inventory.items():
            save(root / f"{key}.json", rows)
    else:
        raw = inventory.copy()
        if source == "v1":
            raw.update(format="GOOD", version=1)
        if source == "nested":
            raw = {"inventory": raw}
        raw.update(notes="discard-me", image="discard-me", uid=UID)
        save(root / "Inventory.json", raw)
    before = inventory_candidates(tmp_path, search_dirs=[root])
    assert generate(tmp_path, write=False)["status"] == "convertible"
    result = generate(tmp_path, entries=before)
    assert result["status"] == "generated"
    assert result["counts"] == dict(characters=1, weapons=1, artifacts=1)
    dest = result["path"]
    assert dest.parent == root and not (tmp_path / "accounts.db").exists()
    output = dest.read_text(encoding="utf-8")
    assert UID not in output and "discard-me" not in output
    assert json.loads(output) == dict(format="GOOD", version=3, source="local-inventory-snapshot", **inventory)
    assert inventory_candidates(tmp_path, search_dirs=[root]) == before
    assert generate(tmp_path)["status"] == "unchanged"
    store = AccountStore(tmp_path / "accounts.db")
    imp = store.auto_import_good(uid=UID, search_dirs=[root])
    assert imp["counts"] == result["counts"]
    assert store.export_account_good(UID)["weapons"][0]["key"] == "TestSword"
    assert store.auto_import_good(uid=OTHER, search_dirs=[root])["status"] == "uid_mismatch"


@pytest.mark.parametrize("bad,status", [
    ("anonymous", "unbound"), ("mixed", "uid_mismatch"), ("trial", "invalid"),
    ("enka", "partial"), ("empty", "partial"), ("malformed", "invalid"),
    ("unverified", "partial"), ("unsupported", "invalid")])
def test_no_conversion_for_untrusted_snapshots(tmp_path, inventory, bad, status):
    path = tmp_path / "imports" / "inventory.json"
    if bad != "anonymous":
        inventory["uid"] = UID
    if bad == "mixed":
        inventory["weapons"][0]["uid"] = OTHER
    if bad == "trial":
        inventory["characters"][0]["isTrial"] = True
    if bad == "enka":
        inventory["source"] = "Enka.Network"
    if bad == "empty":
        inventory["artifacts"] = []
    if bad == "malformed":
        inventory["weapons"][0]["level"] = 999
    if bad == "unverified":
        inventory["complete"] = False
    if bad == "unsupported":
        inventory["format"] = "other"
    save(path, inventory)
    assert generate(tmp_path)["status"] == status
    assert not (path.parent / UID).exists()


def test_cannot_join_across_accounts_or_over_stale_metadata(tmp_path, inventory):
    root = tmp_path / "imports"
    for key, rows in inventory.items():
        save(root / (OTHER if key == "artifacts" else UID) / (key + ".json"), rows)
    assert generate(tmp_path)["path"] is None
    save(root / UID / "artifacts.json", inventory["artifacts"])
    before = inventory_candidates(tmp_path, search_dirs=[root])
    save(root / UID / "weapons.json", [])
    assert generate(tmp_path, entries=before)["path"] is None
    assert not list(root.rglob("GOOD_snapshot*"))


def test_named_files_only_and_export_subdirectory(tmp_path, inventory):
    folder = tmp_path / "Downloads"
    save(folder / "InventoryKamera" / "exports" / "GOOD.json", dict(uid=UID, **inventory))
    save(folder / "GOOD_credentials.json", {})
    save(folder / "private.json", {})
    saved = inventory_candidates(tmp_path, search_dirs=[folder])
    assert len(saved) == 1 and saved[0][0].name == "GOOD.json"
    assert generate_inventory_good(tmp_path, UID, entries=saved)["status"] == "generated"


def test_account_auto_uses_source_dates_not_generated_copy_time(tmp_path, inventory):
    folder = tmp_path / "imports" / UID
    old = folder / "inventory.json"
    save(old, inventory)
    os.utime(old, (100, 100))
    store = AccountStore(tmp_path / "accounts.db")
    def sync():
        return store.auto_import_good(uid=UID, search_dirs=[folder], include_path=True)
    result = sync()
    generated = result["selected_path"]
    assert generated.name.startswith("GOOD_snapshot_")
    assert sync()["status"] == "unchanged"
    newer = folder / "GOOD.json"
    save(newer, dict(format="GOOD", version=3, characters=[dict(key="Beta", level=85)]))
    os.utime(newer, (200, 200))
    assert generated.stat().st_mtime > newer.stat().st_mtime
    assert sync()["selected_path"] == newer
    assert {c.key for c in store.get_account(UID).characters} == {"Alpha", "Beta"}
    assert sync()["status"] == "unchanged"


@pytest.mark.parametrize("wrapped", [True, False])
def test_directory_revision_and_last_part_trigger_whole_batch(tmp_path, inventory, monkeypatch, wrapped):
    from pojun.importers import local_good

    folder = tmp_path / "imports" / UID
    folder.mkdir(parents=True)
    monkeypatch.setattr(local_good, "search_dirs", lambda data: [data, data / "imports"])
    clock = [1.]
    monkeypatch.setattr(local_good.time, "monotonic", lambda: clock[0])
    changes = local_good.ExportChanges(tmp_path)
    store = AccountStore(tmp_path / "accounts.db")
    try:
        prev = changes.revision()
        for i, (name, rows) in enumerate(inventory.items(), 1):
            source = folder / f"{name}.json"
            if wrapped:
                body = dict(format="GOOD", version=3, characters=[], weapons=[], artifacts=[])
                body[name] = rows
            else:
                body = rows
            save(source, body)
            os.utime(source, (i * 100, i * 100))
            clock[0] += 2
            current = changes.revision()
            assert current > prev
            prev = current
            result = store.auto_import_good(uid=UID, modified_after=i*100 - 1, include_path=True)
        assert result["status"] == "imported"
        assert result["counts"] == dict(characters=1, weapons=1, artifacts=1)
        assert result["selected_path"].name.startswith("GOOD_snapshot_")
        clock[0] += 2
        assert changes.revision() == prev
        assert store.auto_import_good(uid=UID)["status"] == "unchanged"
    finally:
        changes.close()


def test_explicit_legacy_selection_and_anonymous_auto_isolation(tmp_path, inventory):
    source = tmp_path / "Downloads" / "GOOD.json"
    save(source, dict(format="GOOD", version=1, **inventory))
    store = AccountStore(tmp_path / "accounts.db")
    assert store.auto_import_good(uid=UID, search_dirs=[source.parent])["status"] == "unbound"
    assert not store.get_account(UID)
    assert store.auto_import_good(uid=UID, good_path=source)["status"] == "imported"
    assert store.auto_import_good(uid=OTHER, search_dirs=[tmp_path / "imports"])["status"] == "not_found"


def test_bad_snapshot_cannot_replace_newest_valid_or_import_showcase(tmp_path, inventory):
    root = tmp_path / "imports" / UID
    store = AccountStore(tmp_path / "accounts.db")
    source = root / "inventory.json"
    save(source, dict(format="GOOD", version=3, source="Enka", **inventory))
    assert store.auto_import_good(uid=UID, search_dirs=[root])["status"] == "invalid"
    assert store.get_account(UID) is None
    save(root / "GOOD.json", dict(format="GOOD", version=3, characters=[dict(key="Beta", level=79)]))
    os.utime(root / "GOOD.json", (123, 123))
    result = store.auto_import_good(uid=UID, search_dirs=[root], include_path=True)
    assert result["selected_path"].name == "GOOD.json"
    assert result["counts"] == dict(characters=1, weapons=0, artifacts=0)
