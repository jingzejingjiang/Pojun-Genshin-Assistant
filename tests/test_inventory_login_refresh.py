"""Local, synthetic login-to-planner regression. No process or real account access."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import Mock

import pytest
from PIL import Image

from pojun import hub_inventory as inv
from pojun.games.genshin_theater import account_sync, build_context, enemy_health, hud_geometry
from pojun.games.genshin_theater.account_store import AccountStore
from pojun.importers import local_good, ocr_inventory


UID = "111222333"
OTHER = "111222444"


def snapshot(weapon="FavoniusSword"):
    return dict(format="GOOD", version=3, source="GGScannerOCR",
                characters=[dict(key="Furina", level=90, talent=dict(auto=6, skill=9, burst=8),
                                 ascension=6, constellation=1), dict(key="Bennett", level=62)],
                weapons=[dict(key=weapon, level=90, ascension=6, refinement=3, location="Furina")],
                artifacts=[dict(setKey="NoblesseOblige", rarity=5, level=20, location="Furina",
                                slotKey=s, mainStatKey=m, substats=[dict(key="critDMG_", value=7.8)])
                           for s, m in zip(("flower", "plume", "sands", "goblet", "circlet"),
                                          ("hp", "atk", "enerRech_", "hp_", "critRate_"))])


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(local_good, "search_dirs", lambda data: [data / "imports"])
    monkeypatch.setattr(inv, "scanner_available", lambda: True)
    monkeypatch.setattr(inv.windows, "_game_window", lambda: (9, 10))
    monkeypatch.setattr(inv.windows, "_trusted_pid", lambda _: 10)
    monkeypatch.setattr(inv.HubInventory, "_identity", lambda *_: UID)
    return AccountStore(tmp_path / "accounts.db")


def scan_file(folder, obj):
    job = folder / "scan_jobs" / "job-test"
    job.mkdir(parents=True, exist_ok=True)
    path = job / "good_export_example.json"
    path.write_text(json.dumps(obj), encoding="utf8")
    return path


def test_auto_refresh_reaches_planner_even_if_already_equipped(store, tmp_path, monkeypatch):
    old = snapshot("SacrificialSword")
    path = tmp_path / "imports" / UID / "GOOD.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(old), encoding="utf8")
    result = account_sync.sync_local(store, UID)
    hub = inv.HubInventory(store, lambda: "", lambda: True)
    assert hub.configure(True)["ok"]
    fake = Mock(return_value=scan_file(tmp_path, snapshot()))
    monkeypatch.setattr(inv, "run_scan", fake)
    hub.after_login(UID, 9, 10, result)
    assert hub.status()["coverage"] == dict(eligible=1, equipped=1)
    fake.assert_not_called()
    assert not hub.configure(True, "yes")["ok"]
    assert hub.configure(True, True)["inventory_scan"]["each_login"]
    hub = inv.HubInventory(store, lambda: "", lambda: True)
    hub.after_login(UID, 9, 10, result)
    if thread := hub._thread:
        thread.join(5)
    assert hub.status()["status"] == "complete", hub.status()["message"]
    hub.after_login(UID, 9, 10, account_sync.sync_local(store, UID))
    fake.assert_called_once()
    assert len(store.export_account_good(UID)["characters"]) == 2
    details = {}
    summary = build_context.build_context(store, UID, ["芙宁娜"], simulation=details)
    assert summary["芙宁娜"]["天赋A/E/Q"] == [6, 9, 8]
    assert details["芙宁娜"]["weapon"] == "FavoniusSword" and len(details["芙宁娜"]["pieces"]) == 5
    assert not build_context.build_context(store, OTHER, ["芙宁娜"])


def test_unassigned_gear_cannot_suppress_scan(store):
    data = snapshot()
    data["artifacts"][0]["location"] = ""
    counts, _ = store.import_selected_good(UID, data)
    hub = inv.HubInventory(store, lambda: "", lambda: True)
    hub.configure(True)
    hub.start = Mock()
    hub.after_login(UID, 9, 10, dict(status="unchanged", counts=counts))
    hub.start.assert_called_once_with((UID, 9, 10))
    assert hub.status()["coverage"] == dict(eligible=1, equipped=0)


@pytest.mark.parametrize("loss", ["character", "slot", "owner", "level"])
def test_automatic_shrink_quarantines_whole_scan_before_publication(store, tmp_path, loss):
    store.import_selected_good(UID, snapshot())
    before = store.export_account_good(UID)
    data = snapshot("SacrificialSword")
    if loss == "character":
        data["characters"].pop()
    elif loss == "slot":
        data["artifacts"].pop()
    elif loss == "owner":
        data["weapons"][0]["location"] = ""
    elif loss == "level":
        data["characters"][0].update(level=60, ascension=4)
    path = scan_file(tmp_path, data)
    with pytest.raises(ValueError, match="隔离"):
        ocr_inventory.import_scan(store, UID, path, automatic=True)
    assert path.exists() and not (tmp_path / "imports").exists()
    assert store.export_account_good(UID) == before
    assert ocr_inventory.import_scan(store, UID, path)["status"] == "imported"
    assert any(w["key"] == "SacrificialSword" for w in store.export_account_good(UID)["weapons"])


def test_back_to_earlier_gear_does_not_replay_intermediate_scan(store, tmp_path):
    first = scan_file(tmp_path, snapshot())
    ocr_inventory.import_scan(store, UID, first)
    second = scan_file(tmp_path, snapshot("SacrificialSword"))
    ocr_inventory.import_scan(store, UID, second)
    old_files = list((tmp_path / "imports" / UID).glob("*.json"))
    for f in old_files:
        t = 200 if "SacrificialSword" in f.read_text("utf8") else 100
        os.utime(f, (t, t))
    ocr_inventory.import_scan(store, UID, scan_file(tmp_path, snapshot()))
    restarted = AccountStore(store.db_path)
    assert account_sync.sync_local(restarted, UID)["status"] == "unchanged"
    gear = restarted.export_account_good(UID)["weapons"]
    assert [w["key"] for w in gear if w.get("location")] == ["FavoniusSword"]


@pytest.mark.parametrize("filename, changes", [
    ("GOOD_partial.json", {}), ("GOOD.tmp.json", {}), ("GOOD.json", {"partial": True}),
    ("GOOD.json", {"complete": False})])
def test_incomplete_native_good_is_never_promoted(store, tmp_path, filename, changes):
    path = tmp_path / "imports" / UID / filename
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(snapshot(), **changes)), encoding="utf8")
    assert account_sync.sync_local(store, UID)["status"] == "invalid"
    assert store.get_account(UID) is None


def test_switching_control_center_account_during_scan_does_not_publish(store, tmp_path, monkeypatch):
    hub = inv.HubInventory(store, lambda: "", lambda: True)
    store.set_active_uid(UID)
    def scan(*_):
        store.set_active_uid(OTHER)
        return scan_file(tmp_path, snapshot())
    monkeypatch.setattr(inv, "run_scan", scan)
    hub._run(None)
    assert hub.status()["status"] == "error"
    assert store.get_active_uid() == OTHER and not (tmp_path / "imports").exists()


def test_ordinary_enemy_blocks_scan_without_boss_or_timer(monkeypatch):
    monkeypatch.setattr(hud_geometry, "detect_active_slot", lambda _: 1)
    monkeypatch.setattr(hud_geometry, "scan_boss_hp_ratio", lambda _: None)
    monkeypatch.setattr(enemy_health, "read_enemy_bars", lambda _: [dict(percent=90)])
    with pytest.raises(ValueError, match="安全位置"):
        inv._check_scene(Image.new("RGB", (1280, 720)))


def test_login_ignores_loading_screen_but_never_ignores_combat(tmp_path, monkeypatch):
    hub = inv.HubInventory(AccountStore(tmp_path / "accounts.db"), lambda: "", lambda: True)
    def read(hwnd, pid, verify):
        assert verify("loading") == ""
        assert verify("safe") == UID
        return verify("combat")
    monkeypatch.setattr(inv.windows, "_LoginCapture", lambda: Mock(read=read))
    monkeypatch.setattr(inv, "read_uid", lambda _: UID)
    check = Mock(side_effect=[inv._WorldNotVisible(), None, ValueError("战斗中")])
    monkeypatch.setattr(inv, "_check_scene", check)
    with pytest.raises(ValueError, match="战斗中"):
        hub._identity(9, 10, True)
    assert check.call_count == 3


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed to isolate frontend")
def test_every_login_mode_and_fast_restart():
    html = (Path(__file__).resolve().parents[1] / "pojun/ui/bettergi_hub.html").read_text("utf8")
    logic = html[html.index("let inventoryState ="):html.index("async function refreshState(")]
    subprocess.run(["node", "-"], encoding="utf8", check=True, timeout=10, input=logic + """
const assert = require("node:assert/strict"), dom = {}, calls = [];
const document = {getElementById(id) {return dom[id] ??= {setAttribute(k,v){this[k]=v}, classList:{toggle(){}}}}};
const toast = () => {};
const stateCache = {is_admin:true, overlay_running:false, genshin:{found:true, pid:11}};
let scan = {available:true, enabled:false, each_login:false, coverage:{eligible:7,equipped:5}};
async function api(path,payload) {
  calls.push([path, payload]);
  return {ok:true, inventory_scan:{...scan, ...payload}};
}
(async () => {
  renderInventoryScan(scan, stateCache);
  assert.ok(dom.inventoryCoverage.textContent.includes("5/7"));
  await requestInventoryScan("refresh");
  assert.equal(dom.inventoryRefreshSwitch["aria-checked"],"true");
  assert.equal(dom.inventoryAutoSwitch["aria-checked"],"false");
  assert.deepEqual(calls[0],["/api/account/inventory-settings",{enabled:true,each_login:true}]);
  syncAccountOnGameOpen(stateCache);
  await Promise.resolve();
  syncAccountOnGameOpen(stateCache);
  assert.equal(calls.length,2);
  stateCache.genshin.pid=12;
  syncAccountOnGameOpen({...stateCache,inventory_scan:{running:true}});
  assert.equal(calls.length,2);
  syncAccountOnGameOpen(stateCache);
  assert.equal(calls.length,3);
})().catch(err=>{console.error(err);process.exitCode=1});
""")
