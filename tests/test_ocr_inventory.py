"""Mock the scanner process for every test, even on Windows."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pojun.games.genshin_theater.account_store import AccountStore
from pojun.importers import ocr_inventory as scan

UID = "100222333"
NAME = "good_export_2026-12-29_04-32-25.json"


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    tool = tmp_path / "tool"
    tool.mkdir()
    (tool / "data").mkdir()
    (tool / "data" / "good_config.json").write_text("{}", encoding="utf8")
    hashes = {}
    for name in scan._HASHES:
        raw = name.encode()
        (tool / name).write_bytes(raw)
        hashes[name] = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(scan, "_TOOL", tool)
    monkeypatch.setattr(scan, "_HASHES", hashes)
    monkeypatch.setattr(scan, "sys", SimpleNamespace(platform="win32"))
    for name in ("CREATE_NO_WINDOW", "SW_HIDE", "STARTF_USESHOWWINDOW", "STARTUPINFO"):
        if not hasattr(subprocess, name):
            value = (lambda: SimpleNamespace(dwFlags=0)) if name == "STARTUPINFO" else 1
            monkeypatch.setattr(subprocess, name, value, raising=False)
    obj = dict(format="GOOD", version=3,
               characters=[dict(key="Alpha", level=90, talent=dict(skill=9))],
               weapons=[dict(key="Sword", level=80, refinement=4, location="Alpha")],
               artifacts=[dict(setKey="TestSet", slotKey="flower", level=20, rarity=5,
                               mainStatKey="hp", substats=[dict(key="critRate_", value=5.5)])])
    state = SimpleNamespace(data=tmp_path / "data", obj=obj, stop=threading.Event(), proc=Mock(), name=NAME)
    state.proc.poll.return_value = 0
    def start(args, **kwargs):
        state.proc.stdout = io.BytesIO(getattr(state, "output", b""))
        if state.name:
            (Path(args[-1]) / state.name).write_text(json.dumps(state.obj), encoding="utf8")
        return state.proc
    state.launch = Mock(side_effect=start)
    monkeypatch.setattr(scan.subprocess, "Popen", state.launch)
    return state


def test_required_config_is_not_an_inventory_export(ctx):
    config = scan._TOOL / "data" / "good_config.json"
    assert not scan._local(config)
    assert scan.scanner_available()
    config.rename(config.with_suffix(".backup"))
    assert not scan.scanner_available()
    ctx.launch.assert_not_called()


def test_second_pass_is_allowed_and_progress_does_not_log_raw_ocr(ctx):
    ctx.output = b"[character] talent overview failed for: SECRET\n[character] second pass: re-reading 1\n[weapon] ok\n"
    progress = []
    assert scan.run_scan(ctx.data, ctx.stop, progress=progress.append).exists()
    assert "天赋待复读" in progress[0] and "角色复读" in progress[1]
    assert "SECRET" not in str(progress)


def test_failed_output_uses_phase_and_status_code(ctx):
    ctx.proc.poll.return_value = 2
    ctx.output = b"[character] level unreadable; will retry. Raw text: SECRET\n"
    with pytest.raises(scan.ScanReadError, match="等级待复读.*退出 2") as error:
        scan.run_scan(ctx.data, ctx.stop)
    assert "SECRET" not in str(error.value)


@pytest.mark.parametrize("log", ["[character] cannot identify: name, skipping", "[character] 连续5次失败，停止扫描"])
def test_known_skips_quarantine_an_apparently_valid_export(ctx, log):
    ctx.output = log.encode()
    with pytest.raises(scan.ScanReadError, match="漏读"):
        scan.run_scan(ctx.data, ctx.stop)


def test_verified_private_job_and_inventory_roundtrip(ctx):
    assert scan.scanner_available()
    path = scan.run_scan(ctx.data, ctx.stop)
    assert path.parent.parent == ctx.data / "scan_jobs"
    assert scan.run_scan(ctx.data, ctx.stop).parent != path.parent
    args, opts = ctx.launch.call_args
    assert args[0][1:-1] == ["--all", "--log-progress", "--output-dir"]
    assert opts["stdout"] == subprocess.PIPE and opts["stderr"] == subprocess.STDOUT
    assert opts["shell"] is False and opts["stdin"] == subprocess.DEVNULL
    assert opts["creationflags"] == subprocess.CREATE_NO_WINDOW
    store = AccountStore(ctx.data / "accounts.db")
    store.set_active_uid(UID)
    result = scan.import_scan(store, UID, path)
    assert result["scan_counts"] == result["counts"] == dict(characters=1, weapons=1, artifacts=1)
    assert store.get_account(UID).character_count == 1
    assert scan.import_scan(store, UID, path)["status"] == "unchanged"
    saved, = (ctx.data / "imports" / UID).glob("*.json")
    assert json.loads(saved.read_bytes())["weapons"][0]["key"] == "Sword"


@pytest.mark.parametrize("name", ["GGScannerOCR.exe", "onnxruntime.dll"])
def test_binary_change_never_runs(ctx, name):
    assert scan.scanner_available()
    (scan._TOOL / name).write_bytes(b"wrong")
    with pytest.raises(ValueError, match="校验"):
        scan.run_scan(ctx.data, ctx.stop)
    ctx.launch.assert_not_called()


@pytest.mark.parametrize("case", ["partial", "empty", "invalid", "exit", "cancel", "before", "timeout"])
def test_failure_never_imports(ctx, monkeypatch, case):
    if case == "partial":
        ctx.name = NAME.replace("export_", "export_partial_")
    if case == "empty":
        ctx.name = ""
    if case == "invalid":
        ctx.obj["weapons"] = []
    if case == "exit":
        ctx.proc.poll.return_value = 1
    if case == "before":
        ctx.stop.set()
    if case == "cancel":
        ctx.proc.poll.return_value = None
        monkeypatch.setattr(ctx.stop, "wait", lambda _: ctx.stop.set())
    if case == "timeout":
        ctx.proc.poll.return_value = None
        monkeypatch.setattr(scan, "_TIMEOUT", 0)
    with pytest.raises(ValueError):
        scan.run_scan(ctx.data, ctx.stop)
    assert not (ctx.data / "imports").exists()
    if case in ("timeout", "cancel"):
        ctx.proc.terminate.assert_called_once()
    if case == "before":
        ctx.launch.assert_not_called()


def test_waiting_for_enter_stops_only_after_complete_export(ctx, monkeypatch):
    ctx.proc.poll.return_value = None
    monkeypatch.setattr(scan, "_EXIT_GRACE", 0.)
    monkeypatch.setattr(ctx.stop, "wait", lambda _: None)
    path = scan.run_scan(ctx.data, ctx.stop)
    assert path.is_file()
    ctx.proc.terminate.assert_called_once()


@pytest.mark.parametrize("bad", ["uid", "nested", "empty", "partial", "bad_artifact", "trial"])
def test_import_checks_again_after_scan(ctx, bad):
    path = scan.run_scan(ctx.data, ctx.stop)
    if bad == "uid":
        ctx.obj["uid"] = "987654321"
    if bad == "nested":
        ctx.obj["artifacts"][0]["uid"] = "987654321"
    if bad == "empty":
        ctx.obj["characters"] = []
    if bad == "partial":
        ctx.obj["partial"] = True
    if bad == "bad_artifact":
        ctx.obj["artifacts"][0]["level"] = 30
    if bad == "trial":
        ctx.obj["characters"][0]["isTrial"] = True
    path.write_text(json.dumps(ctx.obj), encoding="utf8")
    store = AccountStore(ctx.data / "accounts.db")
    with pytest.raises(ValueError):
        scan.import_scan(store, UID, path)
    assert not (ctx.data / "imports").exists()
    assert store.get_account(UID) is None


def test_auto_scan_requires_game_focus_before_and_during_launch(ctx):
    with pytest.raises(ValueError, match="前台"):
        scan.run_scan(ctx.data,ctx.stop,still_active=lambda: False)
    ctx.launch.assert_not_called()
    with pytest.raises(ValueError, match="前台"):
        scan.run_scan(ctx.data,ctx.stop,still_active=Mock(side_effect=[True,False]))
    ctx.launch.assert_called_once()
    assert not (ctx.data/"imports").exists()
