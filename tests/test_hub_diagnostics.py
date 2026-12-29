"""Hub log controls use isolated files and local HTTP only."""
import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pojun import hub_api
from pojun.diagnostic_settings import diagnostic_settings_path, read_log_level
from pojun.games.genshin_theater.live_diagnostics import LiveDiagnostics


class HubDiagnosticsTests(unittest.TestCase):
    def test_level_choices_and_atomic_updates(self):
        with tempfile.TemporaryDirectory() as folder:
            path = diagnostic_settings_path(Path(folder) / "config.json")
            self.assertEqual(path.relative_to(folder).as_posix(), "diagnostics/settings.json")
            backend = SimpleNamespace(diagnostic_settings_path=path)
            server = ThreadingHTTPServer(("127.0.0.1", 0), hub_api._make_handler(backend))
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)

            def request(payload=None, expected=200):
                connection = HTTPConnection(*server.server_address, timeout=5)
                try:
                    connection.request("GET" if payload is None else "POST", "/api/diagnostics/settings",
                                       None if payload is None else json.dumps(payload),
                                       {"Content-Type": "application/json"})
                    response = connection.getresponse()
                    self.assertEqual(response.status, expected)
                    return json.loads(response.read())
                finally:
                    connection.close()

            self.assertEqual(request()["level"], "detailed")
            self.assertEqual(request()["levels"], ["compact", "standard", "detailed", "full"])
            self.assertFalse(path.exists())
            diagnostics = LiveDiagnostics(path.parent)
            self.addCleanup(diagnostics.close)
            for tick, level in enumerate(("standard", "detailed", "full", "compact"), 1):
                self.assertEqual(request({"level": level}), {"ok": True, "level": level})
                self.assertEqual(request()["level"], level)
                self.assertEqual(read_log_level(path), level)
                with patch("pojun.games.genshin_theater.live_diagnostics.time.monotonic",
                           return_value=tick * 2):
                    self.assertEqual(diagnostics.should_sample(), level in ("detailed", "full"))
                    self.assertEqual(diagnostics.level, level)
            for invalid in ({}, {"level": "all"}, {"level": []}, {"level": "standard", "path": "/"}):
                self.assertFalse(request(invalid, 400)["ok"])
                self.assertEqual(read_log_level(path), "compact")
            path.write_text("invalid", encoding="utf-8")
            self.assertEqual(request()["level"], "detailed")

    def test_trial_only_profile_cannot_be_presented_as_owned(self):
        backend = hub_api.HubBackend.__new__(hub_api.HubBackend)
        backend.store = Mock()
        profile = SimpleNamespace(uid="100000001", nickname="", character_count=1, investment_tier="",
                                  last_synced_at="", characters=[SimpleNamespace(tags=["trial_opening"])])
        backend.store.list_accounts.return_value = [profile]
        backend.store.get_active_uid.return_value = profile.uid
        backend.store.get_account.return_value = profile
        backend.roster_service = Mock()
        backend.roster_service.handle_get_summary.return_value = (200, {})
        backend.irminsul = Mock()
        backend.irminsul.get_status.return_value = {}
        result = backend.get_accounts_info()
        self.assertEqual(result["active_roster"], [])
        self.assertEqual(result["owned_count"], 0)
        self.assertEqual(result["trial_count"], 1)
        self.assertEqual(result["accounts"][0]["character_count"], 0)
