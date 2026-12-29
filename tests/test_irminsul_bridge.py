"""Offline unit tests for pojun.importers.irminsul_bridge (mocked subprocess)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from pojun.importers.irminsul_bridge import (
    APP_STATE_INITIAL_SCAN_DONE,
    IRMINSUL_RELEASE_INFO,
    IrminsulBridge,
    compute_sha256,
    discover_latest_good_json,
    is_valid_good_json,
)


SAMPLE_GOOD = {
    "format": "GOOD",
    "version": 3,
    "source": "irminsul",
    "characters": [
        {
            "key": "Furina",
            "level": 90,
            "constellation": 2,
            "ascension": 6,
            "talent": {"auto": 1, "skill": 10, "burst": 10},
        },
        {
            "key": "Neuvillette",
            "level": 90,
            "constellation": 1,
            "ascension": 6,
            "talent": {"auto": 10, "skill": 8, "burst": 9},
        },
    ],
    "weapons": [
        {
            "key": "SplendorOfTranquilWaters",
            "level": 90,
            "ascension": 6,
            "refinement": 1,
            "location": "Furina",
            "lock": True,
        }
    ],
    "artifacts": [
        {
            "setKey": "GoldenTroupe",
            "slotKey": "flower",
            "level": 20,
            "rarity": 5,
            "mainStatKey": "hp",
            "location": "Furina",
            "lock": True,
            "substats": [
                {"key": "critRate_", "value": 7.0},
                {"key": "critDMG_", "value": 21.0},
            ],
        }
    ],
}


class IrminsulBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = self.tmp_dir / "accounts.db"
        self.watch_dir = self.tmp_dir / "imports"
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        self.fake_exe = self.tmp_dir / "tools" / "irminsul" / "irminsul.exe"
        self.fake_exe.parent.mkdir(parents=True, exist_ok=True)
        self.fake_exe.write_bytes(b"fake-irminsul-binary")
        self.launch_calls: list[list[str]] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _mock_popen(self, cmd: list[str], **kwargs: Any) -> object:
        self.launch_calls.append(list(cmd))
        return object()

    def _mock_popen_and_export(self, cmd: list[str], **kwargs: Any) -> object:
        self.launch_calls.append(list(cmd))
        out = self.watch_dir / "GOOD_export.json"
        out.write_text(json.dumps(SAMPLE_GOOD, ensure_ascii=False), encoding="utf-8")
        return object()

    def test_first_run_requires_user_confirmation(self) -> None:
        bridge = IrminsulBridge(
            db_path=self.db_path,
            irminsul_exe=self.fake_exe,
            watch_dirs=[self.watch_dir],
            popen_fn=self._mock_popen,
        )
        res = bridge.first_run_auto_scan_once(uid="100000001", user_confirmed=False)
        self.assertEqual(res.status, "skipped_no_confirm")
        self.assertEqual(len(self.launch_calls), 0)
        self.assertFalse(bridge.is_initial_scan_done())

    def test_first_run_scans_once_and_auto_imports_then_never_again(self) -> None:
        bridge = IrminsulBridge(
            db_path=self.db_path,
            irminsul_exe=self.fake_exe,
            watch_dirs=[self.watch_dir],
            popen_fn=self._mock_popen_and_export,
        )
        with patch(
            "pojun.importers.irminsul_bridge.compute_sha256_cached",
            return_value=IRMINSUL_RELEASE_INFO["sha256"],
        ):
            res1 = bridge.first_run_auto_scan_once(
                uid="100000001",
                user_confirmed=True,
                wait_for_export_sec=0.2,
                allow_gui_fallback=True,
            )
        self.assertEqual(res1.status, "imported")
        self.assertEqual(res1.roster_count, 2)
        self.assertEqual(len(self.launch_calls), 1)
        self.assertIn("--capture-backend", self.launch_calls[0])
        self.assertIn("pktmon", self.launch_calls[0])
        self.assertTrue(bridge.is_initial_scan_done())

        # Verify app_state flag persisted in accounts.db
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute(
                "SELECT v FROM app_state WHERE k=?", (APP_STATE_INITIAL_SCAN_DONE,)
            ).fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "1")

        # Verify accounts table populated
        prof = bridge.store.get_account("100000001")
        self.assertIsNotNone(prof)
        self.assertEqual(len(prof.characters), 2)

        # Second call to first_run_auto_scan_once MUST NOT launch again
        res2 = bridge.first_run_auto_scan_once(uid="100000001", user_confirmed=True)
        self.assertEqual(res2.status, "skipped_already_done")
        self.assertEqual(len(self.launch_calls), 1)

    def test_manual_scan_works_after_initial_scan(self) -> None:
        bridge = IrminsulBridge(
            db_path=self.db_path,
            irminsul_exe=self.fake_exe,
            watch_dirs=[self.watch_dir],
            popen_fn=self._mock_popen_and_export,
            no_admin=True,
        )
        bridge.mark_initial_scan_done()
        with patch(
            "pojun.importers.irminsul_bridge.compute_sha256_cached",
            return_value=IRMINSUL_RELEASE_INFO["sha256"],
        ):
            res = bridge.trigger_manual_scan(
                uid="100000002",
                wait_for_export_sec=0.2,
                allow_gui_fallback=True,
            )
        self.assertEqual(res.status, "imported")
        self.assertEqual(res.trigger, "manual")
        self.assertEqual(len(self.launch_calls), 1)
        self.assertIn("--no-admin", self.launch_calls[0])
        self.assertEqual(res.roster_count, 2)

    def test_cached_binary_sha256_mismatch_refused(self) -> None:
        bridge = IrminsulBridge(
            db_path=self.db_path,
            irminsul_exe=self.fake_exe,
            watch_dirs=[self.watch_dir],
            popen_fn=self._mock_popen,
        )
        ok, guide = bridge.ensure_binary(auto_download=False)
        self.assertFalse(ok)
        self.assertIsNotNone(guide)
        assert guide is not None
        self.assertIn("SHA-256", guide.message)

    def test_missing_binary_returns_download_guide(self) -> None:
        missing_exe = self.tmp_dir / "nope" / "irminsul.exe"
        bridge = IrminsulBridge(
            db_path=self.db_path,
            irminsul_exe=missing_exe,
            watch_dirs=[self.watch_dir],
            popen_fn=self._mock_popen,
        )
        res = bridge.trigger_manual_scan(
            uid="100000003",
            auto_download=False,
            allow_gui_fallback=True,
        )
        self.assertEqual(res.status, "missing_binary")
        self.assertIsNotNone(res.guide)
        self.assertEqual(res.guide.expected_sha256, IRMINSUL_RELEASE_INFO["sha256"])
        self.assertEqual(len(self.launch_calls), 0)

    def test_default_disables_gui_popup_when_headless_missing(self) -> None:
        # Even though irminsul.exe EXISTS, allow_gui_fallback defaults to False
        bridge = IrminsulBridge(
            db_path=self.db_path,
            irminsul_exe=self.fake_exe,
            headless_exe=self.fake_exe.parent / "tv_capture_core.exe",
            watch_dirs=[self.watch_dir],
            popen_fn=self._mock_popen,
        )
        res1 = bridge.first_run_auto_scan_once(uid="100000011", user_confirmed=True)
        self.assertEqual(res1.status, "headless_missing")
        self.assertFalse(res1.requires_external_gui)
        self.assertFalse(bridge.is_initial_scan_done())
        self.assertEqual(len(self.launch_calls), 0)

        res2 = bridge.trigger_manual_scan(uid="100000011")
        self.assertEqual(res2.status, "headless_missing")
        self.assertFalse(res2.requires_external_gui)
        self.assertEqual(len(self.launch_calls), 0)

        res3 = bridge.start_headless_export_async(uid="100000011", trigger="manual")
        self.assertEqual(res3.status, "headless_missing")
        self.assertEqual(len(self.launch_calls), 0)

    def test_first_run_skips_when_accounts_not_empty(self) -> None:
        good_file = self.watch_dir / "existing_GOOD.json"
        good_file.write_text(json.dumps(SAMPLE_GOOD), encoding="utf-8")
        bridge = IrminsulBridge(
            db_path=self.db_path,
            irminsul_exe=self.fake_exe,
            watch_dirs=[self.watch_dir],
            popen_fn=self._mock_popen,
        )
        bridge.import_good_json(good_file, uid="100000009")
        res = bridge.first_run_auto_scan_once(uid="100000009", user_confirmed=True)
        self.assertEqual(res.status, "skipped_not_empty")
        self.assertTrue(bridge.is_initial_scan_done())
        self.assertEqual(len(self.launch_calls), 0)

    def test_headless_event_parser(self) -> None:
        from pojun.importers.irminsul_bridge import parse_headless_event

        self.assertIsNone(parse_headless_event(""))
        self.assertIsNone(parse_headless_event("not json"))
        self.assertIsNone(parse_headless_event('{"event":"unknown"}'))
        e1 = parse_headless_event('{"event":"started","backend":"pktmon"}')
        self.assertIsNotNone(e1)
        self.assertEqual(e1["event"], "started")
        e2 = parse_headless_event('{"type":"exported","path":"C:/tmp/g.json"}')
        self.assertIsNotNone(e2)
        self.assertEqual(e2["event"], "exported")

    def test_headless_core_takes_priority_over_gui_exe(self) -> None:
        import io

        headless_exe = self.fake_exe.parent / "tv_capture_core.exe"
        headless_exe.write_bytes(b"fake-headless-core")
        captured_cmds: list[list[str]] = []

        class _FakeProc:
            def __init__(self, out_file: Path) -> None:
                out_file.write_text(json.dumps(SAMPLE_GOOD, ensure_ascii=False), encoding="utf-8")
                self.stdout = io.StringIO(
                    "\n".join(
                        [
                            json.dumps({"event": "started"}),
                            json.dumps({"event": "capture_ready"}),
                            json.dumps({"event": "packet", "count": 42}),
                            json.dumps({"event": "settling"}),
                            json.dumps({"event": "exported", "path": str(out_file)}),
                        ]
                    )
                    + "\n"
                )

            def wait(self) -> int:
                return 0

        def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
            captured_cmds.append(list(cmd))
            out_idx = cmd.index("--headless-export") + 1
            return _FakeProc(Path(cmd[out_idx]))

        bridge = IrminsulBridge(
            db_path=self.db_path,
            irminsul_exe=self.fake_exe,
            headless_exe=headless_exe,
            watch_dirs=[self.watch_dir],
            popen_fn=_fake_popen,
            is_admin_fn=lambda: True,
        )
        res = bridge.trigger_manual_scan(uid="100000088")
        self.assertEqual(res.status, "imported")
        self.assertTrue(res.headless_supported)
        self.assertFalse(res.requires_external_gui)
        self.assertEqual(res.roster_count, 2)
        self.assertEqual(len(captured_cmds), 1)
        self.assertEqual(Path(captured_cmds[0][0]).name, "tv_capture_core.exe")
        self.assertIn("--headless-export", captured_cmds[0])
        self.assertEqual([e["event"] for e in res.events], ["started", "capture_ready", "packet", "settling", "exported"])

        st = bridge.get_status()
        self.assertTrue(st["headless_supported"])
        self.assertFalse(st["requires_external_gui"])

    def test_async_headless_export_progress_and_completion(self) -> None:
        import io
        import time

        headless_exe = self.fake_exe.parent / "tv_capture_core.exe"
        headless_exe.write_bytes(b"fake-headless-core")
        done_flag = []

        class _SlowFakeProc:
            def __init__(self, out_file: Path) -> None:
                self._out = out_file
                self._ticks = 0
                self._done = False
                self._lines = [
                    json.dumps({"event": "started"}) + "\n",
                    json.dumps({"event": "capture_ready"}) + "\n",
                    json.dumps({"event": "packet", "count": 17}) + "\n",
                    json.dumps({"event": "settling"}) + "\n",
                ]
                self.stdout = self

            def readline(self) -> str:
                if self._lines:
                    time.sleep(0.03)
                    return self._lines.pop(0)
                if not self._done:
                    time.sleep(0.06)
                    self._out.write_text(json.dumps(SAMPLE_GOOD, ensure_ascii=False), encoding="utf-8")
                    self._done = True
                    return json.dumps({"event": "exported", "path": str(self._out)}) + "\n"
                return ""

            def poll(self) -> int | None:
                self._ticks += 1
                return 0 if self._done else None

            def wait(self, timeout: float | None = None) -> int:
                return 0

        def _fake_popen(cmd: list[str], **kwargs: Any) -> _SlowFakeProc:
            out_idx = cmd.index("--headless-export") + 1
            return _SlowFakeProc(Path(cmd[out_idx]))

        bridge = IrminsulBridge(
            db_path=self.db_path,
            irminsul_exe=self.fake_exe,
            headless_exe=headless_exe,
            watch_dirs=[self.watch_dir],
            popen_fn=_fake_popen,
            is_admin_fn=lambda: True,
        )
        res = bridge.start_headless_export_async(
            uid="100000077",
            trigger="auto_first_run",
            user_confirmed=True,
            on_complete=lambda r: done_flag.append(r),
        )
        self.assertEqual(res.status, "started")
        self.assertTrue(bridge.get_job_status()["running"])
        # While running, initial_scan_done MUST still be False
        self.assertFalse(bridge.is_initial_scan_done())

        seen_stages: set[str] = set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            js = bridge.get_job_status()
            seen_stages.add(str(js["stage"]))
            if not js["running"]:
                break
            time.sleep(0.02)

        final_js = bridge.get_job_status()
        self.assertFalse(final_js["running"])
        self.assertEqual(final_js["status"], "imported")
        self.assertEqual(final_js["stage"], "done")
        self.assertEqual(final_js["packets"], 17)
        self.assertEqual(final_js["roster_count"], 2)
        self.assertTrue(bridge.is_initial_scan_done())
        self.assertEqual(len(done_flag), 1)
        self.assertEqual(done_flag[0].status, "imported")

    def test_async_headless_export_cancel_terminates_and_cleans_temp(self) -> None:
        import time

        headless_exe = self.fake_exe.parent / "tv_capture_core.exe"
        headless_exe.write_bytes(b"fake-headless-core")
        state: dict[str, Any] = {"terminated": False, "killed": False, "temp_path": None}

        class _HangingProc:
            def __init__(self, out_file: Path) -> None:
                state["temp_path"] = out_file
                out_file.write_text('{"partial":true}', encoding="utf-8")
                self._alive = True
                self.stdout = self

            def readline(self) -> str:
                if not self._alive:
                    return ""
                time.sleep(0.05)
                return json.dumps({"event": "capture_ready"}) + "\n"

            def poll(self) -> int | None:
                return None if self._alive else -15

            def terminate(self) -> None:
                state["terminated"] = True
                self._alive = False

            def kill(self) -> None:
                state["killed"] = True
                self._alive = False

            def wait(self, timeout: float | None = None) -> int:
                self._alive = False
                return -15

        def _fake_popen(cmd: list[str], **kwargs: Any) -> _HangingProc:
            out_idx = cmd.index("--headless-export") + 1
            return _HangingProc(Path(cmd[out_idx]))

        bridge = IrminsulBridge(
            db_path=self.db_path,
            irminsul_exe=self.fake_exe,
            headless_exe=headless_exe,
            watch_dirs=[self.watch_dir],
            popen_fn=_fake_popen,
            is_admin_fn=lambda: True,
        )
        res = bridge.start_headless_export_async(
            uid="100000066",
            trigger="auto_first_run",
            user_confirmed=True,
        )
        self.assertEqual(res.status, "started")
        time.sleep(0.12)
        cancel_res = bridge.cancel_export()
        self.assertTrue(cancel_res["ok"])
        self.assertTrue(cancel_res["cancelled"])

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and bridge.get_job_status()["running"]:
            time.sleep(0.02)

        final_js = bridge.get_job_status()
        self.assertFalse(final_js["running"])
        self.assertEqual(final_js["status"], "cancelled")
        self.assertEqual(final_js["stage"], "cancelled")
        self.assertTrue(state["terminated"])
        self.assertIsNotNone(state["temp_path"])
        self.assertFalse(Path(state["temp_path"]).exists())
        self.assertFalse(bridge.is_initial_scan_done())

    def test_redact_text_preserves_exit_codes_and_masks_uids(self) -> None:
        from pojun.core.logging_setup import redact_text

        self.assertEqual(redact_text("退出码 3221225477"), "退出码 3221225477")
        self.assertEqual(redact_text("exit_code=3221225477"), "exit_code=3221225477")
        self.assertEqual(redact_text("NTSTATUS 3221225477"), "NTSTATUS 3221225477")
        self.assertEqual(redact_text("3221225477"), "3221225477")
        self.assertEqual(redact_text("uid=100123456"), "uid=100***456")
        self.assertEqual(redact_text("1801234567"), "180***567")

    def test_helpers_validation_and_sha256(self) -> None:
        bad = self.watch_dir / "bad.json"
        bad.write_text('{"format":"OTHER","version":1}', encoding="utf-8")
        self.assertFalse(is_valid_good_json(bad))
        self.assertIsNone(discover_latest_good_json([self.watch_dir]))
        self.assertEqual(len(compute_sha256(self.fake_exe)), 64)


if __name__ == "__main__":
    unittest.main()
