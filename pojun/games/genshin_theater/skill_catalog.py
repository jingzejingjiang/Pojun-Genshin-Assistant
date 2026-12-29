"""Read the local skill index. This module never reads accounts or uses the network."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

CATALOG = Path(__file__).resolve().parents[3] / "models" / "skills" / "catalog.json"


def _normal(name: str) -> str:
    return re.sub(r"[\s_\-·()（）]", "", name).casefold()


@lru_cache(maxsize=1)
def _load(path: Path, modified_ns: int) -> dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != 1 or not isinstance(data.get("skills"), dict):
        return {}
    lookup = {}
    for key, record in data["skills"].items():
        summary = record["compact"]
        if not isinstance(summary, str) or not 0 < len(summary) <= 120:
            continue
        for alias in [key, record["name"], *record.get("aliases", [])]:
            lookup[_normal(alias)] = summary
    return lookup


def compact_skills(names: list[str]) -> dict[str, str]:
    """Return only known characters, preserving input keys. No implicit traveler element."""
    try:
        lookup = _load(CATALOG, CATALOG.stat().st_mtime_ns)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}
    return {name: lookup[_normal(name)] for name in names
            if isinstance(name, str) and _normal(name) in lookup}
