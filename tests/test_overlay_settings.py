"""Isolated control hub preferences. No live overlay, game, API key or account DB."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pojun.hub_api import UI_HTML_PATH, _make_handler
from pojun.overlay_layered import LayeredTheaterOverlay
from pojun.overlay_settings import read_settings, settings_path, write_settings


class OverlaySettingsTests(unittest.TestCase):
    def test_fast_requests_in_gateway_stays_disabled_until_backend_confirms_support(self):
        html = UI_HTML_PATH.read_text(encoding="utf-8")
        gateway = html.split('id="page-gateway"', 1)[1].split("</section>", 1)[0]
        self.assertIn('data-setting="fast_requests"', gateway)
        self.assertIn("disabled", gateway.split('id="fastRequestsSwitch"', 1)[1].split(">", 1)[0])
        self.assertIn("精简流式请求", gateway)
        self.assertIn("兼容请求", gateway)
        self.assertIn('typeof enabled !== "boolean"', html)

    def test_settings_api_and_live_overlay(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.json"
            path = settings_path(config)
            backend = SimpleNamespace(overlay_settings_path=path)
            server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(backend))
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)

            def request(payload=None, code=200):
                client = HTTPConnection(*server.server_address, timeout=5)
                try:
                    client.request("GET" if payload is None else "POST", "/api/overlay/settings",
                                   None if payload is None else json.dumps(payload),
                                   {"Content-Type": "application/json"})
                    response = client.getresponse()
                    self.assertEqual(response.status, code)
                    return json.loads(response.read())
                finally:
                    client.close()

            owner = LayeredTheaterOverlay.__new__(LayeredTheaterOverlay)
            owner._closed, owner._is_visible = False, True
            owner._overlay_settings_path = path
            owner._rotation_window, owner._rotation_data = Mock(), None
            owner._settings_next_read = 0
            owner.state = SimpleNamespace(in_combat=True, rotation_panel=(
                dict(name="甲", slot=1, action="E", cycle=1, step=1),
            ))
            self.assertFalse(request()["show_rotation_panel"])
            self.assertFalse(request()["offline_rules"])
            self.assertTrue(request()["fast_requests"])
            owner._sync_rotation_window()
            owner._rotation_window.present.assert_called_once_with(None)
            for bad in ({}, {"show_rotation_panel": "false"}, {"show_rotation_panel": 1},
                        {"show_rotation_panel": True, "other": True},
                        {"offline_rules": 1}, {"offline_rules": "true"},
                        {"fast_requests": 1}, {"fast_requests": "false"},
                        {"offline_rules": True, "show_rotation_panel": None}):
                self.assertFalse(request(bad, 400)["ok"])
            self.assertFalse(path.exists())
            self.assertEqual(request({"offline_rules": True}),
                             {"ok": True, "show_rotation_panel": False, "offline_rules": True, "fast_requests": True, "auto_select_party": False})
            self.assertEqual(request({"fast_requests": False}),
                             {"ok": True, "show_rotation_panel": False, "offline_rules": True, "fast_requests": False, "auto_select_party": False})
            for enabled in (True, False, True):
                self.assertEqual(request({"show_rotation_panel": enabled})["show_rotation_panel"], enabled)
                self.assertEqual(request()["show_rotation_panel"], enabled)
                self.assertTrue(request()["offline_rules"])
                self.assertFalse(request()["fast_requests"])
                self.assertEqual(read_settings(path)["show_rotation_panel"], enabled)
                with patch("pojun.overlay_layered.time.monotonic",
                           return_value=owner._settings_next_read + .01):
                    owner._sync_rotation_window()
                self.assertEqual(owner._rotation_window.present.call_args.args[0] is not None, enabled)
            self.assertEqual(request({"offline_rules": False}),
                             {"ok": True, "show_rotation_panel": True, "offline_rules": False, "fast_requests": False, "auto_select_party": False})
            self.assertTrue(request({"fast_requests": True})["fast_requests"])
            self.assertFalse(read_settings(path)["offline_rules"])
            self.assertTrue(request({"auto_select_party": True})["auto_select_party"])
            self.assertTrue(request()["auto_select_party"])
            self.assertFalse(config.exists())

    def test_legacy_panel_setting_preserved_when_toggling_rules(self):
        with tempfile.TemporaryDirectory() as folder:
            path = settings_path(Path(folder) / "config.json")
            path.write_text('{"show_rotation_panel": true}', encoding="utf-8")
            self.assertEqual(read_settings(path), {"show_rotation_panel": True, "offline_rules": False, "fast_requests": True, "auto_select_party": False})
            write_settings(path, {"offline_rules": True})
            self.assertEqual(read_settings(path), {"show_rotation_panel": True, "offline_rules": True, "fast_requests": True, "auto_select_party": False})
            write_settings(path, {"offline_rules": False, "show_rotation_panel": False})
            self.assertEqual(read_settings(path), {"show_rotation_panel": False, "offline_rules": False, "fast_requests": True, "auto_select_party": False})

    def test_fast_requests_patch_does_not_discard_older_or_unknown_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = settings_path(Path(folder) / "config.json")
            path.write_text('{"offline_rules": true, "show_rotation_panel": true, "extra": 19}', encoding="utf-8")
            result = write_settings(path, {"fast_requests": False})
            self.assertEqual(result, {"offline_rules": True, "show_rotation_panel": True, "fast_requests": False, "auto_select_party": False})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["extra"], 19)
            self.assertNotIn("extra", read_settings(path))

    def test_invalid_file_defaults_to_hidden(self):
        with tempfile.TemporaryDirectory() as folder:
            path = settings_path(Path(folder) / "config.json")
            for data in ("{", "null", "true", '["x"]', '{"show_rotation_panel": "true"}',
                         '{"offline_rules": "true"}', '{"offline_rules": 1}'):
                path.write_text(data, encoding="utf-8")
                self.assertFalse(read_settings(path)["show_rotation_panel"])
                self.assertFalse(read_settings(path)["offline_rules"])
                self.assertTrue(read_settings(path)["fast_requests"])
            write_settings(path, {"show_rotation_panel": True})
            self.assertTrue(read_settings(path)["show_rotation_panel"])
