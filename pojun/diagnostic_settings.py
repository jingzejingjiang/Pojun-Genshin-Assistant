"""Shared settings for live diagnostic output. Reading never creates files."""
from __future__ import annotations

import json
from pathlib import Path

from .core.storage import DEFAULT_CONFIG_PATH, atomic_write_text


LOG_LEVELS = ("compact", "standard", "detailed", "full")
DEFAULT_LOG_LEVEL = "detailed"


def diagnostic_settings_path(config_path=DEFAULT_CONFIG_PATH) -> Path:
    return Path(config_path).parent / "diagnostics" / "settings.json"


def read_log_level(path: Path | None = None) -> str:
    try:
        payload = json.loads((path or diagnostic_settings_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_LOG_LEVEL
    level = payload.get("level") if isinstance(payload, dict) else None
    return level if level in LOG_LEVELS else DEFAULT_LOG_LEVEL


def write_log_level(level: str, path: Path | None = None) -> None:
    if level not in LOG_LEVELS:
        raise ValueError("请选择精简、标准、详细或全量日志")
    atomic_write_text(path or diagnostic_settings_path(), json.dumps({"level": level}) + "\n")
