"""Unit tests for pojun.core.logging_setup (stdlib unittest only)."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import tempfile
import unittest

from pojun.core import logging_setup


class TestRedactingFilter(unittest.TestCase):
    def _filter_message(self, msg: str, *args) -> str:
        log_filter = logging_setup.RedactingFilter()
        record = logging.LogRecord(
            name="test_logger",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg=msg,
            args=args,
            exc_info=None,
        )
        self.assertTrue(log_filter.filter(record))
        self.assertEqual(record.args, ())
        return str(record.msg)

    def test_masks_sk_api_keys(self) -> None:
        raw = "using key sk-" + "proj-AbCd1234EfGh5678 and sk-9876543210"
        out = self._filter_message(raw)
        self.assertNotIn("AbCd1234EfGh5678", out)
        self.assertNotIn("9876543210", out)
        self.assertEqual(out.count("sk-***"), 2)

    def test_masks_bearer_tokens(self) -> None:
        raw = "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig"
        out = self._filter_message(raw)
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", out)
        self.assertIn("Bearer ***", out)

    def test_masks_url_query_keys(self) -> None:
        raw = "GET https://example.com/v1?api_key=abc123&token=xyz789&ok=1"
        out = self._filter_message(raw)
        self.assertNotIn("abc123", out)
        self.assertNotIn("xyz789", out)
        self.assertIn("api_key=***", out)
        self.assertIn("token=***", out)
        self.assertIn("ok=1", out)

    def test_masks_9_and_10_digit_uids(self) -> None:
        self.assertEqual(self._filter_message("uid=508123600"), "uid=508***600")
        self.assertEqual(self._filter_message("uid=5081234600"), "uid=508***600")
        # Do not mask shorter or longer digit sequences (e.g. ms timestamps).
        self.assertEqual(self._filter_message("count=12345678"), "count=12345678")
        self.assertEqual(self._filter_message("ts=1735076824123"), "ts=1735076824123")

    def test_masks_formatted_args(self) -> None:
        out = self._filter_message("uid=%s key=%s", "508999600", "sk-secret123456")
        self.assertEqual(out, "uid=508***600 key=sk-***")


class TestSetupAppLogging(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.log_path = Path(self.tmp_dir.name) / "logs" / "app.log"
        self.logger = logging.getLogger(f"test.logging_setup.{self._testMethodName}")
        self.logger.propagate = False
        self.logger.handlers.clear()

    def tearDown(self) -> None:
        for handler in list(self.logger.handlers):
            handler.close()
            self.logger.removeHandler(handler)
        self.tmp_dir.cleanup()

    def test_rotating_handler_config_and_format(self) -> None:
        configured = logging_setup.setup_app_logging(
            self.log_path,
            max_bytes=123456,
            backup_count=3,
            logger=self.logger,
        )
        self.assertIs(configured, self.logger)
        rotating = [h for h in self.logger.handlers if isinstance(h, RotatingFileHandler)]
        self.assertEqual(len(rotating), 1)
        handler = rotating[0]
        self.assertEqual(handler.maxBytes, 123456)
        self.assertEqual(handler.backupCount, 3)

        self.logger.info("uid=508123600 token=supersecret sk-test987654")
        handler.flush()

        text = self.log_path.read_text(encoding="utf-8").strip()
        parts = [p.strip() for p in text.split("|")]
        self.assertEqual(len(parts), 5)
        self.assertIn("T", parts[0])  # ISO-8601 timestamp
        self.assertEqual(parts[1], "INFO")
        self.assertIn(":", parts[2])  # PID:TID
        self.assertEqual(parts[3], "test_logging_setup")
        self.assertIn("uid=508***600", parts[4])
        self.assertIn("token=***", parts[4])
        self.assertIn("sk-***", parts[4])
        self.assertNotIn("supersecret", parts[4])
        self.assertNotIn("test987654", parts[4])

    def test_idempotent_initialization(self) -> None:
        logging_setup.setup_app_logging(self.log_path, logger=self.logger)
        logging_setup.setup_app_logging(self.log_path, logger=self.logger)
        rotating = [h for h in self.logger.handlers if isinstance(h, RotatingFileHandler)]
        self.assertEqual(len(rotating), 1)

    def test_default_rotation_values(self) -> None:
        logging_setup.setup_app_logging(self.log_path, logger=self.logger)
        handler = self.logger.handlers[0]
        self.assertIsInstance(handler, RotatingFileHandler)
        self.assertEqual(handler.maxBytes, 5 * 1024 * 1024)
        self.assertEqual(handler.backupCount, 5)


if __name__ == "__main__":
    unittest.main()
