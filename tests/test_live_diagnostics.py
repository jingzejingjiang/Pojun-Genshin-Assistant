"""Synthetic-only checks for the local diagnostics writer."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from pojun.games.genshin_theater import live_diagnostics as diag
from pojun.diagnostic_settings import write_log_level


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "diagnostics"
        self.log = diag.LiveDiagnostics(self.directory)

    def lines(self):
        return [json.loads(line) for path in self.directory.glob("*.jsonl")
                for line in path.read_text(encoding="utf-8").splitlines()]

    def test_time_and_latest(self):
        self.log.emit("场景", scene="剧诗主页", elapsed_ms=1.25)
        record, = self.lines()
        self.assertEqual(record, json.loads((self.directory / "latest.json").read_text(encoding="utf-8")))
        self.assertEqual(record["event"], "场景")
        self.assertEqual(record["scene"], "剧诗主页")
        self.assertEqual(record["pid"], os.getpid())
        timestamp = datetime.fromisoformat(record["timestamp"])
        self.assertEqual(record["ts_ms"], round(timestamp.timestamp() * 1000))
        self.assertTrue((self.directory / f"{timestamp.date()}.jsonl").is_file())

    def test_sample_gate_and_live_settings(self):
        path = self.directory / "settings.json"
        with patch.object(diag.time, "monotonic") as clock:
            clock.return_value = 0.
            self.assertTrue(self.log.should_sample("combat_telemetry"))
            self.log.emit("combat_telemetry", active_hp=101234, active_hp_max=123456)
            self.log.emit("combat_telemetry", active_hp=101233)
            clock.return_value = .499
            self.assertFalse(self.log.should_sample())
            clock.return_value = .5
            self.assertTrue(self.log.should_sample())
            self.log.emit("combat_telemetry", active_hp=101234, active_hp_max=123456)
            write_log_level("standard", path)
            clock.return_value = 1.
            self.assertFalse(self.log.should_sample())
            self.log.emit("combat_telemetry", active_hp=101230)
            self.log.emit("recognized", scene="配队", facts={"huge": "省略"})
            write_log_level("compact", path)
            clock.return_value = 2.
            self.log.emit("recognized", scene="剧诗主页")
            self.log.emit("decision", recommendation="建议出战")
            write_log_level("detailed", path)
            clock.return_value = 3.
            self.assertTrue(self.log.should_sample())
        events = self.lines()
        self.assertEqual([e["event"] for e in events],
                         ["combat_telemetry", "combat_telemetry", "recognized", "decision"])
        self.assertEqual(events[0]["active_hp_max"], 123456)
        self.assertNotIn("facts", events[2])
        self.assertEqual(events[-1]["log_level"], "compact")

    def test_full_preserves_repeated_structured_events_without_publishing_frames(self):
        write_log_level("full", self.directory / "settings.json")
        with patch.object(diag.time, "monotonic", return_value=10.):
            self.assertTrue(self.log.is_full())
            for _ in range(3):
                self.log.emit("combat_checks", guide=["先 E"])
                self.log.emit("publish", scene="战斗中", squad=list("甲乙丙丁"), steps=["步骤"])
                self.log.emit("battle_ocr", facts={"available": {"甲": 2}})
            latest = self.directory / "latest.json"
            before = latest.read_bytes()
            for _ in range(20):
                self.log.emit("combat_frame", current=2, frame=b"pixels", api_key="private",
                              uid="123456789", message="UID 123456789")
            self.assertEqual(latest.read_bytes(), before)
        records = self.lines()
        self.assertEqual(len(records), 29)
        self.assertTrue(all(e["log_level"] == "full" for e in records))
        self.assertEqual(records[1]["steps"], ["步骤"])
        self.assertEqual(records[2]["facts"]["available"], {"甲": 2})
        self.assertNotIn("frame", records[-1])
        for text in ("pixels", "private", "123456789"):
            self.assertNotIn(text, json.dumps(records))

    def test_full_hot_switch_and_telemetry_quarter_second_gate(self):
        with patch.object(diag.time, "monotonic") as clock:
            for n, level in enumerate(("compact", "standard", "detailed", "full", "detailed")):
                clock.return_value = 2.*n
                write_log_level(level, self.directory / "settings.json")
                self.assertEqual(self.log.is_full(), level == "full")
                self.log.emit("combat_frame", index=n)
                if level == "full":
                    for offset in (0., .25, .50, .75):
                        clock.return_value = 2.*n + offset
                        self.assertTrue(self.log.should_sample())
                        clock.return_value += .249
                        self.assertFalse(self.log.should_sample())
        self.assertEqual([e["index"] for e in self.lines()], [3])
        self.assertFalse((self.directory / "latest.json").exists())

    def test_full_day_reserves_sixteen_mib_and_unblocks_after_regular_quota(self):
        self.assertEqual((diag._FULL_DAY_BYTES, diag._FULL_RESERVE), (256 << 20, 16 << 20))
        with patch.object(diag, "_DAY_BYTES", 1024), patch.object(diag, "_FULL_DAY_BYTES", 4096), \
             patch.object(diag, "_FULL_RESERVE", 1024), patch.object(diag.time, "monotonic") as clock:
            clock.return_value = 0.
            for i in range(15):
                self.log.emit("debug", value=i)
            self.assertFalse(self.log.should_sample())
            write_log_level("full", self.directory / "settings.json")
            clock.return_value = 2.
            self.assertTrue(self.log.is_full())
            for _ in range(40):
                self.log.emit("combat_frame", current=2)
            self.assertFalse(self.log.is_full())
            self.assertFalse(self.log.should_sample())
            self.log.emit("auto_stop", reason="停止")
            for _ in range(30):
                self.log.emit("runtime_error", reason="异常")
        records = self.lines()
        self.assertIn("auto_stop", [r["event"] for r in records])
        self.assertEqual(records[-1]["event"], "runtime_error")
        self.assertLessEqual(next(self.directory.glob("*.jsonl")).stat().st_size, 4096)

    def test_compact_preserves_pause_recovery_actions_and_errors(self):
        write_log_level("compact", self.directory / "settings.json")
        self.log.emit("battle_ocr", facts={"act": 3, "enemies": ["甲"], "available": {"乙": 2}})
        self.log.emit("publish", scene="战斗中", squad=list("甲乙丙丁"), steps=["按键"])
        for _ in range(2):
            self.log.emit("auto_action", action="普攻")
            self.log.emit("runtime_error", reason="输入失败")
        self.log.emit("publish", scene="等待画面", message="演出菜单")
        events = self.lines()
        self.assertEqual(events[0]["facts"], {"act": 3, "enemies": ["甲"]})
        self.assertEqual(events[1]["squad"], list("甲乙丙丁"))
        self.assertNotIn("steps", events[1])
        self.assertEqual([e["event"] for e in events[2:-1]], ["auto_action", "runtime_error"] * 2)
        self.assertEqual(events[-1]["message"], "演出菜单")

    def test_keep_guide_and_hide_embedded_data(self):
        self.log.emit("manual_guide", guide=["建议先用 E"], guide_uid="123456", screenshot_bytes=b"xxx",
                      image_url={"url": "image-content"}, token="private", detail="UID 12345678")
        row, = self.lines()
        self.assertEqual(row["guide"], ["建议先用 E"])
        self.assertEqual(row["guide_uid"], "***")
        self.assertNotIn("image_url", row)
        for key in ("image-content", "123456", "private", "xxx"):
            self.assertNotIn(key, json.dumps(row))

    def test_daily_limit_preserves_history_and_reserves_critical_events(self):
        self.directory.mkdir()
        prior = self.directory / "2000-01-01.jsonl"
        prior.write_bytes(b"old history")
        with patch.object(diag, "_DAY_BYTES", 4096):
            for i in range(50):
                self.log.emit("debug", value=i, message="文本" * 40)
            self.assertFalse(self.log.should_sample())
            self.log.emit("runtime_error", reason="关键错误")
            for i in range(100):
                self.log.emit("auto_action", action="普攻", step=i)
        self.assertEqual(prior.read_bytes(), b"old history")
        daily, = [p for p in self.directory.glob("*.jsonl") if p != prior]
        self.assertLessEqual(daily.stat().st_size, 4096)
        records = [json.loads(line) for line in daily.read_text(encoding="utf8").splitlines()]
        self.assertIn("runtime_error", {row["event"] for row in records})
        self.assertEqual(records[-1], json.loads((self.directory / "latest.json").read_text(encoding="utf8")))

    def test_async_saturation_reserves_action_slots_and_shutdown_drains(self):
        self.log.async_writes()
        self.log.async_writes()
        blocked = threading.Event()
        self.log._writer.submit(blocked.wait, 5)
        try:
            for i in range(210):
                self.log.emit("noise", value=i)
            self.log.emit("auto_stop", reason="用户停止")
            self.assertFalse(self.lines())
        finally:
            blocked.set()
            self.log.close()
        self.log.emit("auto_start")
        self.assertFalse(self.log.should_sample())
        records = self.lines()
        self.assertEqual(records[-1]["event"], "auto_stop")
        self.assertEqual(records[-1]["queue_dropped"], 18)
        self.assertEqual(len(records), 193)

    def test_changed_party_bypasses_publish_throttle_and_large_records_fit(self):
        self.log.emit("publish", scene="战斗中", squad=list("甲乙丙丁"))
        self.log.emit("publish", scene="战斗中", squad=list("甲乙丙丁"), message="倒计时")
        self.log.emit("publish", scene="战斗中", squad=list("乙甲丙丁"))
        self.log.emit("error", reason="关键错误", context=["过长输入" * 250] * 50)
        records = self.lines()
        self.assertEqual([row["squad"] for row in records[:-1]], [list("甲乙丙丁"), list("乙甲丙丁")])
        self.assertTrue(records[-1]["truncated"])
        self.assertEqual(records[-1]["reason"], "关键错误")
        self.assertLessEqual((self.directory / "latest.json").stat().st_size, diag._LINE_BYTES)

    def test_rate_limit_ignores_elapsed_but_not_state(self):
        with patch.object(diag.time, "monotonic", side_effect=[0, 1, 4.99, 5]):
            self.log.emit("menu", scene="home", elapsed_ms=1)
            self.log.emit("menu", scene="party", elapsed_ms=2)
            self.log.emit("menu", elapsed_ms=3, scene="home")
            self.log.emit("menu", elapsed_ms=4, scene="home")
        self.assertEqual([e["elapsed_ms"] for e in self.lines()], [1, 2, 4])

    def test_raw_frames_secrets_uid(self):
        self.log.emit("UID=123456789", details={"apiKey": "testvalue", "refresh_token": "othersecret"},
                      text="Bearer bearerSecret /?token=urlSecret UID: 123456789", uid=123456789,
                      data=[{"name": "123456789", "access_token": "justatest"}, b"picturedata"],
                      image="picturedata", frame=[[1, 2, 3]], screenshot="picturedata",
                      buffer=memoryview(b"picturedata"), message="token: msgSecret", frame_size=[2560, 1440])
        for path in self.directory.iterdir():
            content = path.read_text(encoding="utf-8")
            for secret in ("123456789", "testvalue", "othersecret", "bearerSecret", "urlSecret",
                           "justatest", "picturedata", "msgSecret"):
                self.assertNotIn(secret, content)
        record, = self.lines()
        self.assertNotIn("frame", record)
        self.assertEqual(record["frame_size"], [2560, 1440])

    def test_io_failure_and_recursive_payload(self):
        self.directory.touch()
        self.log.emit("file in place of directory")
        item = {}
        item["self"] = item
        diag.LiveDiagnostics(self.directory.parent).emit("cycle", value=item, elapsed_ms=float("nan"))
        self.assertTrue((self.directory.parent / "latest.json").exists())

    def test_parallel_writers(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda i: self.log.emit("slot", current=i % 8, elapsed_ms=i), range(80)))
        records = self.lines()
        self.assertEqual(sorted(row["current"] for row in records), list(range(8)))
        self.assertEqual(records[-1], json.loads((self.directory / "latest.json").read_text(encoding="utf-8")))
