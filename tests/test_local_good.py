"""Only synthetic files and isolated SQLite databases, with no network or game access."""
import json
import os
from unittest.mock import patch

import pytest

from pojun.games.genshin_theater.account_store import AccountStore, RosterCharacter
from pojun.importers.local_good import candidates

UID = "100222333"
OTHER = "100444555"


@pytest.fixture
def setup(tmp_path):
    store = AccountStore(tmp_path / "accounts.db")
    def sync(**kwargs):
        return store.auto_import_good(uid=UID, search_dirs=[tmp_path], **kwargs)
    return store, sync


def write(path, **fields):
    path.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8-sig")


def test_newest_matching_file_wins_and_unrelated_names_are_ignored(tmp_path, setup):
    store, sync = setup
    assert sync()["status"] == "not_found"
    candidate = tmp_path / "GOOD.json"
    write(candidate, uid=UID, format="GOOD", version=3, characters=[dict(key="Alpha", level=85)])
    os.utime(candidate, (100, 100))
    write(tmp_path / f"GOOD_{OTHER}.json", uid=UID, characters=[dict(key="Bad", level=90)])
    write(tmp_path / "characters.json", uid=OTHER, characters=[dict(key="Other", level=90)])
    write(tmp_path / "good_token.json", uid=UID, characters=[dict(key="Secret", level=90)])
    assert len(candidates(tmp_path, dirs=[tmp_path])) == 3
    assert sync()["status"] == "imported"
    assert [c.key for c in store.get_account(UID).characters] == ["Alpha"]
    assert store.get_account(OTHER) is None
    with patch("pojun.importers.local_good.load_export", side_effect=AssertionError):
        assert sync()["status"] == "unchanged"
    os.utime(candidate, None)
    other = AccountStore(store.db_path)
    with patch("pojun.importers.good_importer.write_import_rows", side_effect=AssertionError):
        assert other.auto_import_good(uid=UID, search_dirs=[tmp_path])["status"] == "unchanged"


def test_unbound_needs_explicit_path_and_conflicting_uid_never_imports(tmp_path, setup):
    store, sync = setup
    file = tmp_path / "GOOD.json"
    write(file, format="GOOD", version=2, characters=[dict(key="Alpha", level=81)])
    assert sync()["status"] == "unbound"
    assert not store.get_account(UID)
    assert sync(good_path=file)["changed"]
    write(file, uid=OTHER, characters=[dict(name="Beta", level=86)])
    assert sync(good_path=file)["status"] == "uid_mismatch"
    assert [c.key for c in store.get_account(UID).characters] == ["Alpha"]


def test_import_does_not_assign_a_carry_by_name_or_investment(tmp_path, setup):
    store,sync=setup
    write(tmp_path/"GOOD.json",uid=UID,format="GOOD",version=3,characters=[
        dict(key=name,level=90,constellation=6,talent=dict(auto=10,skill=10,burst=10))
        for name in ("Arlecchino","UnknownActor")])
    assert sync()["counts"]["characters"]==2
    assert not any(c.is_carry for c in store.get_account(UID).characters)


def test_launcher_does_not_invent_a_uid_or_use_an_unrelated_export(tmp_path, setup, monkeypatch):
    from pojun.launcher_ui import TheaterLauncherHub
    from unittest.mock import Mock
    launcher = TheaterLauncherHub.__new__(TheaterLauncherHub)
    launcher.store = store = setup[0]
    launcher.var_uid = launcher.var_friend = Mock()
    launcher.var_uid.get.return_value = ""
    launcher._refresh_all = Mock()
    monkeypatch.setattr("pojun.importers.local_good.search_dirs",lambda _: [tmp_path])
    write(tmp_path/"GOOD.json",uid=OTHER,characters=[dict(key="Other",level=90)])
    with patch("pojun.launcher_ui.messagebox"):
        launcher._auto_discover_good()
        assert not store.list_accounts()
        store.set_active_uid(UID)
        launcher._auto_discover_good()
        assert not store.get_account(UID)
        write(tmp_path/"GOOD.json",uid=UID,characters=[dict(key="Alpha",level=90)])
        launcher._auto_discover_good()
        assert [c.key for c in store.get_account(UID).characters] == ["Alpha"]


def test_picker_rejects_nested_conflict_and_preserves_inventory(tmp_path,setup):
    store,_=setup
    store.import_selected_good(UID,dict(format="GOOD",version=3,
        characters=[dict(key="Alpha",level=89)],weapons=[dict(key="Sword",level=80)]))
    with pytest.raises(ValueError,match="UID"):
        store.import_selected_good(UID,dict(uid=UID,metadata=dict(uid=OTHER),
                                           characters=[dict(key="Beta",level=80)]))
    counts,_=store.import_selected_good(UID,dict(characters=[dict(key="Gamma",level=80)]))
    assert counts==dict(characters=2,weapons=1,artifacts=0)
    assert store.get_account(OTHER) is None


def test_partial_merge_preserves_inventory_profile_and_active_account(tmp_path, setup):
    store, sync = setup
    store.refresh_account_on_login(uid=UID, nickname="Test", friend_support_key="Friend",
                                   characters=[RosterCharacter(key="Trial", level=80, tags=("trial_opening",))])
    store.set_active_uid(OTHER)
    path = tmp_path / f"GOOD_{UID}.json"
    artifact = dict(setKey="TestSet", slotKey="flower", level=20, rarity=5,
                    mainStatKey="hp", location="Alpha", substats=[dict(key="critRate_", value=10.5)])
    equipped = dict(key="Sword", level=90, ascension=6, refinement=5, location="Alpha", lock=True)
    loose = dict(key="Spare", level=1)
    write(path, format="GOOD", version=3, weapons=[equipped, loose, loose], artifacts=[artifact],
          characters=[dict(key="Alpha", level=90, constellation=2, element="Hydro",
                           talent=dict(auto=8, skill=9, burst=10)), dict(key="Young", level=20)])
    assert sync()["counts"] == dict(characters=2, weapons=3, artifacts=1)
    write(path, characters=[dict(name="Alpha", level=80), dict(name="Beta", level=70)])
    assert sync()["counts"] == dict(characters=3, weapons=3, artifacts=1)
    account = store.get_account(UID)
    assert account.nickname == "Test" and account.friend_support_key == "Friend"
    assert store.get_active_uid() == OTHER
    assert {c.key for c in account.characters} == {"Alpha", "Beta"}
    exports = store.export_account_good(UID)
    alpha = next(c for c in exports["characters"] if c["key"] == "Alpha")
    assert (alpha["level"], alpha["constellation"], alpha["talent"]["skill"]) == (90, 2, 9)
    assert alpha["element"] == "Hydro"
    assert exports["weapons"][0] == equipped
    assert exports["artifacts"][0]["substats"] == artifact["substats"]
    write(path, format="GOOD", version=3, weapons=[dict(key="Other", level=80, location="Alpha"), loose])
    assert sync()["counts"]["weapons"] == 4
    assert [w["key"] for w in store.export_account_good(UID)["weapons"] if w["location"]] == ["Other"]


@pytest.mark.parametrize("payload", [
    "{", "[]", '{"characters":[]}', '{"characters":[{"name":"A","level":999}]}',
    '{"characters":[{"key":"Trial","level":80,"tags":["trial_opening"]}]}',
    '{"characters":[{"name":"A","level":80},{"name":"A","level":80}]}',
])
def test_bad_data_never_touches_account(tmp_path, setup, payload):
    store, sync = setup
    path = tmp_path / f"characters_{UID}.json"
    path.write_text(payload, encoding="utf-8")
    assert sync()["status"] == "invalid"
    assert store.get_account(UID) is None


@pytest.mark.parametrize("tag", ["trial", "friend_support", "borrowed", "助演", "试用"])
@pytest.mark.parametrize("native", [False, True])
def test_reject_guest_before_converting_or_merging(tmp_path, setup, tag, native):
    store, sync = setup
    body = dict(characters=[dict(key="Alpha", level=80, tags=[tag])],
                weapons=[dict(key="Blade", level=80, location="Alpha")],
                artifacts=[dict(setKey="Set", slotKey="flower", rarity=5, level=20,
                                mainStatKey="hp", location="Alpha")])
    if native:
        body.update(format="GOOD", version=3)
    write(tmp_path / f"GOOD_{UID}.json", **body)
    assert sync()["status"] == "invalid"
    assert store.get_account(UID) is None


def test_reimport_same_ids_with_omitted_location_removes_stale_loadout(setup):
    from pojun.games.genshin_theater.build_context import build_context
    store, _ = setup
    base = dict(format="GOOD", version=3,
                characters=[dict(key="Furina", level=80, constellation=0)],
                weapons=[dict(key="Blade", level=80, id="w")],
                artifacts=[dict(setKey="Set", slotKey="flower", rarity=5, level=20,
                                mainStatKey="hp", id="a")])
    worn = dict(base, weapons=[dict(base["weapons"][0], location="Furina")],
                artifacts=[dict(base["artifacts"][0], location="Furina")])
    store.import_selected_good(UID, worn)
    assert "武器" in build_context(store, UID, ["Furina"])["芙宁娜"]
    store.import_selected_good(UID, base)
    result = store.export_account_good(UID)
    for section in ("weapons", "artifacts"):
        assert [item["location"] for item in result[section]] == [""]
    assert build_context(store, UID, ["Furina"])["芙宁娜"] == {"等级": 80, "命座": 0}


def test_inventory_and_planning_rollback_together(tmp_path, setup):
    store, sync = setup
    path = tmp_path / f"characters_{UID}.json"
    write(path, roster=[dict(name="Alpha", level=80)])
    assert sync()["status"] == "imported"
    write(path, roster=[dict(name="Beta", level=90)])
    with patch("pojun.games.genshin_theater.account_store.compute_roster_hash",
               side_effect=ValueError("planning failed")):
        assert sync()["status"] == "invalid"
    assert [c["key"] for c in store.export_account_good(UID)["characters"]] == ["Alpha"]
    assert sync()["counts"]["characters"] == 2


def test_no_trial_or_self_export_and_no_mixed_account_rows(tmp_path, setup):
    store, sync = setup
    path = tmp_path / f"GOOD_{UID}.json"
    write(path, format="GOOD", version=3, source="Pojun-Genshin-Assistant",
          characters=[dict(key="Alpha", level=90)])
    assert sync()["status"] == "not_found"
    write(path, uid=UID, characters=[dict(key="Alpha", level=90, uid=OTHER)])
    assert sync()["status"] == "uid_mismatch"
    assert store.get_account(UID) is None


def test_existing_translations_and_unreported_talents_survive_character_only_file(tmp_path, setup):
    store, sync = setup
    path = tmp_path / f"GOOD_{UID}.json"
    write(path, characters=[dict(key="Alpha", level=80, talent=dict(auto=8, burst=10))])
    assert sync()["changed"]
    with store.connect() as conn:
        conn.execute("UPDATE characters SET name_zh='甲' WHERE uid=?", (UID,))
    write(path, characters=[dict(name="甲", level=85, talent=dict(skill=9))])
    assert sync()["counts"]["characters"] == 1
    row = store.export_account_good(UID)["characters"][0]
    assert row["key"] == "Alpha" and row["level"] == 85
    assert row["talent"] == dict(auto=8, skill=9, burst=10)
    with store.connect() as conn:
        assert conn.execute("SELECT name_zh FROM characters WHERE uid=?", (UID,)).fetchone()[0] == "甲"


@pytest.mark.parametrize("group", ["weapons", "artifacts"])
def test_same_scan_cannot_equip_two_items_in_one_slot(tmp_path, setup, group):
    store, sync = setup
    path = tmp_path / f"GOOD_{UID}.json"
    a = dict(key="Blade", location="Alpha", level=80, id="one")
    if group == "artifacts":
        a = dict(setKey="Set", location="Alpha", level=20, slotKey="flower",
                 mainStatKey="hp", rarity=5, id="one")
    write(path, format="GOOD", version=3, **{group: [a]},
          characters=[dict(key="Alpha", level=80)])
    assert sync()["status"] == "imported"
    original = store.export_account_good(UID)
    write(path, format="GOOD", version=3,
          **{group: [a, dict(a, id="two", location=" Alpha ")]},
          characters=[dict(key="Alpha", level=90)])
    assert sync()["status"] == "invalid"
    assert store.export_account_good(UID) == original
    write(path, format="GOOD", version=3, **{group: [a, dict(a, id="two", location="Beta")]})
    assert sync()["counts"][group] == 2
