"""Stage-specific online model IDs, separate from the gateway's credentials."""
from __future__ import annotations

import json
from pathlib import Path
import re
import threading

from .core.storage import DEFAULT_CONFIG_PATH, atomic_write_text

_DEFAULTS = dict(choice="", team="", rotation="", guide="", split=True, thinking_off=False, precompute=False)
_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:@+/-]{0,127}")
_LOCK = threading.Lock()


def settings_path(config_path: str | Path = DEFAULT_CONFIG_PATH) -> Path:
    return Path(config_path).with_suffix(".routes.json")


def _value(key, value):
    if key in ("split", "thinking_off", "precompute"):
        if type(value) is not bool:
            raise ValueError("开关必须为布尔值")
        return value
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        raise ValueError("请填写有效的在线模型名称")
    value = value.strip()
    if value and (not _MODEL.fullmatch(value) or ".." in value or "//" in value
                  or value.endswith("/") or value.lower().startswith(("sk-", "sk_"))):
        raise ValueError("仅填写网关支持的模型 ID，不能包含网址、空格或密钥")
    return value


def _load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def read_routes(path: Path) -> dict:
    result = _DEFAULTS.copy()
    try:
        data = _load(path)
    except OSError:
        return result
    for key in result:
        if key in data:
            try:
                result[key] = _value(key, data[key])
            except ValueError:
                continue
    return result


def write_routes(path: Path, payload: dict) -> dict:
    if not isinstance(payload, dict) or not payload or not payload.keys() <= _DEFAULTS.keys():
        raise ValueError("请指定有效的分阶段规划设置")
    updates = {k: _value(k, v) for k, v in payload.items()}
    with _LOCK:
        routes = read_routes(path)
        routes.update(updates)
        atomic_write_text(Path(path), json.dumps(routes, ensure_ascii=False) + "\n")
        return routes
