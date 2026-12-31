"""Local preferences shared by the control hub and the running assistant."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from .core.storage import DEFAULT_CONFIG_PATH, atomic_write_text

_DEFAULTS = {"show_rotation_panel": False, "offline_rules": False, "fast_requests": True,
             "auto_select_party": False}
_WRITE_LOCK = threading.Lock()


def settings_path(config_path: str | Path = DEFAULT_CONFIG_PATH) -> Path:
    return Path(config_path).with_suffix(".overlay.json")


def _load(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _flags(payload: dict) -> dict[str, bool]:
    return {name: payload[name] if isinstance(payload.get(name), bool) else default
            for name, default in _DEFAULTS.items()}


def read_theme(path: Path) -> str:
    try:
        return "classic" if _load(path).get("theme") == "classic" else "mint"
    except OSError:
        return "mint"


def write_theme(path: Path, name: str) -> None:
    if name not in ("classic", "mint"):
        raise ValueError("请选择已有配色")
    with _WRITE_LOCK:
        settings = _load(path)
        settings["theme"] = name
        atomic_write_text(path, json.dumps(settings) + "\n")


def read_settings(path: Path) -> dict[str, bool]:
    try:
        return _flags(_load(path))
    except OSError:
        return _DEFAULTS.copy()


def write_settings(path: Path, payload: dict) -> dict[str, bool]:
    if not payload or not all(k in _DEFAULTS and isinstance(v, bool) for k, v in payload.items()):
        raise ValueError("请指定有效的设置开关")
    # A hub request changes only its own switch, including older clients.
    with _WRITE_LOCK:
        settings = _load(path)
        settings.update(payload)
        atomic_write_text(path, json.dumps(settings) + "\n")
        return _flags(settings)
