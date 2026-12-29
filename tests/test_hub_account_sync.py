"""Synthetic frame callbacks and an in-memory store. Never inspect a live window."""
import json
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from pojun import hub_account_sync as checks, hub_api
from pojun.games.genshin_theater import account_sync


class WindowVerificationTests(unittest.TestCase):
    def test_process_name_must_be_readable_and_match_the_allow_list(self):
        user, kernel = Mock(), Mock()
        user.IsIconic.return_value = False
        user.GetWindowThreadProcessId.side_effect = lambda hwnd, ptr: (setattr(ptr._obj, "value", 55), 1)[1]
        kernel.OpenProcess.return_value = 99
        with patch.object(checks.ctypes, "WinDLL", create=True,
                          side_effect=lambda name: user if name == "user32" else kernel):
            kernel.QueryFullProcessImageNameW.return_value = False
            self.assertEqual(checks._trusted_pid(77), 0)
            for name, expected in (("Other.exe", 0), ("YuanShen.exe", 55), ("GenshinImpact.exe", 55)):
                def query(handle, flags, path, length):
                    path.value = "C:/Game/" + name
                    return True
                kernel.QueryFullProcessImageNameW.side_effect = query
                self.assertEqual(checks._trusted_pid(77), expected)
            self.assertEqual(kernel.CloseHandle.call_count, 4)

    def test_window_border_is_excluded_before_uid_ocr(self):
        import numpy as np
        pixels = np.zeros((6, 6, 4), dtype=np.uint8)
        pixels[3:5, 1:5] = (4, 24, 104, 255)
        frame = SimpleNamespace(width=6, height=6, frame_buffer=pixels)
        def client_rect(hwnd, ptr):
            ptr._obj.right, ptr._obj.bottom = 4, 2
            return True
        dll = SimpleNamespace(user32=SimpleNamespace(GetClientRect=client_rect))
        with patch.object(checks.ctypes, "windll", dll, create=True):
            image = checks._client_image(77, frame)
        pixels[:] = 0
        self.assertEqual(image.size, (4, 2))
        self.assertEqual(image.getpixel((3, 1)), (104, 24, 4))


class HubAccountSyncTests(unittest.TestCase):
    def setUp(self):
        self.make_capture = checks._capture
        state = {}
        self.store = Mock()
        self.store.get_state.side_effect = state.get
        self.store.set_state.side_effect = state.__setitem__
        self.store.get_active_uid.return_value = ""
        self.store.set_active_uid.side_effect = lambda uid: setattr(self.store.get_active_uid, "return_value", uid)
        self.store.auto_import_good.return_value = dict(
            status="imported", message="已合并本地账号数据", counts=dict(characters=5, weapons=0, artifacts=6))
        self.sync = checks.HubAccountSync(self.store)
        self.started = threading.Event()
        self.control = Mock()
        self.capture = Mock()
        self.capture.start_free_threaded.side_effect = lambda: (self.started.set(), self.control)[1]
        self.clock = Mock()
        self.clock.monotonic.return_value = 10
        self.verified = Mock(return_value=73)
        self.factory = Mock(return_value=self.capture)
        self.frame = Image.new("RGB", (30, 15))
        self.arrived = threading.Event()
        self.read = Mock(side_effect=lambda image: (self.arrived.set(), self.value)[1])
        for guard in (patch.object(checks, "_game_window", return_value=(44, 73)),
                      patch.object(checks, "_trusted_pid", self.verified),
                      patch.object(checks, "_capture", self.factory),
                      patch.object(checks, "_client_image", return_value=self.frame),
                      patch.object(checks, "time", self.clock),
                      patch.object(account_sync, "read_uid", self.read)):
            guard.start()
            self.addCleanup(guard.stop)
        self.addCleanup(self.sync.cancel, shutdown=True)

    def frame_at(self, stamp, value):
        self.value = value
        self.arrived.clear()
        self.clock.monotonic.return_value = stamp
        self.capture.frame_handler(self.frame, None)
        self.assertTrue(self.arrived.wait(2))

    def finished(self):
        self.sync._thread.join(2)
        self.assertFalse(self.sync._thread.is_alive())

    def test_local_post_and_status_match_twice_only_and_stop(self):
        backend = hub_api.HubBackend.__new__(hub_api.HubBackend)
        backend.account_sync = self.sync
        backend._ocr_deps_cache = {}
        backend.is_overlay_running = lambda: False
        backend.get_accounts_info = backend.get_gateway_info = backend.get_season_info = dict
        server = ThreadingHTTPServer(("127.0.0.1", 0), hub_api._make_handler(backend))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        def request(post=False):
            conn = HTTPConnection(*server.server_address, timeout=4)
            try:
                conn.request("POST" if post else "GET", "/api/account/sync-local" if post else "/api/state",
                             "{}" if post else None, {"Content-Type": "application/json"})
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                return json.loads(resp.read())
            finally:
                conn.close()

        with patch.object(hub_api, "_probe_genshin_window", return_value={}), \
             patch.object(hub_api, "_is_windows_admin", return_value=False):
            self.assertTrue(request(True)["ok"])
            self.assertTrue(self.started.wait(2))
            self.assertTrue(request(True)["already_running"])
            self.factory.assert_called_once_with(44)
            self.assertIn("核对游戏 UID", request()["account_sync"]["message"])
            self.frame_at(10, "100000001")
            self.clock.monotonic.return_value = 10.4
            self.capture.frame_handler(self.frame, None)
            self.assertEqual(self.read.call_count, 1)
            self.frame_at(11, "")
            self.frame_at(12, "100000001")
            self.frame_at(13, "100000002")
            self.store.auto_import_good.assert_not_called()
            self.frame_at(14, "100000002")
            self.finished()
            self.control.stop.assert_called_once()
            self.store.auto_import_good.assert_called_once_with(uid="100000002", good_path=None, friend_support_key="")
            state = request()["account_sync"]
            self.assertEqual(set(state), {"status", "message", "counts", "observed_count"})
            self.assertEqual(state["status"], "imported")
            self.assertEqual(state["counts"]["characters"], 5)
            self.assertNotIn("100000002", str(state))

    def test_timeout_without_any_frame(self):
        with patch.object(checks, "_TIMEOUT", .025):
            self.sync.request()
            self.finished()
        self.assertEqual(self.sync.status()["status"], "timeout")
        self.control.stop.assert_called_once()
        self.store.auto_import_good.assert_not_called()

    def test_shutdown_cancels_pending_capture(self):
        self.sync.request()
        self.assertTrue(self.started.wait(2))
        self.sync.cancel(shutdown=True)
        self.finished()
        self.control.stop.assert_called_once()
        self.assertFalse(self.sync.request()["ok"])
        self.store.auto_import_good.assert_not_called()

    def test_rejects_unknown_window_and_changed_process(self):
        with patch.object(checks, "_game_window", return_value=(44, 0)):
            self.sync.request()
            self.finished()
            self.factory.assert_not_called()
        self.sync.request()
        self.assertTrue(self.started.wait(2))
        self.verified.return_value = 81
        self.capture.frame_handler(self.frame, None)
        self.finished()
        self.read.assert_not_called()
        self.store.auto_import_good.assert_not_called()
        self.control.stop.assert_called_once()

    def test_capture_uses_only_specified_hwnd(self):
        fake = SimpleNamespace(WindowsCapture=Mock())
        with patch.dict("sys.modules", windows_capture=fake):
            self.make_capture(44)
        fake.WindowsCapture.assert_called_once_with(window_hwnd=44, cursor_capture=False, draw_border=False,
                                                   minimum_update_interval=1000)
