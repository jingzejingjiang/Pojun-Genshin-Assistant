"""Zero-config startup helpers for Pojun-Genshin-Assistant (v0.6.0).

Provides:
1. Automatic discovery of the newest GOOD JSON export on Windows/Linux.
2. Safe opening-cast trial seeding when a brand-new UID has no GOOD export yet
   (so DeepSeek & local planner never face an empty roster).
3. First-run API key bootstrap (optional ZCode gateway reuse or lightweight Tk dialog).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterable

from .account_store import (
    DEFAULT_CONFIG_PATH,
    REPO_ROOT,
    AccountStore,
    load_local_config,
    save_local_api_key,
)
from .season_db import SeasonDatabase
from .theater_decision import RosterCharacter


def _looks_like_good_json(path: Path) -> bool:
    try:
        if path.stat().st_size > 25 * 1024 * 1024:
            return False
        with path.open("rb") as fh:
            head = fh.read(2048).decode("utf-8-sig", errors="ignore")
    except Exception:
        return False
    return '"format"' in head and '"GOOD"' in head and '"characters"' in head


def default_good_search_dirs() -> list[Path]:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    candidates = [
        REPO_ROOT / "data",
        home / "Downloads",
    ]
    return [d for d in candidates if d.exists() and d.is_dir()]


def discover_latest_good_json(search_dirs: Iterable[Path] | None = None) -> Path | None:
    """Return the most recently modified GOOD JSON file found in common directories."""
    dirs = list(search_dirs) if search_dirs is not None else default_good_search_dirs()
    matches: list[tuple[float, Path]] = []
    for folder in dirs:
        if not folder.exists() or not folder.is_dir():
            continue
        try:
            for item in folder.iterdir():
                if not item.is_file() or item.suffix.lower() != ".json":
                    continue
                name_low = item.name.lower()
                if "good" not in name_low and "genshin" not in name_low and "mona" not in name_low:
                    continue
                if _looks_like_good_json(item):
                    matches.append((item.stat().st_mtime, item))
        except OSError:
            continue
    if not matches:
        return None
    matches.sort(key=lambda pair: pair[0], reverse=True)
    return matches[0][1]


def seed_opening_cast_if_empty(
    store: AccountStore,
    uid: str,
    season_db: SeasonDatabase | None = None,
) -> bool:
    """Seed the active season's trial Opening Characters if `uid` has no saved characters yet.

    Returns True if baseline characters were seeded, False if the account already had characters.
    """
    existing = store.get_account(uid)
    if existing is not None and existing.characters:
        return False

    db = season_db or SeasonDatabase()
    sec = db.get_active_season()
    opening = list(getattr(sec, "opening_characters", None) or [])
    if not opening:
        return False

    seeded: list[RosterCharacter] = []
    for key in opening:
        seeded.append(
            RosterCharacter(
                key=key,
                level=80,
                constellation=0,
                element="",
                tags=("trial_opening",),
            )
        )
    store.refresh_account_on_login(
        uid=uid,
        characters=seeded,
        nickname=f"UID-{uid[-4:]}" if len(uid) >= 4 else uid,
        investment_tier="low",
    )
    return True


def prompt_api_key_tk(config_path: str | Path = DEFAULT_CONFIG_PATH) -> bool:
    """Show a minimal first-run Tk dialog to save DEEPSEEK_API_KEY once.

    Returns True if a key was saved, False if skipped or Tk is unavailable.
    """
    try:
        import tkinter as tk
        from tkinter import simpledialog
    except Exception:
        return False

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    try:
        key = simpledialog.askstring(
            "破军 · 首次配置",
            "请输入 DEEPSEEK_API_KEY（仅保存于本机 data/config.json，留空则使用本地规则兜底）：",
            show="*",
            parent=root,
        )
    finally:
        root.destroy()

    if key and key.strip():
        save_local_api_key(key.strip(), config_path=config_path)
        return True
    return False


def ensure_runtime_config(
    config_path: str | Path = DEFAULT_CONFIG_PATH,
    *,
    interactive: bool = False,
) -> dict[str, str]:
    """Load local config; optionally prompt once on first launch when API key is missing."""
    cfg = load_local_config(config_path)
    provider = (cfg.get("AI_PROVIDER") or "").strip().lower()
    if provider in ("offline", "ollama"):
        return cfg
    if cfg.get("DEEPSEEK_API_KEY"):
        return cfg
    if interactive:
        if prompt_api_key_tk(config_path=config_path):
            return load_local_config(config_path)
    return cfg
