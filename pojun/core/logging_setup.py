"""Centralized logging setup, secret/UID redaction, and optional crash hooks.

Standard-library only so it can be imported safely at process startup before
optional third-party vision or UI dependencies are loaded.
"""

from __future__ import annotations

from datetime import datetime
import faulthandler
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import threading
from typing import IO, TextIO, Union

DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 5
LOG_FORMAT = "%(asctime)s | %(levelname)s | %(process)d:%(thread)d | %(module)s | %(message)s"

# Ordered from more specific credential patterns to generic UID matching.
_BEARER_RE = re.compile(r"(?i)\b(Bearer)\s+([A-Za-z0-9._~+/=-]+)")
_SK_KEY_RE = re.compile(r"\b(sk-[A-Za-z0-9_-]{4,})")
_QUERY_SECRET_RE = re.compile(
    r"(?i)((?:[?&]|\b)(?:api_key|apikey|token|access_token|secret|key)=)(?!sk-\*\*\*)([^&\s'\"#;]+)"
)
_UID_RE = re.compile(r"(?<![-\d])(\d{3})(\d{3,4})(\d{3})(?!\d)")
_UID_PREFIX_RE = re.compile(r"(?i)\buid\s*[:=：]?\s*$")
_EXIT_CODE_PREFIX_RE = re.compile(
    r"(?i)(?:退出码|exit[_\s-]*code|return[_\s-]*code|error[_\s-]*code|status[_\s-]*code|ntstatus|errno|code)\s*[:=：]?\s*$"
)


def _redact_uid_match(match: re.Match[str]) -> str:
    """Redact 9-10 digit UIDs while sparing exit/NTSTATUS error codes."""
    full = match.group(0)
    prefix = match.string[max(0, match.start() - 24) : match.start()]
    if _EXIT_CODE_PREFIX_RE.search(prefix):
        return full
    if _UID_PREFIX_RE.search(prefix):
        return f"{match.group(1)}***{match.group(3)}"
    # Windows NTSTATUS / HRESULT error codes (e.g. 3221225477 == 0xC0000005)
    if len(full) == 10 and 0xC0000000 <= int(full) <= 0xFFFFFFFF:
        return full
    return f"{match.group(1)}***{match.group(3)}"

_CRASH_HOOKS_INSTALLED = False
_CRASH_FAULT_STREAM: IO[str] | None = None
_PREV_EXCEPTHOOK = None
_PREV_THREADING_EXCEPTHOOK = None
_HOOK_LOCK = threading.Lock()


def redact_text(text: str) -> str:
    """Mask API keys, Bearer tokens, URL query secrets, and 9-10 digit UIDs."""
    if not text:
        return text
    result = _BEARER_RE.sub(r"\1 ***", text)
    result = _SK_KEY_RE.sub("sk-***", result)
    result = _QUERY_SECRET_RE.sub(r"\1***", result)
    result = _UID_RE.sub(_redact_uid_match, result)
    return result


class RedactingFilter(logging.Filter):
    """Logging filter that redacts sensitive tokens and UIDs in log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg = redact_text(message)
        record.args = ()
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        return True


class _IsoFormatter(logging.Formatter):
    """Formatter emitting timezone-aware ISO-8601 timestamps with redaction."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created).astimezone()
        if datefmt:
            return dt.strftime(datefmt)
        return dt.isoformat(timespec="milliseconds")

    def formatException(self, ei) -> str:
        return redact_text(super().formatException(ei))

    def formatStack(self, stack_info: str) -> str:
        return redact_text(super().formatStack(stack_info))


def _resolve_log_path(log_path: Union[str, os.PathLike[str]]) -> Path:
    return Path(log_path).expanduser().resolve()


def _find_rotating_handler(
    target_logger: logging.Logger, resolved_path: Path
) -> RotatingFileHandler | None:
    target_str = os.path.normcase(str(resolved_path))
    for handler in target_logger.handlers:
        if isinstance(handler, RotatingFileHandler):
            existing_str = os.path.normcase(str(Path(handler.baseFilename).resolve()))
            if existing_str == target_str:
                return handler
    return None


def setup_app_logging(
    log_path: Union[str, os.PathLike[str]],
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    backup_count: int = DEFAULT_BACKUP_COUNT,
    level: int = logging.INFO,
    logger: logging.Logger | None = None,
) -> logging.Logger:
    """Configure idempotent rotating file logging with secret/UID redaction.

    Format: ``ISO时间戳 | LEVEL | PID:TID | module | msg``
    """
    resolved_path = _resolve_log_path(log_path)
    resolved_path.parent.mkdir(parents=True, exist_ok=True)

    target_logger = logging.getLogger() if logger is None else logger
    target_logger.setLevel(level)

    existing = _find_rotating_handler(target_logger, resolved_path)
    if existing is not None:
        return target_logger

    handler = RotatingFileHandler(
        filename=str(resolved_path),
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    handler.setLevel(level)
    handler.setFormatter(_IsoFormatter(LOG_FORMAT))
    handler.addFilter(RedactingFilter())
    target_logger.addHandler(handler)
    return target_logger


def _get_fault_stream(log_path: Union[str, os.PathLike[str]] | None) -> TextIO | None:
    global _CRASH_FAULT_STREAM
    if log_path is not None:
        resolved_path = _resolve_log_path(log_path)
        if resolved_path.name.lower() == "pojun.log":
            resolved_path = resolved_path.with_name("crash_fault.log")
        resolved_path.parent.mkdir(parents=True, exist_ok=True)
        _CRASH_FAULT_STREAM = open(resolved_path, "a", encoding="utf-8")
        return _CRASH_FAULT_STREAM
    if sys.stderr is not None:
        try:
            sys.stderr.fileno()
            return sys.stderr
        except Exception:
            return None
    return None


def enable_crash_hooks(
    log_path: Union[str, os.PathLike[str]] | None = None,
    *,
    logger: logging.Logger | None = None,
) -> bool:
    """Enable faulthandler and uncaught exception logging hooks idempotently.

    Returns ``True`` when hooks are newly installed, ``False`` if already active.
    """
    global _CRASH_HOOKS_INSTALLED, _PREV_EXCEPTHOOK, _PREV_THREADING_EXCEPTHOOK

    with _HOOK_LOCK:
        if _CRASH_HOOKS_INSTALLED:
            return False

        target_logger = logging.getLogger("pojun.crash") if logger is None else logger

        fault_stream = _get_fault_stream(log_path)
        if fault_stream is not None:
            try:
                faulthandler.enable(file=fault_stream, all_threads=True)
            except Exception:
                pass

        _PREV_EXCEPTHOOK = sys.excepthook
        _PREV_THREADING_EXCEPTHOOK = getattr(threading, "excepthook", None)

        def _handle_exception(exc_type, exc_value, exc_tb) -> None:
            if not issubclass(exc_type, KeyboardInterrupt):
                target_logger.critical(
                    "Uncaught exception", exc_info=(exc_type, exc_value, exc_tb)
                )
            if _PREV_EXCEPTHOOK is not None:
                _PREV_EXCEPTHOOK(exc_type, exc_value, exc_tb)

        def _handle_thread_exception(args: threading.ExceptHookArgs) -> None:
            if args.exc_type is not None and not issubclass(args.exc_type, SystemExit):
                thread_name = args.thread.name if args.thread is not None else "unknown"
                target_logger.critical(
                    "Uncaught exception in thread %s",
                    thread_name,
                    exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                )
            if _PREV_THREADING_EXCEPTHOOK is not None:
                _PREV_THREADING_EXCEPTHOOK(args)

        sys.excepthook = _handle_exception
        if hasattr(threading, "excepthook"):
            threading.excepthook = _handle_thread_exception

        _CRASH_HOOKS_INSTALLED = True
        return True
