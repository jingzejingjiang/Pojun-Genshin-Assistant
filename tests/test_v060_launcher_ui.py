"""Smoke tests for the BetterGI Fluent Design Control Hub (`hub_api.py` + `ui/bettergi_hub.html`)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.hub_api import UI_HTML_PATH, HubApiServer


class TestBetterGIFluentHub(unittest.TestCase):
    def test_bettergi_html_exists_and_contains_fluent_shell(self) -> None:
        self.assertTrue(UI_HTML_PATH.exists(), "bettergi_hub.html missing")
        html = UI_HTML_PATH.read_text(encoding="utf-8")
        for marker in ("BetterGI", "page-home", "page-accounts", "page-gateway", "page-season", "page-logs", "#60CDFF"):
            self.assertIn(marker, html)

    def test_hub_api_server_endpoints_mask_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.json"
            db = Path(td) / "accounts.db"
            cfg.write_text(
                json.dumps(
                    {
                        "DEEPSEEK_API_KEY": ("sk-" + "test-secret-do-not-leak"),
                        "DEEPSEEK_BASE_URL": "https://example.invalid/v1",
                        "DEEPSEEK_MODEL": "deepseek-chat",
                    }
                ),
                encoding="utf-8",
            )
            srv = HubApiServer(port=0, config_path=cfg, db_path=db)
            srv.start_background()
            try:
                with urllib.request.urlopen(srv.url, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    body = resp.read().decode("utf-8")
                    self.assertIn("BetterGI", body)

                with urllib.request.urlopen(srv.url + "api/state", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    raw = resp.read().decode("utf-8")
                    self.assertNotIn(("sk-" + "test-secret-do-not-leak"), raw)
                    data = json.loads(raw)
                    self.assertTrue(data["gateway"]["has_api_key"])
                    self.assertIn("season", data)
                    self.assertIn("accounts", data)

                with urllib.request.urlopen(srv.url + "api/logs", timeout=5) as resp:
                    logs = json.loads(resp.read().decode("utf-8"))
                    self.assertGreaterEqual(logs["seq"], 1)
            finally:
                srv.close()


if __name__ == "__main__":
    unittest.main()
